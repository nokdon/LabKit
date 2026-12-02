"""Experimental Modal batch preparation and read-only result transport."""

from __future__ import annotations

import codecs
import hashlib
import json
import re
import uuid
from decimal import Context, Decimal, ROUND_CEILING, localcontext

from . import config, execution, remote, snapshots, tracking, vast

RATES = {
    "gpu_hour_usd",
    "cpu_core_hour_usd",
    "memory_gib_hour_usd",
    "storage_gib_month_usd",
    "egress_gib_usd",
    "estimated_retained_gib",
    "estimated_egress_gib",
    "retention_days",
    "reserve_usd",
    "max_hourly_usd",
    "max_total_usd",
    "max_concurrent",
    "quoted_at",
}


def profile(project, name):
    item = remote.read_profile(project, name)
    required = {
        "backend",
        "environment",
        "app_id",
        "app_name",
        "image_id",
        "volume_id",
        "volume_name",
        "gpu",
        "cpu",
        "memory_mib",
        "timeout",
        "budget",
    }
    if (
        set(item) - required - {"files", "inputs", "dependencies"}
        or not required <= item.keys()
        or item["backend"] != "modal"
    ):
        raise ValueError("invalid or incomplete Modal profile")
    for field, prefix in [("app_id", "ap"), ("image_id", "im"), ("volume_id", "vo")]:
        if not isinstance(item[field], str) or not re.fullmatch(
            prefix + r"-[A-Za-z0-9]+", item[field]
        ):
            raise ValueError(f"{field} must name an existing immutable Modal object")
    for field in ("environment", "app_name", "volume_name"):
        if not isinstance(item[field], str) or not re.fullmatch(
            r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,62}", item[field]
        ):
            raise ValueError(f"invalid Modal {field}")
    if item["gpu"] is not None and (
        not isinstance(item["gpu"], str)
        or not re.fullmatch(r"[A-Z0-9][A-Z0-9_-]*(?::[1-8])?", item["gpu"])
    ):
        raise ValueError(
            "gpu must be null or a single explicit model with optional :count"
        )
    if type(item["cpu"]) not in (int, float) or not 0.125 <= item["cpu"] <= 128:
        raise ValueError("cpu must be between 0.125 and 128")
    if type(item["memory_mib"]) is not int or not 128 <= item["memory_mib"] <= 2**20:
        raise ValueError("invalid fixed memory_mib")
    if type(item["timeout"]) is not int or not 1 <= item["timeout"] <= 86400:
        raise ValueError("Modal timeout must be 1..86400 seconds")
    for role in ("files", "inputs", "dependencies"):
        if not isinstance(item.get(role, []), list):
            raise ValueError(f"Modal {role} must be a list of explicit files")
    quote(item)
    return item


def gpu_count(item):
    if item["gpu"] is None:
        return 0
    return int(item["gpu"].split(":")[1]) if ":" in item["gpu"] else 1


def quote(item):
    with localcontext(Context(prec=128, rounding=ROUND_CEILING)):
        return _quote(item)


def _quote(item):
    budget = item["budget"]
    if not isinstance(budget, dict) or set(budget) != RATES:
        raise ValueError(f"Modal budget requires {sorted(RATES)}")
    q = {k: vast._amount(v, k) for k, v in budget.items()}
    for field in ("retention_days", "max_concurrent", "quoted_at"):
        vast._integer(budget[field], field)
    if (
        not q["cpu_core_hour_usd"]
        or not q["memory_gib_hour_usd"]
        or gpu_count(item)
        and not q["gpu_hour_usd"]
    ):
        raise ValueError(
            "a positive unit price is required for each requested compute resource"
        )
    if not q["storage_gib_month_usd"] or not q["estimated_retained_gib"]:
        raise ValueError(
            "authorize persistent Volume storage, including the deletion tail"
        )
    rate = (
        q["gpu_hour_usd"] * gpu_count(item)
        + q["cpu_core_hour_usd"] * Decimal(str(item["cpu"]))
        + q["memory_gib_hour_usd"] * Decimal(item["memory_mib"]) / 1024
    )
    estimate = (
        rate * Decimal(item["timeout"]) / 3600
        + q["egress_gib_usd"] * q["estimated_egress_gib"]
        + q["reserve_usd"]
        + q["storage_gib_month_usd"]
        * q["estimated_retained_gib"]
        * (q["retention_days"] + 4)
        / 30
    )
    if rate > q["max_hourly_usd"] or estimate > q["max_total_usd"]:
        raise ValueError("Modal estimate exceeds financial authorization limits")
    return {
        "hourly_usd": str(rate),
        "estimated_total_usd": str(estimate),
        "confirmed_bill_usd": None,
    }


def validate_resources(project, name, request):
    p = profile(project, name)
    r = config.resource_request(request)
    if r["gpus"] > gpu_count(p) and not r["allow_cpu_fallback"]:
        raise ValueError("Modal Sandbox GPU count cannot satisfy this run")
    return {
        "requested": r,
        "sandbox_gpu": p["gpu"],
        "reservation": False,
        "physical_placement": "unverified",
    }


def plan_from(row):
    p = json.loads(row["locator"])
    manifest = json.loads(row["manifest"])
    if snapshots.digest(manifest) != row["snapshot"]:
        raise ValueError("frozen Modal manifest differs from snapshot digest")
    return {
        "batch_id": row["id"],
        "queue_id": uuid.uuid5(uuid.UUID(hex=row["id"]), "modal-queue").hex,
        "run_ids": remote._ids(row["id"], len(manifest["configs"])),
        "snapshot": row["snapshot"],
        "manifest": manifest,
        "jobs": row["jobs"],
        **{
            k: p[k]
            for k in (
                "app_id",
                "volume_id",
                "image_id",
                "gpu",
                "cpu",
                "memory_mib",
                "timeout",
            )
        },
    }


def prepare(project, configs, *, name, jobs=1, submission_id=None, dry_run=False):
    from . import modal_control

    p = profile(project, name)
    if type(jobs) is not int or not 1 <= jobs <= 65535:
        raise ValueError("jobs must be 1..65535")
    configs = list(configs)
    for c in configs:
        request = config.resource_request(c["resources"])
        if request["gpus"] > gpu_count(p) and not request["allow_cpu_fallback"]:
            raise ValueError("Modal Sandbox GPU count cannot satisfy this run")
    manifest = snapshots.build(
        project,
        configs,
        p.get("files", []),
        p.get("dependencies", []),
        p.get("inputs", []),
        cache=not dry_run,
    )
    byte_count = sum(
        {f["sha256"]: f["size"] for f in manifest["files"]}.values()
    ) + len(snapshots.canonical(manifest))
    with localcontext(Context(prec=128, rounding=ROUND_CEILING)):
        authorized_bytes = (
            vast._amount(
                p["budget"]["estimated_retained_gib"], "estimated_retained_gib"
            )
            * 2**30
        )
    if Decimal(byte_count) > authorized_bytes:
        raise ValueError("declared input bytes alone exceed the storage estimate")
    summary = {
        "backend": "modal",
        "profile": name,
        "snapshot": snapshots.digest(manifest),
        "planned": len(configs),
        "estimate": quote(p),
    }
    if dry_run:
        return {**summary, "dry_run": True, "files": manifest["files"]}
    batch = submission_id if submission_id is not None else uuid.uuid4().hex
    ids = remote._ids(batch, len(configs))
    row = {
        "id": batch,
        "snapshot": summary["snapshot"],
        "manifest": remote._dump(manifest),
        "jobs": jobs,
        "locator": remote._dump(p),
    }
    plan = plan_from(row)
    result = {**summary, "batch_id": batch, "run_ids": ids}
    execution.initialize(project)
    with remote._lock(project, batch, purpose="prepare"):
        if remote._path(project).exists():
            with remote._db(project) as db:
                old = db.execute(
                    "SELECT * FROM batches WHERE id=?", (batch,)
                ).fetchone()
            if old:
                if (
                    old["backend"] != "modal"
                    or old["profile"] != name
                    or any(old[k] != v for k, v in row.items())
                ):
                    raise ValueError(
                        "submission ID already belongs to a different design or destination"
                    )
                if [j["id"] for j in remote.list_jobs(project, batch)] != ids:
                    raise ValueError("stored Modal cohort conflicts with the plan")
                modal_control.require_plan(project, batch, p, plan)
                return result
        with execution._connection(project) as db:
            if db.execute(
                "SELECT 1 FROM runs WHERE batch_id=? OR id=? OR id IN (SELECT value FROM json_each(?))",
                (batch, batch, remote._dump(ids)),
            ).fetchone():
                raise ValueError("Modal ID collides with existing local research")
        modal_control.register(project, batch, p, plan)
        with remote._db(project, create=True) as db:
            db.execute(
                "INSERT INTO batches(id,backend,profile,locator,snapshot,manifest,jobs,phase,created,queue_id) VALUES(?,'modal',?,?,?,?,?,'PREPARED',?,?)",
                (
                    batch,
                    name,
                    row["locator"],
                    row["snapshot"],
                    row["manifest"],
                    jobs,
                    execution._now(),
                    plan["queue_id"],
                ),
            )
            db.executemany(
                "INSERT INTO jobs(id,batch,ordinal,name,seed) VALUES(?,?,?,?,?)",
                [
                    (rid, batch, i, c["name"], c["seed"])
                    for i, (rid, c) in enumerate(zip(ids, configs, strict=True))
                ],
            )
    return result


class ArchiveTransport:
    def __init__(self, project, row, api, plan, *, sandbox_id):
        if not isinstance(sandbox_id, str) or not re.fullmatch(
            r"sb-[A-Za-z0-9]+", sandbox_id
        ):
            raise ValueError("archive requires an attributable provider Sandbox ID")
        self.sandbox_id = sandbox_id
        self.project, self.row, self.api, self.plan = project, row, api, plan
        self.records = {}

    def call(self, op, payload, *, destination=None):
        p = self.plan
        qid = p["queue_id"]
        if op == "doctor":
            return {
                "queue_id": qid,
                "protocol": snapshots.PROTOCOL,
                "labkit_version": snapshots.PACKAGE_VERSION,
                "source": "planned archive protocol; each published run has independently validated receipts",
            }
        rid = payload.get("run_id")
        if (
            payload.get("queue_id") != qid
            or payload.get("snapshot") != p["snapshot"]
            or rid not in p["run_ids"]
        ):
            raise ValueError("Modal request attribution mismatch")
        record = self._record(rid)
        if op == "status":
            return {"queue_id": qid, "run": record["run"], "snapshot": p["snapshot"]}
        desc = next(
            (
                d
                for d in record["descriptors"]
                if d["attempt"] == payload.get("attempt")
            ),
            None,
        )
        if desc is None:
            raise ValueError("unknown Modal attempt")
        if op == "manifest":
            return {**desc, "queue_id": qid}
        if op not in ("logs", "get"):
            raise ValueError("unsupported operation on an immutable Modal archive")
        name = payload["filename"] if op == "logs" else payload["path"]
        file = next((f for f in desc["files"] if f["path"] == name), None)
        if not file or op == "logs" and name not in ("stdout.log", "stderr.log"):
            raise ValueError("file not present in registered Modal archive")
        if op == "get":
            self._download(file, destination)
            return {"queue_id": qid, "size": file["size"]}
        return self._log_page(file, desc["attempt"], payload.get("offset", 0))

    def _published_bytes(self, path, rid):
        try:
            yield from self.api.read(path)
        except FileNotFoundError:
            remote._update(
                self.project,
                "UPDATE jobs SET connection='AWAITING_PUBLICATION',updated=? WHERE id=? AND batch=?",
                (execution._now(), rid, self.plan["batch_id"]),
            )
            raise FileNotFoundError(
                "the Volume is reachable but this run has no published outcome; reconcile the Sandbox and inspect its retained Volume"
            ) from None

    def _record(self, rid):
        p = self.plan
        qid = p["queue_id"]
        if rid not in self.records:
            path = f"labkit/{p['batch_id']}/runs/{rid}/descriptor.json"
            with remote._db(self.project) as db:
                db.execute(
                    "CREATE TABLE IF NOT EXISTS modal_descriptors(plan TEXT,run TEXT,bytes BLOB,digest TEXT,PRIMARY KEY(plan,run))"
                )
                saved = db.execute(
                    "SELECT bytes,digest FROM modal_descriptors WHERE plan=? AND run=?",
                    (snapshots.digest(p), rid),
                ).fetchone()
            body = bytearray(saved["bytes"]) if saved else bytearray()
            if saved and hashlib.sha256(body).hexdigest() != saved["digest"]:
                raise ValueError("locally cached Modal descriptor has changed")
            for chunk in () if saved else self._published_bytes(path, rid):
                if len(body) + len(chunk) > 128 * 1024**2:
                    raise ValueError("Modal result descriptor is too large")
                body.extend(chunk)
            record = tracking._json(bytes(body))
            if (
                record.get("plan_sha256") != snapshots.digest(p)
                or record.get("sandbox_id") != self.sandbox_id
                or record.get("image_id") != p["image_id"]
                or record.get("queue_id") != qid
                or record.get("snapshot") != p["snapshot"]
                or record.get("run", {}).get("id") != rid
            ):
                raise ValueError(
                    "Modal volume record is not attributable to the authorized plan"
                )
            config = p["manifest"]["configs"][p["run_ids"].index(rid)]
            from . import remote_evidence

            remote_evidence._validate(
                record["run"],
                rid,
                p["batch_id"],
                config,
                p["snapshot"],
                record["descriptors"],
                full=True,
            )
            if not saved:
                checksum = hashlib.sha256(body).hexdigest()
                with remote._db(self.project) as db:
                    db.execute(
                        "INSERT OR IGNORE INTO modal_descriptors VALUES(?,?,?,?)",
                        (snapshots.digest(p), rid, bytes(body), checksum),
                    )
                    if (
                        db.execute(
                            "SELECT digest FROM modal_descriptors WHERE plan=? AND run=?",
                            (snapshots.digest(p), rid),
                        ).fetchone()[0]
                        != checksum
                    ):
                        raise ValueError(
                            "conflicting Modal publication for the same run"
                        )
            self.records[rid] = record
        return self.records[rid]

    def _download(self, file, dst):
        path = f"labkit/{self.plan['batch_id']}/results/{file['sha256']}"
        size = 0
        hasher = hashlib.sha256()
        with dst.open("wb") as out:
            for chunk in self.api.read(path):
                size += len(chunk)
                if size > file["size"]:
                    raise ValueError("oversized Modal result")
                hasher.update(chunk)
                out.write(chunk)
        if size != file["size"] or hasher.hexdigest() != file["sha256"]:
            raise ValueError("Modal result checksum mismatch")

    def _log_page(self, file, number, offset):
        qid = self.plan["queue_id"]
        if type(offset) is not int or not 0 <= offset <= file["size"]:
            raise ValueError("invalid log offset")
        from . import remote_evidence

        cache = snapshots.safe_root(
            execution._base(self.project) / "remote" / "evidence-blobs"
        )
        cache.mkdir(parents=True, exist_ok=True)
        local = cache / file["sha256"]

        def stamp(st):
            return json.dumps(
                [st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns]
            )

        with remote._db(self.project) as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS modal_log_cache(sha TEXT PRIMARY KEY,stamp TEXT NOT NULL)"
            )
            saved = db.execute(
                "SELECT stamp FROM modal_log_cache WHERE sha=?", (file["sha256"],)
            ).fetchone()
        if not saved or not local.exists() or stamp(local.lstat()) != saved["stamp"]:
            remote_evidence._cached(
                cache,
                file,
                lambda _number, _name, dst: self._download(file, dst),
                number,
            )
            with remote._db(self.project) as db:
                db.execute(
                    "INSERT OR REPLACE INTO modal_log_cache VALUES(?,?)",
                    (file["sha256"], stamp(local.lstat())),
                )
        with tracking._plain_reader(local) as src:
            src.seek(offset)
            data = src.read(65536)
            decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
            decoded = decoder.decode(data, final=offset + len(data) == file["size"])
            held, _ = decoder.getstate()
        return {
            "queue_id": qid,
            "text": decoded,
            "next_offset": offset + len(data) - len(held),
            "attempt": number,
        }


def expected_runtime(project, row):
    from . import modal_control

    plan = plan_from(row)
    p = json.loads(row["locator"])
    lease = modal_control.require_plan(project, row["id"], p, plan)
    if (
        lease["state"] not in {"RUNNING", "STOPPING", "TERMINATED", "RELEASED"}
        or not lease["sandbox_id"]
    ):
        raise ValueError(
            "Modal archive requires a positively identified Sandbox; authorize or reconcile the batch"
        )
    return {
        "sandbox_id": modal_control._id(lease["sandbox_id"]),
        "image_id": p["image_id"],
    }


def transport(project, row, *, require_active=False):
    from . import modal_control

    runtime = expected_runtime(project, row)
    p = json.loads(row["locator"])
    return ArchiveTransport(
        project,
        row,
        modal_control.provider(p, purpose="archive"),
        plan_from(row),
        sandbox_id=runtime["sandbox_id"],
    )
