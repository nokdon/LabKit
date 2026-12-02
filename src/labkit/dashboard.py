"""Loopback-only historical and live monitor with an explicitly read-only route table."""

from __future__ import annotations

import json
import os
import sqlite3
import sys
from collections import Counter, deque
from datetime import UTC, datetime
from functools import partial
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import resources as package_files
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from . import execution, remote, resources, results, snapshots, tracking, vast

_ASSETS = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/app.js": ("app.js", "application/javascript; charset=utf-8"),
    "/style.css": ("style.css", "text/css; charset=utf-8"),
}
_ROUTES = {
    "/api/overview": (),
    "/api/resources": (),
    "/api/run": ("run", "attempt"),
    "/api/compare": ("left", "right"),
    "/api/stats": (
        "batch",
        "metric",
        "step",
        "method",
        "confidence",
        "seed",
        "missing",
        "resamples",
        "quantile",
    ),
    "/api/pairs": (
        "batch",
        "metric",
        "step",
        "left",
        "right",
        "method",
        "confidence",
        "missing",
    ),
}


def _imported_snapshots(project: Path) -> dict[str, str]:
    with execution._connection(project) as db:
        if db.execute(
            "SELECT 1 FROM sqlite_master WHERE name='remote_imports'"
        ).fetchone():
            return dict(db.execute("SELECT run_id,snapshot FROM remote_imports"))
        return {}


def _frozen_design(project: Path, batch_id: str) -> dict[str, tuple[int, dict]]:
    batch = remote._batch(project, batch_id)
    manifest = json.loads(batch["manifest"])
    if snapshots.digest(manifest) != batch["snapshot"]:
        raise ValueError("remote design manifest checksum mismatch")
    configs = manifest["configs"]
    return dict(
        zip(remote._ids(batch_id, len(configs)), enumerate(configs), strict=True)
    )


def _bound_config(design, job):
    match = design.get(job["id"])
    if match is None:
        raise ValueError("remote job is missing from its frozen design")
    ordinal, cfg = match
    if (ordinal, cfg["seed"], cfg["name"]) != (
        job["ordinal"],
        job["seed"],
        job["name"],
    ):
        raise ValueError("remote job identity differs from its frozen design")
    return cfg


def overview(project: Path) -> dict:
    rows = (
        execution.list_runs(project) if execution._database(project).is_file() else []
    )
    fields = (
        "id",
        "name",
        "batch_id",
        "state",
        "seed",
        "tags",
        "description",
        "created_at",
        "finished_at",
        "parent_run",
        "error",
    )
    records = {
        row["id"]: {**{k: row[k] for k in fields}, "backend": "local"} for row in rows
    }
    imports = _imported_snapshots(project) if rows else {}
    for rid in imports.keys() & records.keys():
        records[rid]["backend"] = "remote archive"
    batches = {}
    for job in remote.list_jobs(project):
        bid = job["batch_id"]
        if bid not in batches:
            batches[bid] = _frozen_design(project, bid)
        cfg = _bound_config(batches[bid], job)
        if job["sync"] == "VERIFIED" and imports.get(job["id"]) != job["snapshot"]:
            job = {**job, "state": "UNKNOWN", "sync": "INTEGRITY_ERROR"}
        records[job["id"]] = {
            **records.get(job["id"], {}),
            **{
                key: job[key]
                for key in (
                    "id",
                    "name",
                    "batch_id",
                    "state",
                    "seed",
                    "backend",
                    "profile",
                    "created_at",
                    "connection",
                    "sync",
                )
            },
            "tags": cfg["tags"],
            "description": cfg["description"],
        }
    ordered = sorted(
        records.values(), key=lambda item: item["created_at"], reverse=True
    )
    return {
        "project": project.name,
        "counts": dict(Counter(r["state"] for r in ordered)),
        "runs": ordered,
    }


def _rentals(project: Path) -> list[dict]:
    records = []
    for lease in vast.lease_records(project):
        terms = lease["terms"]
        records.append(
            {
                "plan_id": lease["id"],
                "instance_id": lease["instance_id"],
                "state": lease["state"],
                "observed": lease["observed"],
                "deadline": lease["deadline"],
                "warning": lease["warning"],
                "note": lease["note"],
                "hourly_usd": terms["estimate"]["hourly_usd"],
                "estimated_total_usd": terms["estimate"]["estimated_total_usd"],
                "confirmed_bill_usd": terms["estimate"]["confirmed_bill_usd"],
                "reported_usage": lease.get("reported_usage"),
            }
        )
    return records


def _tail(path: Path, limit: int = 16384, *, verified: bool = False) -> dict:
    try:
        with tracking.open_log(path.parent, path.name, verified=verified) as stream:
            size = os.fstat(stream.fileno()).st_size
            stream.seek(max(0, size - limit))
            return {
                "text": stream.read(limit).decode(errors="replace"),
                "bytes": size,
                "truncated": size > limit,
            }
    except FileNotFoundError:
        return {"text": "", "bytes": 0, "truncated": False}


def run_detail(project: Path, run_id: str, attempt: int | None = None) -> dict:
    job = None
    located = remote.find_job(project, run_id)
    if located:
        bid, _ = located
        job = next(
            item for item in remote.list_jobs(project, bid) if item["id"] == run_id
        )
        if job["sync"] != "VERIFIED":
            cfg = _bound_config(_frozen_design(project, bid), job)
            history = job["remote_attempts"]
            number = (
                attempt
                if attempt is not None
                else (history[-1]["number"] if history else None)
            )
            if number is not None and not any(a["number"] == number for a in history):
                raise ValueError("unknown observed remote attempt")
            return {
                "run": {
                    **{k: job[k] for k in ("id", "batch_id", "state", "name", "seed")},
                    "description": cfg["description"],
                    "config": cfg,
                    "attempts": history,
                },
                "selected": number,
                "remote": job,
                "cached_only": True,
            }
    run = execution.inspect_run(project, run_id)
    payload = {"run": run, "selected": None}
    if job is not None or remote.record_origin(project, run) == "import":
        from .remote_evidence import verify_import

        marker = verify_import(project, run_id)
        if job and marker["snapshot"] != job["snapshot"]:
            raise ValueError("verified remote entry has no matching import marker")
        payload["remote"] = job or {
            "backend": "remote archive",
            "connection": "MISSING_CATALOG",
            "sync": "VERIFIED",
            "snapshot": marker["snapshot"],
        }
    if not run["attempts"] and attempt is None:
        return payload
    folder = results.attempt_path(project, run, attempt)
    number = int(folder.name)
    record = next(a for a in run["attempts"] if a["number"] == number)
    tail = deque(maxlen=1500)
    count = 0
    environment = tracking.read_environment(
        folder, verified=record["state"] == "SUCCEEDED"
    )
    for event in tracking.read_metrics(
        folder,
        live=record["state"] == "RUNNING",
        verified=record["state"] == "SUCCEEDED",
    ):
        count += 1
        tail.append(event)
    finished = record["state"] == "SUCCEEDED"
    outputs = tracking.inventory(folder, verified=finished)
    for output in outputs:
        path = tracking.owned_path(folder, output["path"])
        output["present"] = path.is_file()
        output["size_matches"] = (
            output["present"] and path.stat().st_size == output["size"]
        )
    elapsed = record["duration"]
    if elapsed is None and record["state"] == "RUNNING":
        elapsed = (
            datetime.now(UTC) - datetime.fromisoformat(record["started_at"])
        ).total_seconds()
    payload.update(
        selected=number,
        elapsed_seconds=elapsed,
        metrics=list(tail),
        metric_count=count,
        outputs=outputs,
        environment=environment,
        folder=str(folder.relative_to(project)),
        progress=tracking.read_sidecar(folder, "progress.json", verified=finished),
        metadata=tracking.read_sidecar(folder, "metadata.json", verified=finished),
        stdout=_tail(folder / "stdout.log", verified=finished),
        stderr=_tail(folder / "stderr.log", verified=finished),
    )
    return payload


def _telemetry() -> dict:
    try:
        devices, problem = resources.discover(), None
    except resources.ResourceUnavailable as exc:
        devices, problem = [], str(exc)
    with Path("/proc/stat").open() as stream:
        counts = [int(value) for value in stream.readline().split()[1:9]]
    return {
        "devices": devices,
        "gpu_error": problem,
        "load": os.getloadavg(),
        "cpu_total": sum(counts),
        "cpu_idle": counts[3] + counts[4],
    }


def _response(project: Path, route: str, query: dict) -> dict:
    if route == "/api/overview":
        return overview(project)
    if route == "/api/resources":
        from . import modal_control

        return {
            **_telemetry(),
            "rentals": _rentals(project),
            "sandboxes": modal_control.lease_records(project),
        }
    if route == "/api/run":
        return run_detail(
            project, query["run"], int(query["attempt"]) if "attempt" in query else None
        )
    if route == "/api/compare":
        return results.compare_runs(project, query["left"], query["right"])
    if route == "/api/stats":
        count = int(query.get("resamples", 9999))
        if not 2 <= count <= 100000:
            raise ValueError("dashboard bootstrap resamples must be 2–100000")
        return results.batch_analysis(
            project,
            query["batch"],
            metric=query["metric"],
            step=query["step"],
            methods=[query["method"]],
            missing=query.get("missing", "error"),
            confidence=float(query.get("confidence", 0.95)),
            bootstrap_seed=int(query["seed"]) if query.get("seed") else None,
            n_resamples=count,
            quantile=float(query.get("quantile", 0.5)),
        )
    # Resolve each selected group's anchor to the full batch cohort, including failed runs.
    remote.require_complete_batch(project, query["batch"])
    anchors = [execution.inspect_run(project, query[key]) for key in ("left", "right")]
    if any(run["batch_id"] != query["batch"] for run in anchors):
        raise ValueError("selected groups must belong to this batch")

    def design(run):
        return json.dumps(
            {k: v for k, v in run["config"].items() if k != "seed"}, sort_keys=True
        )

    groups = {design(anchor): [] for anchor in anchors}
    if len(groups) != 2:
        raise ValueError("choose two different parameter groups")
    for row in execution.list_runs(project, query["batch"]):
        signature = design(execution.inspect_run(project, row["id"]))
        if signature in groups:
            groups[signature].append(row["id"])
    return results.contrast(
        project,
        *groups.values(),
        metric=query["metric"],
        step=query["step"],
        methods=[query["method"]],
        design="paired",
        missing=query.get("missing", "error"),
        confidence=float(query.get("confidence", 0.95)),
    )


def _check_browser_numbers(value: object) -> None:
    """Never transmit an exact Python integer that a browser JSON parser can round."""
    if type(value) is int and abs(value) > 2**53 - 1:
        raise ValueError(
            "This record exceeds the browser's exact integer range. "
            "Use the CLI, Python API or raw JSON for exact values."
        )
    if isinstance(value, dict):
        for item in value.values():
            _check_browser_numbers(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            _check_browser_numbers(item)


class _Handler(BaseHTTPRequestHandler):
    server_version = "LabKit"
    sys_version = ""

    def __init__(self, *args, project: Path, **kwargs):
        self.project = project
        super().__init__(*args, **kwargs)

    def log_message(self, format, *args):
        pass

    def _send(self, status: int, content: bytes, mime: str = "application/json"):
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(content)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; object-src 'none'; frame-ancestors 'none'; base-uri 'none'",
        )
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(content)

    def do_GET(self):
        try:
            allowed = {
                f"{host}:{self.server.server_port}"
                for host in ("localhost", "127.0.0.1")
            }
            if self.server.server_port == 80:
                allowed.update(("localhost", "127.0.0.1"))
            if self.headers.get("Host", "") not in allowed:
                self._send(HTTPStatus.FORBIDDEN, b'{"error":"unrecognized host"}')
                return
            url = urlsplit(self.path)
            if url.path in _ASSETS and not url.query:
                name, mime = _ASSETS[url.path]
                content = (
                    package_files.files("labkit").joinpath("web", name).read_bytes()
                )
                self._send(HTTPStatus.OK, content, mime)
                return
            if url.path not in _ROUTES:
                self._send(HTTPStatus.NOT_FOUND, b'{"error":"unknown route"}')
                return
            fields = parse_qs(
                url.query,
                strict_parsing=True,
                keep_blank_values=True,
                max_num_fields=16,
            )
            if fields.keys() - set(_ROUTES[url.path]) or any(
                len(v) != 1 for v in fields.values()
            ):
                raise ValueError("unexpected or repeated query parameter")
            result = _response(
                self.project,
                url.path,
                {key: values[0] for key, values in fields.items()},
            )
            _check_browser_numbers(result)
            self._send(HTTPStatus.OK, json.dumps(result, allow_nan=False).encode())
        except (BrokenPipeError, ConnectionResetError):
            return
        except (ValueError, KeyError, OSError, RuntimeError, sqlite3.Error) as exc:
            self._send(HTTPStatus.BAD_REQUEST, json.dumps({"error": str(exc)}).encode())

    do_HEAD = do_GET

    def do_POST(self):
        self._send(HTTPStatus.METHOD_NOT_ALLOWED, b'{"error":"read-only dashboard"}')

    do_PUT = do_PATCH = do_DELETE = do_POST


def server(project: Path, port: int = 0) -> ThreadingHTTPServer:
    project = project.resolve(strict=True)
    return ThreadingHTTPServer(("127.0.0.1", port), partial(_Handler, project=project))


def serve(project: Path, port: int = 8765) -> None:
    with server(project, port) as httpd:
        print(
            f"LabKit dashboard at http://127.0.0.1:{httpd.server_port}/",
            file=sys.stderr,
            flush=True,
        )
        httpd.serve_forever()
