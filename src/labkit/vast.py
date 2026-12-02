"""Vast.ai on-demand offers and a durable, project-local spending authorization ledger."""

from __future__ import annotations

import fcntl
import hashlib
import http.client
import json
import os
import re
import sqlite3
import time
import uuid
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from urllib.parse import urlencode

_INSTANCE_FIELDS = (
    "id",
    "label",
    "actual_status",
    "intended_status",
    "ssh_host",
    "ssh_port",
    "machine_id",
    "gpu_name",
    "num_gpus",
    "gpu_ram",
    "dph_total",
)
_RATE_FIELDS = ("dph_total", "inet_down_cost", "inet_up_cost")
_WARNINGS = {
    "PLANNED": "No create request issued by this intent.",
    "SUBMITTING": "Create outcome is uncertain; reconcile before taking any action.",
    "UNKNOWN_CREATE": "Possible paid resource; check the provider. This intent will never issue a second create.",
    "ACTIVE": "Compute, storage and transfer charges may accrue.",
    "STOPPING": "Stop is unconfirmed; compute and storage charges may continue.",
    "STOPPED": "Compute stop observed; storage may still accrue charges until destruction.",
    "DESTROYING": "Destruction unconfirmed; storage and other charges may continue.",
    "DESTROYED": "Absence confirmed in the owning account; check the provider invoice for final charges.",
}


def _integer(value, field, minimum=1):
    if type(value) is not int or not minimum <= value <= 2**53 - 1:
        raise ValueError(f"{field} must be an integer >= {minimum}")
    return value


def _amount(value, field):
    try:
        n = Decimal(str(value))
    except (ValueError, InvalidOperation):
        raise ValueError(f"{field} requires a finite nonnegative number") from None
    if not n.is_finite() or not 0 <= n <= Decimal("1e12"):
        raise ValueError(f"invalid {field}")
    if n.as_tuple().exponent < -24:
        raise ValueError(f"excessive precision in {field}")
    return n


def _text(value, field):
    if (
        not isinstance(value, str)
        or not 0 < len(value) <= 512
        or not value.isprintable()
    ):
        raise ValueError(f"invalid {field}")
    return value


def _model(value):
    return _text(value, "GPU model").replace("_", " ")


class VastAPI:
    """Fixed-origin HTTPS client. Credentials and raw provider payloads stay out of records."""

    def __init__(self, token=None):
        self._token = token if token is not None else os.environ.get("VAST_API_KEY")
        if not self._token:
            raise ValueError(
                "Vast access requires VAST_API_KEY in the invoking process"
            )

        if not isinstance(self._token, str) or not re.fullmatch(
            r"[!-~]{1,4096}", self._token
        ):
            raise ValueError("invalid Vast credential format")

    def _request(self, method, path, body=None):
        # A fresh connection, no redirects and no automatic retries on mutations.
        headers = {
            "Authorization": f"Bearer {self._token}",
            "Content-Type": "application/json",
        }
        data = None if body is None else json.dumps(body, allow_nan=False).encode()
        with closing(
            http.client.HTTPSConnection("console.vast.ai", timeout=20)
        ) as connection:
            try:
                connection.request(method, path, body=data, headers=headers)
                response = connection.getresponse()
                if not 200 <= response.status < 300:
                    raise RuntimeError(f"Vast API returned HTTP {response.status}")
                raw = response.read(2_000_001)
                if len(raw) > 2_000_000:
                    raise ValueError("Vast response exceeded size limit")
                result = json.loads(raw, parse_float=Decimal)
                if not isinstance(result, dict) or result.get("success") is False:
                    raise ValueError("Vast API reported an unsuccessful response")
                return result
            except (
                OSError,
                http.client.HTTPException,
                UnicodeError,
                json.JSONDecodeError,
            ):
                raise RuntimeError(
                    "Vast request failed or returned invalid JSON"
                ) from None

    def account(self):
        response = self._request("GET", "/api/v0/users/current")
        return {
            "id": _integer(response.get("id"), "account id"),
            "key_id": _integer(response.get("key_id"), "provider key scope id"),
        }

    def offers(
        self,
        *,
        disk_gb,
        gpu=None,
        count=None,
        vram_mb=0,
        reliability=0,
        offer_id=None,
        limit=50,
    ):
        disk_gb = _integer(disk_gb, "disk_gb")
        threshold = _amount(reliability, "reliability")
        if threshold > 1:
            raise ValueError("reliability must be in [0,1]")
        query = {
            "type": "ondemand",
            "rentable": {"eq": True},
            "rented": {"eq": False},
            "allocated_storage": disk_gb,
            "order": [["dph_total", "asc"]],
            "limit": min(_integer(limit, "limit"), 500),
        }
        if offer_id is not None:
            query["id"] = {"eq": _integer(offer_id, "offer_id")}
        if gpu is not None:
            query["gpu_name"] = {"eq": _model(gpu)}
        if count is not None:
            query["num_gpus"] = {"eq": _integer(count, "count")}
        query["gpu_ram"] = {"gte": _integer(vram_mb, "vram_mb", 0)}
        query["reliability"] = {"gte": float(threshold)}
        rows = self._request("POST", "/api/v0/bundles", query).get("offers")
        if not isinstance(rows, list):
            raise ValueError("invalid Vast offer list")
        offers = []
        for raw in rows:
            if not isinstance(raw, dict):
                raise ValueError("invalid Vast offer")
            if (
                raw.get("rentable") is not True
                or raw.get("rented") is not False
                or raw.get("is_bid") is not False
            ):
                continue
            row = {
                k: _integer(raw.get(k), k)
                for k in ("id", "machine_id", "gpu_ram", "num_gpus")
            }
            row["gpu_name"] = _model(raw.get("gpu_name"))
            row["reliability"] = str(_amount(raw.get("reliability"), "reliability"))
            if not Decimal(row["reliability"]) <= 1:
                raise ValueError("invalid provider reliability")
            if (
                (offer_id is not None and row["id"] != offer_id)
                or (gpu is not None and _model(gpu) != row["gpu_name"])
                or (count is not None and count != row["num_gpus"])
                or row["gpu_ram"] < vram_mb
                or Decimal(row["reliability"]) < threshold
            ):
                continue
            for key in _RATE_FIELDS + (
                "storage_cost",
                "storage_total_cost",
                "dph_base",
            ):
                value = raw.get(key)
                row[key] = None if value is None else str(_amount(value, key))
            row.update(rentable=True, rented=False, allocated_storage_gb=disk_gb)
            offers.append(row)
        return offers

    @staticmethod
    def _instance(raw):
        if not isinstance(raw, dict):
            raise ValueError("invalid Vast instance")
        row = {key: raw.get(key) for key in _INSTANCE_FIELDS}
        _integer(row["id"], "instance id")
        for key in ("machine_id", "num_gpus", "gpu_ram", "ssh_port"):
            if row[key] is not None:
                _integer(row[key], key, 0)
        for key in (
            "label",
            "actual_status",
            "intended_status",
            "ssh_host",
            "gpu_name",
        ):
            if row[key] is not None and row[key] != "":
                _text(row[key], key)
        if row["dph_total"] is not None:
            row["dph_total"] = str(_amount(row["dph_total"], "dph_total"))
        return row

    def instances(self, *, label=None, instance_id=None):
        filters = {}
        if label is not None:
            filters["label"] = {"eq": _text(label, "label")}
        if instance_id is not None:
            filters["id"] = {"eq": _integer(instance_id, "instance id")}
        params = dict(
            select_cols=json.dumps(_INSTANCE_FIELDS),
            select_filters=json.dumps(filters),
            limit=25,
        )
        found, ids, tokens = [], set(), set()
        for _ in range(1000):
            page = self._request("GET", "/api/v1/instances?" + urlencode(params))
            if (
                page.get("success") is not True
                or not isinstance(page.get("instances"), list)
                or "next_token" not in page
            ):
                raise ValueError(
                    "incomplete Vast inventory; cleanup cannot be confirmed"
                )
            for raw in page["instances"]:
                row = self._instance(raw)
                if row["id"] in ids:
                    raise ValueError("unstable Vast instance inventory")
                if any(row[key] != term["eq"] for key, term in filters.items()):
                    raise ValueError(
                        "Vast returned an instance outside the requested inventory"
                    )
                ids.add(row["id"])
                found.append(row)
            cursor = page["next_token"]
            if cursor is None:
                if _integer(page.get("total_instances"), "inventory count", 0) != len(
                    found
                ):
                    raise ValueError("incomplete Vast instance inventory")
                return found
            if (
                not isinstance(cursor, str)
                or not cursor
                or len(cursor) > 2048
                or cursor in tokens
            ):
                raise ValueError("invalid Vast pagination cursor")
            tokens.add(cursor)
            params["after_token"] = cursor
        raise ValueError("Vast inventory page limit reached")

    def instance(self, instance_id):
        instance_id = _integer(instance_id, "instance id")
        row = self._instance(
            self._request("GET", f"/api/v0/instances/{instance_id}").get("instances")
        )
        if row["id"] != instance_id:
            raise ValueError("Vast returned a different instance")
        return row

    def charges(self, instance_id, start, end):
        """One top-level charge per instance for UTC days in [start, end)."""
        target = f"instance-{_integer(instance_id, 'instance id')}"
        params = dict(
            select_filters=json.dumps(
                {"day": {"gte": start, "lte": end - 1}, "type": {"in": ["instance"]}}
            ),
            format="table",
            limit=100,
        )
        contracts, cursors = set(), set()
        amount = total = None
        for _ in range(1000):
            page = self._request("GET", "/api/v0/charges?" + urlencode(params))
            rows = page.get("results")
            count = _integer(page.get("count"), "charge page count", 0)
            expected = _integer(page.get("total"), "charge contract total", 0)
            if (
                page.get("success") is not True
                or not isinstance(rows, list)
                or len(rows) != count
                or count > params["limit"]
                or "next_token" not in page
                or total not in (None, expected)
            ):
                raise ValueError("incomplete or changing Vast charge inventory")
            total = expected
            for row in rows:
                source = row.get("source") if isinstance(row, dict) else None
                if (
                    not isinstance(source, str)
                    or not re.fullmatch(r"instance-[1-9][0-9]*", source)
                    or row.get("type") != "instance"
                    or source in contracts
                ):
                    raise ValueError("ambiguous Vast charge contract")
                contracts.add(source)
                if source == target:
                    first = _integer(row.get("start"), "charge start", 0)
                    last = _integer(row.get("end"), "charge end", 0)
                    if (
                        not start <= first < end
                        or not first <= last <= end
                        or row.get("currency", "USD") != "USD"
                    ):
                        raise ValueError(
                            "Vast charge falls outside the requested USD window"
                        )
                    amount = str(_amount(row.get("amount"), "reported Vast USD"))
            cursor = page["next_token"]
            if cursor is None:
                if len(contracts) != total:
                    raise ValueError("incomplete Vast charge count")
                return amount
            if (
                not isinstance(cursor, str)
                or not 0 < len(cursor) <= 2048
                or cursor in cursors
                or not count
                or len(contracts) >= total
            ):
                raise ValueError("invalid Vast charge pagination")
            cursors.add(cursor)
            params["after_token"] = cursor
        raise ValueError("Vast charge page limit reached")

    def _create(self, plan_id, terms):
        reply = self._request(
            "PUT",
            f"/api/v0/asks/{terms['offer_id']}",
            {
                "image": terms["image"],
                "disk": terms["disk_gb"],
                "label": "labkit-" + plan_id,
                "runtype": "ssh",
                "target_state": "running",
            },
        )
        if reply.get("success") is not True:
            raise ValueError("unconfirmed Vast create response")
        return _integer(reply.get("new_contract"), "created instance id")

    def _cleanup(self, instance_id, action):
        path = f"/api/v0/instances/{_integer(instance_id, 'instance id')}"
        if action == "stop":
            reply = self._request("PUT", path, {"state": "stopped"})
        elif action == "destroy":
            reply = self._request("DELETE", path)
        else:
            raise ValueError("invalid Vast cleanup operation")
        if reply.get("success") is not True:
            raise ValueError(f"unconfirmed {action} response")


def estimate(offer, *, seconds, download_gb, upload_gb, reserve_usd):
    """Estimate running allocation (disk included) and declared traffic over wall time."""
    seconds = _integer(seconds, "runtime seconds")
    if any(offer.get(key) is None for key in _RATE_FIELDS):
        raise ValueError(
            "incomplete compute/storage or network quote; cannot authorize spending"
        )
    hour = _amount(offer["dph_total"], "hourly price")
    reserve = _amount(reserve_usd, "other charge reserve")
    # Round up the final division for safety at a cap boundary.
    from decimal import localcontext, ROUND_CEILING

    with localcontext() as precision:
        precision.prec = 100
        precision.rounding = ROUND_CEILING
        down = _amount(download_gb, "download GB") * _amount(
            offer["inet_down_cost"], "download price"
        )
        up = _amount(upload_gb, "upload GB") * _amount(
            offer["inet_up_cost"], "upload price"
        )
        running = hour * seconds / 3600
        total = running + down + up + reserve
    return {
        "hourly_usd": str(hour),
        "compute_and_disk_usd": str(running),
        "download_usd": str(down),
        "upload_usd": str(up),
        "reserve_usd": str(reserve),
        "estimated_total_usd": str(total),
        "confirmed_bill_usd": None,
    }


def _ledger_path(project):
    project = Path(project).resolve()
    base = project / ".labkit"
    path = base / "vast.sqlite3"
    if base.is_symlink() or path.is_symlink():
        raise ValueError("unsafe Vast ledger location")
    return path


@contextmanager
def _locked(project):
    path = _ledger_path(project)
    path.parent.mkdir(mode=0o700, exist_ok=True)
    fd = os.open(
        path.parent / "vast.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600
    )
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        with closing(sqlite3.connect(path)) as db:
            db.row_factory = sqlite3.Row
            db.execute("""CREATE TABLE IF NOT EXISTS leases
                      (id TEXT PRIMARY KEY, terms TEXT NOT NULL, state TEXT NOT NULL,
                       instance_id INTEGER UNIQUE, created REAL NOT NULL, deadline REAL,
                       observed TEXT, note TEXT)""")
            db.execute(
                "CREATE TABLE IF NOT EXISTS rental_runs(instance_id INTEGER NOT NULL, run_id TEXT PRIMARY KEY)"
            )
            db.commit()
            yield db
    finally:
        os.close(fd)


def _authority(project):
    path = _ledger_path(project)
    identity = path.stat()
    if identity.st_nlink != 1:
        raise ValueError("hard-linked financial ledger cannot be a spending authority")
    # Bind the short-lived purchasing intent to this installed ledger, independent
    # of Python's process-local hash. A copied database has a different identity.
    machine = Path("/etc/machine-id").read_text(encoding="ascii").strip()
    if not re.fullmatch("[0-9a-f]{32}", machine):
        raise ValueError("no stable Linux machine identity for spending authority")
    fields = [machine, str(path), identity.st_dev, identity.st_ino]
    return hashlib.sha256(json.dumps(fields).encode()).hexdigest()


def _require_authority(project, row):
    if row["terms"].get("ledger") != _authority(project):
        raise ValueError(
            "copied or relocated Vast ledger cannot spend or perform cleanup; use the original ledger"
        )


def _records(db):
    result = []
    for row in db.execute("SELECT * FROM leases ORDER BY created"):
        item = dict(row)
        item["terms"] = json.loads(item["terms"])
        item["warning"] = _WARNINGS[item["state"]]
        result.append(item)
    return result


def lease_records(project):
    """Read the local financial catalog; never contact the provider."""
    path = _ledger_path(project)
    if not path.exists():
        return []
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        from . import paid_usage

        latest = paid_usage.latest(db, "vast")
        return [
            {**row, "reported_usage": latest.get(row["id"])} for row in _records(db)
        ]


def reported_usage(project, api, plan_id, since, until):
    """Fetch scoped, pre-invoice provider figures; retain no raw billing records."""
    from . import paid_usage

    bounds = []
    for day in (since, until):
        if not isinstance(day, str) or not re.fullmatch(
            r"[0-9]{4}-[0-9]{2}-[0-9]{2}", day
        ):
            raise ValueError("use UTC day boundaries in YYYY-MM-DD format")
        bounds.append(datetime.fromisoformat(day).replace(tzinfo=timezone.utc))
    start, end = bounds
    now = datetime.now(timezone.utc)
    if start.timestamp() < 0 or not start < end <= now:
        raise ValueError(
            "Vast charges require a completed UTC window with an exclusive end date"
        )
    row = next((r for r in lease_records(project) if r["id"] == plan_id), None)
    if (
        not row
        or not row["instance_id"]
        or row["terms"].get("ownership") != "labkit-dedicated"
    ):
        raise ValueError(
            "a recorded dedicated Vast contract is required for charge attribution"
        )
    _account(api, row["terms"])
    iid = row["instance_id"]
    value = api.charges(iid, int(start.timestamp()), int(end.timestamp()))
    return paid_usage.save(
        project,
        "vast",
        plan_id,
        dict(
            amount_usd=value,
            since=start.isoformat(),
            until=end.isoformat(),
            observed_at=datetime.now(timezone.utc).isoformat(),
            scope=f"Vast instance {iid} top-level contract charges before invoicing",
        ),
    )


def _lease(db, plan_id):
    row = db.execute("SELECT * FROM leases WHERE id=?", (plan_id,)).fetchone()
    if row is None:
        raise ValueError("unknown Vast plan")
    record = dict(row)
    record["terms"] = json.loads(row["terms"])
    record["warning"] = _WARNINGS[record["state"]]
    return record


def _save(db, plan_id, state, *, note=None, observed=None):
    if state not in _WARNINGS:
        raise ValueError("unknown lease state")
    with db:
        db.execute(
            "UPDATE leases SET state=?,note=?,observed=? WHERE id=?",
            (state, note, observed, plan_id),
        )
    return _lease(db, plan_id)


def _quote(api, terms):
    offers = api.offers(offer_id=terms["offer_id"], disk_gb=terms["disk_gb"])
    if len(offers) != 1:
        raise ValueError("requested on-demand offer is unavailable or ambiguous")
    offer = offers[0]
    quote = estimate(
        offer,
        seconds=terms["seconds"],
        download_gb=terms["download_gb"],
        upload_gb=terms["upload_gb"],
        reserve_usd=terms["reserve_usd"],
    )
    if Decimal(quote["hourly_usd"]) > Decimal(terms["max_hourly_usd"]):
        raise ValueError("hourly price exceeds authorization")
    if Decimal(quote["estimated_total_usd"]) > Decimal(terms["max_total_usd"]):
        raise ValueError("estimated total exceeds authorization")
    return offer, quote


def plan(
    project,
    api,
    *,
    offer_id,
    image,
    disk_gb,
    seconds,
    max_hourly_usd,
    max_total_usd,
    max_concurrent,
    download_gb,
    upload_gb,
    reserve_usd=0,
):
    """Persist an inert, reviewed quote for one dedicated on-demand rental."""
    if not re.fullmatch(
        r"[a-zA-Z0-9._:/-]+(?:@sha256:[0-9a-f]{64})?", _text(image, "image")
    ):
        raise ValueError("invalid container image reference")
    terms = {
        "offer_id": _integer(offer_id, "offer id"),
        "image": image,
        "disk_gb": _integer(disk_gb, "disk GB"),
        "seconds": _integer(seconds, "runtime"),
        "max_concurrent": _integer(max_concurrent, "max concurrent"),
        "max_hourly_usd": str(_amount(max_hourly_usd, "hourly cap")),
        "max_total_usd": str(_amount(max_total_usd, "total cap")),
        "download_gb": str(_amount(download_gb, "download GB")),
        "upload_gb": str(_amount(upload_gb, "upload GB")),
        "reserve_usd": str(_amount(reserve_usd, "other charge reserve")),
        "account": api.account(),
        "ownership": "labkit-dedicated",
    }
    terms["offer"], terms["estimate"] = _quote(api, terms)
    key = uuid.uuid4().hex
    with _locked(project) as db, db:
        terms["ledger"] = _authority(project)
        db.execute(
            "INSERT INTO leases(id,terms,state,created) VALUES(?,?,'PLANNED',?)",
            (key, json.dumps(terms, allow_nan=False), time.time()),
        )
        return _lease(db, key)


def _account(api, terms):
    if api.account() != terms["account"]:
        raise ValueError(
            "Vast account or key scope differs from the original financial authorization"
        )


def authorize(
    project,
    api,
    plan_id,
    *,
    authorize_charge,
    authorize_deadline_stop,
    start_watcher=None,
):
    """The one dispatch site for purchasing an instance. Consumed intents cannot be retried."""
    from .vast_cli import start_watcher as launch_guard

    # The production transport always launches a detached watchdog. Only an
    # alternate transport (such as a fixture API) may supply its own watcher.
    if (
        start_watcher is None
        or getattr(type(api), "_request", None) is VastAPI._request
    ):
        start_watcher = launch_guard
    if authorize_charge != plan_id or authorize_deadline_stop is not True:
        raise ValueError("authorize the exact charge plan and deadline stop explicitly")
    with _locked(project) as db:
        row = _lease(db, plan_id)
        terms = row["terms"]
        _require_authority(project, row)
        if row["state"] != "PLANNED":
            raise ValueError("plan already consumed; reconcile its existing request")
        if time.time() - row["created"] > 300:
            raise ValueError("quote expired; review a new plan")
        _account(api, terms)
        offer, quoted = _quote(api, terms)
        if offer != terms["offer"] or quoted != terms["estimate"]:
            raise ValueError("offer changed since preview; review a new plan")
        outstanding = [
            r for r in _records(db) if r["state"] not in {"PLANNED", "DESTROYED"}
        ]
        from . import modal_control

        sandboxes = modal_control.outstanding(db)
        if any(r["ambiguous"] for r in sandboxes) or any(
            r["state"] in {"SUBMITTING", "UNKNOWN_CREATE"} for r in outstanding
        ):
            raise ValueError(
                "unresolved paid submission in project; reconcile before another purchase"
            )
        if api.instances(label="labkit-" + plan_id):
            _save(
                db,
                plan_id,
                "UNKNOWN_CREATE",
                note="Existing provider label found before dispatch",
            )
            raise ValueError(
                "duplicate or restored intent; reconcile existing provider contract"
            )
        limit = min(
            [terms["max_concurrent"]]
            + [r["terms"]["max_concurrent"] for r in outstanding]
            + [r["max_concurrent"] for r in sandboxes]
        )
        if len(outstanding) + len(sandboxes) >= limit:
            raise ValueError("project concurrent paid-resource limit reached")
        # No provider mutation until intent and wall-clock deadline survive process death.
        with db:
            db.execute(
                "UPDATE leases SET state='SUBMITTING',deadline=? WHERE id=?",
                (time.time() + terms["seconds"], plan_id),
            )
        try:
            start_watcher(Path(project).resolve(), plan_id)
        except Exception:
            # Synchronous launcher failure occurs before any create call.
            with db:
                db.execute(
                    "UPDATE leases SET state='PLANNED',deadline=NULL,note=? WHERE id=?",
                    ("Watchdog launch failed before provider call", plan_id),
                )
            raise
        try:
            instance_id = api._create(plan_id, terms)
            with db:
                db.execute(
                    "UPDATE leases SET instance_id=?,state='ACTIVE',note=NULL WHERE id=?",
                    (_integer(instance_id, "created instance id"), plan_id),
                )
        except Exception:
            _save(
                db,
                plan_id,
                "UNKNOWN_CREATE",
                note="Create response or durable acknowledgement missing",
            )
            raise ValueError(
                f"uncertain Vast create for {plan_id}; reconcile before any further purchase"
            ) from None
        return _lease(db, plan_id)


@contextmanager
def submission_guard(project, instance_id, run_ids=()):
    """Serialize a new remote record with destructive operations in this project."""
    _integer(instance_id, "instance id")
    with _locked(project) as db:
        row = db.execute(
            "SELECT id, state, deadline FROM leases WHERE instance_id=?", (instance_id,)
        ).fetchone()
        if row:
            _require_authority(project, _lease(db, row["id"]))
        if row and (
            row["state"] != "ACTIVE"
            or row["deadline"] is None
            or time.time() >= row["deadline"]
        ):
            raise ValueError(
                "managed Vast lease cannot admit new work in this state or after its deadline"
            )
        if row:
            # Write ahead of the independent remote journal. An interrupted or
            # lost journal cannot turn an outstanding artifact into a safe delete.
            with db:
                for run_id in run_ids:
                    if not isinstance(run_id, str) or not re.fullmatch(
                        "[0-9a-f]{32}", run_id
                    ):
                        raise ValueError("invalid Vast research run id")
                    prior = db.execute(
                        "SELECT instance_id FROM rental_runs WHERE run_id=?", (run_id,)
                    ).fetchone()
                    if prior and prior[0] != instance_id:
                        raise ValueError("remote run already belongs to another rental")
                    db.execute(
                        "INSERT OR IGNORE INTO rental_runs VALUES(?,?)",
                        (instance_id, run_id),
                    )
        yield row["deadline"] if row else None


def admission_deadline(project, instance_id, run_ids):
    """Recheck a recorded launch just before its RPC without taking the billing lock."""
    _integer(instance_id, "instance id")
    expected = set(run_ids)
    if not expected or any(
        not isinstance(rid, str) or not re.fullmatch("[0-9a-f]{32}", rid)
        for rid in expected
    ):
        raise ValueError("Vast admission requires valid recorded run IDs")
    path = _ledger_path(project)
    if not path.is_file():
        raise ValueError("missing Vast resource ownership journal")
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN")
        rental = db.execute(
            "SELECT id FROM leases WHERE instance_id=?", (instance_id,)
        ).fetchone()
        if rental is None:
            return None
        row = _lease(db, rental["id"])
        _require_authority(project, row)
        if (
            row["state"] != "ACTIVE"
            or row["deadline"] is None
            or time.time() >= row["deadline"]
        ):
            raise ValueError(
                "managed Vast lease cannot admit work after its deadline or during cleanup"
            )
        attached = {
            r[0]
            for r in db.execute(
                "SELECT run_id FROM rental_runs WHERE instance_id=?", (instance_id,)
            )
        }
        if not expected <= attached:
            raise ValueError(
                "managed Vast lease has no matching research run reservation"
            )
        return row["deadline"]


def _matching(row, instance):
    return (
        instance["label"] == "labkit-" + row["id"]
        and instance["machine_id"] == row["terms"]["offer"]["machine_id"]
        and _model(instance["gpu_name"]) == row["terms"]["offer"]["gpu_name"]
        and instance["num_gpus"] == row["terms"]["offer"]["num_gpus"]
    )


def inventory(project, api):
    rows = {
        r["instance_id"]: r
        for r in lease_records(project)
        if r["instance_id"] and r["state"] != "DESTROYED"
    }
    account = api.account() if rows else None
    result = []
    for instance in api.instances():
        row = rows.get(instance["id"])
        owned = row and row["terms"]["account"] == account and _matching(row, instance)
        result.append(
            {
                **instance,
                "ownership": "recorded-dedicated" if owned else "external-or-shared",
            }
        )
    return result


def _observe(db, api, row, *, adopt=None):
    """Read authoritative inventory; absence after an ambiguous create proves nothing."""
    key, state, iid = row["id"], row["state"], row["instance_id"]
    if state in {"PLANNED", "DESTROYED"}:
        return row
    if iid is None:
        matches = api.instances(label="labkit-" + key)
        if len(matches) != 1 or not _matching(row, matches[0]):
            return _save(
                db,
                key,
                "UNKNOWN_CREATE",
                note="No unique matching contract yet; investigate provider history",
            )
        iid = matches[0]["id"]
        if row["deadline"] is None:
            return _save(
                db,
                key,
                "UNKNOWN_CREATE",
                note="No durable purchase deadline; this ledger cannot adopt the contract",
            )
        if adopt != iid:
            return _save(
                db,
                key,
                "UNKNOWN_CREATE",
                note=f"Possible contract {iid}; manually verify ownership before adopting",
            )
        with db:
            db.execute(
                "UPDATE leases SET instance_id=?,state='ACTIVE' WHERE id=?", (iid, key)
            )
        row = _lease(db, key)
        state = row["state"]
    matches = api.instances(instance_id=iid)
    if not matches:
        if state == "DESTROYING":
            return _save(db, key, "DESTROYED", observed="absent")
        return _save(
            db,
            key,
            state,
            note="Known contract missing; verify provider history",
            observed="unknown",
        )
    if len(matches) != 1 or not _matching(row, matches[0]):
        return _save(
            db,
            key,
            state,
            note="Contract ownership mismatch; all mutations blocked",
            observed="unknown",
        )
    actual = matches[0]["actual_status"]
    if actual in {"exited", "stopped"} and matches[0]["intended_status"] == "stopped":
        if state != "DESTROYING":
            state = "STOPPED"
    elif state == "STOPPED":
        state = "ACTIVE"  # Started outside LabKit; deadline enforcement applies again.
    return _save(db, key, state, observed=actual)


def _mutate(db, api, record, action, pending_outputs):
    key, iid = record["id"], record["instance_id"]
    if not iid or record["observed"] in {None, "unknown"}:
        raise ValueError("cannot establish ownership of an observable Vast contract")
    if action == "destroy":
        remaining = pending_outputs(iid)
        if remaining:
            raise ValueError(
                f"retrieve and verify pending experiment outputs before destruction: {remaining}"
            )
    state = "STOPPING" if action == "stop" else "DESTROYING"
    _save(db, key, state, note="Provider cleanup confirmation outstanding")
    try:
        api._cleanup(iid, action)
        return _observe(db, api, _lease(db, key))
    except Exception:
        return _save(
            db, key, state, note="Cleanup response unconfirmed; reconcile with provider"
        )


def reconcile(project, api, plan_id, *, adopt=None, enforce_deadline=False):
    with _locked(project) as db:
        row = _lease(db, plan_id)
        if row["state"] in {"PLANNED", "DESTROYED"}:
            return row
        if adopt is not None or enforce_deadline:
            _require_authority(project, row)
        try:
            _account(api, row["terms"])
            row = _observe(db, api, row, adopt=adopt)
        except (ValueError, RuntimeError, OSError):
            return _save(
                db,
                plan_id,
                row["state"],
                note="Provider or ownership observation unavailable",
                observed="unknown",
            )
        if (
            enforce_deadline
            and row["state"] == "ACTIVE"
            and row["deadline"] is not None
            and row["deadline"] <= time.time()
            and row["observed"] not in {None, "unknown"}
        ):
            return _mutate(db, api, row, "stop", None)
        return row


def cleanup(
    project,
    api,
    plan_id,
    action,
    *,
    confirm_instance=None,
    outputs_reviewed=False,
    retry_unconfirmed=False,
):
    with _locked(project) as db:
        row = _lease(db, plan_id)
        _require_authority(project, row)
        if action not in {"stop", "destroy"}:
            raise ValueError("choose stop or destroy")
        if type(confirm_instance) is not int or confirm_instance != row["instance_id"]:
            raise ValueError(
                "explicit numeric confirmation of the owned instance id is required"
            )
        if action == "destroy" and outputs_reviewed is not True:
            raise ValueError(
                "explicit confirmation of verified backups of all remote outputs is required"
            )
        _account(api, row["terms"])
        row = _observe(db, api, row)
        if row["state"] == "DESTROYED" or (
            action == "stop" and row["state"] in {"STOPPED", "DESTROYING"}
        ):
            return row
        if row["state"] in {"DESTROYING", "STOPPING"} and retry_unconfirmed is not True:
            return row
        if row["state"] not in {"ACTIVE", "STOPPED", "STOPPING", "DESTROYING"}:
            raise ValueError("unconfirmed ownership; cleanup refused")
        pending_outputs = None
        if action == "destroy":
            from . import remote

            def pending_outputs(iid):
                expected = {
                    r[0]
                    for r in db.execute(
                        "SELECT run_id FROM rental_runs WHERE instance_id=?", (iid,)
                    )
                }
                if expected:
                    observed = {
                        j["id"]
                        for j in remote.list_jobs(project)
                        if j["instance_id"] == iid
                    }
                    if expected - observed:
                        raise ValueError(
                            "missing remote run journal entries; cannot authorize destruction"
                        )
                return remote.pending_outputs(project, iid)

        return _mutate(db, api, row, action, pending_outputs)
