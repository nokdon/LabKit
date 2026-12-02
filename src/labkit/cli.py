"""Command line entrypoint. Structured commands emit JSON on standard output."""

from __future__ import annotations

import argparse
import json
import os
import platform
import sqlite3
import sys
import time
from pathlib import Path

from . import config, execution, resources, results
from . import backends, remote, remote_cli, vast_cli


def emit(value):
    print(json.dumps(value, indent=2, allow_nan=False, ensure_ascii=True), flush=True)


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(
        prog="labkit", description="Execute and inspect local research experiments"
    )
    root.add_argument(
        "--project",
        type=Path,
        default=Path.cwd(),
        help="research project root (default: current directory)",
    )
    sub = root.add_subparsers(dest="command", required=True)
    remote_cli.add_parser(sub)
    vast_cli.add_parser(sub)
    sub.add_parser("init", help="initialize a project-local queue")
    sub.add_parser(
        "doctor", help="inspect interpreter, storage and optional GPU support"
    )
    for name in ("validate", "run", "sweep"):
        p = sub.add_parser(
            name,
            help="validate and count the design"
            if name == "validate"
            else "submit a design and execute its runs",
        )
        p.add_argument("spec", type=Path, help="YAML file, relative to the project")
        p.add_argument("--backend", choices=tuple(backends.SUPPORTED))
        p.add_argument("--profile", help="name in project labkit.profiles.json")
        p.add_argument(
            "--submission-id",
            help="stable 32-hex remote submission ID for idempotent retry",
        )
        p.add_argument(
            "--max-runs",
            default=config.DEFAULT_LIMIT,
            type=int,
            help="explicit launch/preview limit",
        )
        p.add_argument(
            "--preview",
            action="store_true",
            help="print every resolved run without submitting",
        )
        if name != "validate":
            actions = p.add_mutually_exclusive_group()
            actions.add_argument(
                "--dry-run",
                action="store_true",
                help="validate and count without submitting",
            )
            actions.add_argument(
                "--enqueue",
                action="store_true",
                help="persist the queue without launching",
            )
            p.add_argument(
                "--jobs",
                type=int,
                help="global concurrency ceiling for this dispatcher",
            )
    for name in ("status", "queue"):
        sub.add_parser(
            name,
            help="list run records"
            if name == "status"
            else "list waiting and active runs",
        ).add_argument("--batch")
    p = sub.add_parser("work", help="drain the persistent queue")
    p.add_argument("--batch")
    p.add_argument("--jobs", type=int, default=1)
    sub.add_parser("recover", help="reconcile orphaned attempts")
    for name, description in (
        ("inspect", "show resolved configuration and attempt history"),
        ("logs", "read captured output"),
        ("cancel", "request cancellation"),
        ("retry", "start a fresh attempt of a stopped run"),
        ("reproduce", "submit the same resolved configuration and seed under a new ID"),
    ):
        p = sub.add_parser(name, help=description)
        p.add_argument("run_id")
        if name == "logs":
            p.add_argument("--stream", choices=["stdout", "stderr"], default="stdout")
            p.add_argument("--attempt", type=int)
            p.add_argument("--follow", action="store_true")
        if name == "retry":
            p.add_argument(
                "--resume",
                metavar="CHECKPOINT",
                help="supply a previously registered checkpoint to the script",
            )
        if name in ("retry", "reproduce"):
            p.add_argument("--enqueue", action="store_true")
    p = sub.add_parser(
        "verify", help="check the stored integrity of a successful attempt"
    )
    p.add_argument("run_id")
    p.add_argument("--attempt", type=int)
    p = sub.add_parser(
        "compare", help="compare resolved settings, observed endpoints and environment"
    )
    p.add_argument("left")
    p.add_argument("right")
    p = sub.add_parser(
        "stats", help="summarize one observation per seed, grouped by resolved settings"
    )
    p.add_argument("batch")
    p.add_argument("--metric", required=True)
    p.add_argument("--step", required=True, help="nonnegative step or last")
    p.add_argument(
        "--method",
        dest="methods",
        action="append",
        required=True,
        choices=["mean", "variance", "std", "sem", "quantile", "t_ci", "bootstrap_ci"],
    )
    p.add_argument("--confidence", type=float, default=0.95)
    p.add_argument("--quantile", type=float, default=0.5)
    p.add_argument("--bootstrap-seed", type=int)
    p.add_argument("--n-resamples", type=int, default=10000)
    p.add_argument("--missing", choices=["error", "omit"], default="error")
    p = sub.add_parser("gpu", help="inspect NVIDIA device telemetry")
    p.add_argument("action", choices=["status"])
    p = sub.add_parser(
        "contrast", help="compare two explicit groups of independent runs"
    )
    p.add_argument("--left", nargs="+", required=True, metavar="RUN_ID")
    p.add_argument("--right", nargs="+", required=True, metavar="RUN_ID")
    p.add_argument("--design", choices=["paired", "unpaired"], required=True)
    p.add_argument("--metric", required=True)
    p.add_argument("--step", required=True)
    p.add_argument(
        "--method",
        dest="methods",
        action="append",
        required=True,
        choices=["mean_difference", "t_ci", "effect_size"],
    )
    p.add_argument("--missing", choices=["error", "omit"], default="error")
    p.add_argument("--confidence", type=float, default=0.95)
    p = sub.add_parser("export", help="write an attributable run or batch report")
    p.add_argument("target", help="run ID or batch ID")
    p.add_argument(
        "--format", choices=["csv", "json", "latex", "markdown"], required=True
    )
    p.add_argument("--output", type=Path, required=True, help="new destination file")
    p.add_argument(
        "--figure",
        dest="figures",
        type=Path,
        action="append",
        default=[],
        help="include a verified LabKit figure from the selected runs",
    )
    p.add_argument("--metric")
    p.add_argument("--step")
    p.add_argument("--method", dest="methods", action="append", default=[])
    p.add_argument("--missing", choices=["error", "omit"], default="error")
    p.add_argument("--confidence", type=float, default=0.95)
    p.add_argument("--quantile", type=float, default=0.5)
    p.add_argument("--bootstrap-seed", type=int)
    p.add_argument("--n-resamples", type=int, default=9999)
    p = sub.add_parser("plot", help="render a traceable scientific figure")
    p.add_argument("run_ids", nargs="+", metavar="RUN_ID")
    p.add_argument("--metric", required=True)
    p.add_argument(
        "--kind",
        required=True,
        choices=[
            "line",
            "scatter",
            "convergence",
            "histogram",
            "ecdf",
            "box",
            "violin",
            "band",
            "sensitivity",
            "heatmap",
        ],
    )
    p.add_argument(
        "--output", type=Path, required=True, help="new PNG, SVG or PDF path"
    )
    p.add_argument("--step", default="last")
    for option in (
        "xlabel",
        "ylabel",
        "title",
        "font-family",
        "parameter",
        "parameter-y",
    ):
        p.add_argument("--" + option)
    for option in ("width", "height", "font-size", "confidence"):
        p.add_argument("--" + option, type=float)
    for option in ("dpi", "bins", "bootstrap-seed", "n-resamples"):
        p.add_argument("--" + option, type=int)
    for option in ("xscale", "yscale"):
        p.add_argument("--" + option, choices=["linear", "log"])
    p.add_argument("--aggregate", choices=["mean"])
    p.add_argument("--interval", choices=["t_ci", "bootstrap_ci"])
    p = sub.add_parser("dashboard", help="open a read-only loopback HTTP listener")
    p.add_argument("--port", type=int, default=8765)
    return root


def _logs(project: Path, args):
    with_stream = None
    try:
        while True:
            run = execution.inspect_run(project, args.run_id)
            if run["attempts"]:
                folder = results.attempt_path(project, run, args.attempt)
                from . import tracking

                number = args.attempt or run["attempts"][-1]["number"]
                finished = run["attempts"][number - 1]["state"] != "RUNNING"
                successful = run["attempts"][number - 1]["state"] == "SUCCEEDED"
                if with_stream is None or successful:
                    offset = with_stream.tell() if with_stream else 0
                    if with_stream:
                        with_stream.close()
                        with_stream = None
                    filename = args.stream + ".log"
                    try:
                        with_stream = tracking.open_log(
                            folder, filename, verified=successful
                        )
                    except tracking.UnboundEvidence:
                        print(
                            "labkit: displaying unverified legacy log", file=sys.stderr
                        )
                        with_stream = tracking.open_log(folder, filename)
                    except FileNotFoundError:
                        pass  # Queued, interrupted or failed before opening its logs.
                    if with_stream:
                        with_stream.seek(offset)
                if with_stream:
                    while chunk := with_stream.read(64 * 1024):
                        sys.stdout.buffer.write(chunk)
                    sys.stdout.buffer.flush()
                if args.follow and args.attempt is None:
                    args.attempt = number
            else:
                finished = run["state"] != "QUEUED"
            if not args.follow or finished:
                return
            time.sleep(0.2)
    finally:
        if with_stream:
            with_stream.close()


def _batch_status(
    project: Path, batch_id: str | None, target_ids: set[str] | None = None
) -> int:
    rows = execution.list_runs(project, batch_id)
    if target_ids is not None:
        rows = [r for r in rows if r["id"] in target_ids]
    emit(
        {
            "batch_id": batch_id,
            "runs": [
                {"id": r["id"], "state": r["state"], "error": r["error"]} for r in rows
            ],
        }
    )
    return int(any(r["state"] != "SUCCEEDED" for r in rows))


def dispatch(args) -> int:
    project = args.project.resolve(strict=True)
    cmd = args.command
    if cmd in ("backend", "remote"):
        emit(remote_cli.dispatch(project, args))
    elif cmd == "cloud":
        if args.provider == "modal":
            from . import modal_cli

            return modal_cli.dispatch(project, args)
        return vast_cli.dispatch(project, args)
    elif cmd == "init":
        execution.initialize(project)
        emit({"project": str(project), "storage": ".labkit"})
    elif cmd in ("doctor", "gpu"):
        try:
            inventory, problem = resources.discover(), None
        except resources.ResourceUnavailable as exc:
            inventory, problem = [], str(exc)
        out = {"devices": inventory, "gpu_error": problem}
        if cmd == "doctor":
            out.update(
                python=sys.version.split()[0],
                platform=platform.platform(),
                project=str(project),
                sqlite=sqlite3.sqlite_version,
                writable=os.access(project, os.W_OK),
            )
        emit(out)
        return int(cmd == "gpu" and bool(problem))
    elif cmd in ("validate", "run", "sweep"):
        design = config.load(project / args.spec, project)
        route = args.backend or design.execution.get("backend", "local")
        profile = args.profile or (
            design.execution.get("profile") if route != "local" else None
        )
        target = backends.executor(project, route, profile)
        if route == "local" and args.submission_id:
            raise ValueError("--submission-id applies to remote backends")
        if args.preview or cmd == "validate" or args.dry_run:
            out = {
                "name": design.base["name"],
                "planned": design.count,
                "launch_limit": args.max_runs,
            }
            if args.preview:
                out["runs"] = list(design.runs(max_runs=args.max_runs))
            if route != "local":
                width = getattr(args, "jobs", None)
                out.update(
                    remote.prepare(
                        project,
                        design.runs(max_runs=args.max_runs),
                        backend=route,
                        name=profile,
                        jobs=design.base["resources"]["max_parallel"]
                        if width is None
                        else width,
                        dry_run=True,
                    )
                )
            emit(out)
        else:
            jobs = (
                design.base["resources"]["max_parallel"]
                if args.jobs is None
                else args.jobs
            )
            if jobs < 1:
                raise ValueError("--jobs must be positive")
            if design.count > args.max_runs:
                raise ValueError(
                    f"planned {design.count} exceeds --max-runs {args.max_runs}"
                )
            data = target.submit(
                design.runs(max_runs=args.max_runs),
                jobs=jobs,
                enqueue=args.enqueue or route == "local",
                submission_id=args.submission_id,
            )
            if route != "local":
                emit(data)
            elif args.enqueue:
                emit({"batch_id": data["batch_id"], "planned": design.count})
            else:
                print(
                    f"Submitted {design.count} runs in batch {data['batch_id']}",
                    file=sys.stderr,
                    flush=True,
                )
                execution.drain(project, batch_id=data["batch_id"], jobs=jobs)
                return _batch_status(project, data["batch_id"])
    elif cmd in ("status", "queue"):
        rows = execution.list_runs(project, args.batch)
        tracked = remote.list_jobs(project, args.batch)
        if tracked:
            ids = {r["id"] for r in tracked}
            rows = [r for r in rows if r["id"] not in ids] + tracked
        emit(
            rows
            if cmd == "status"
            else [row for row in rows if row["state"] not in remote.TERMINAL]
        )
    elif cmd == "work":
        if args.batch and not execution.list_runs(project, args.batch):
            raise ValueError(f"unknown batch {args.batch!r}")
        targets = {
            row["id"]
            for row in execution.list_runs(project, args.batch)
            if row["state"] in ("QUEUED", "RUNNING")
        }
        execution.drain(
            project, batch_id=args.batch, jobs=args.jobs, selected_ids=targets
        )
        return _batch_status(project, args.batch, targets)
    elif cmd == "recover":
        emit({"interrupted": execution.recover(project)})
    elif cmd == "inspect":
        if remote.find_job(project, args.run_id):
            cached = next(
                j for j in remote.list_jobs(project) if j["id"] == args.run_id
            )
            if cached["sync"] == "VERIFIED":
                emit({**execution.inspect_run(project, args.run_id), "remote": cached})
            else:
                emit(cached)
        else:
            emit(execution.inspect_run(project, args.run_id))
    elif cmd == "verify":
        from . import tracking

        run = execution.inspect_run(project, args.run_id)
        if remote.record_origin(project, run) == "import":
            from .remote_evidence import verify_import

            history = verify_import(project, run["id"])
            if args.attempt is None and run["state"] != "SUCCEEDED":
                emit({**history, "scope": "imported terminal history"})
                return 0
        folder = results.attempt_path(project, run, args.attempt)
        attempt = next(a for a in run["attempts"] if a["number"] == int(folder.name))
        if attempt["state"] != "SUCCEEDED":
            raise ValueError(
                f"attempt {folder.name} has state {attempt['state']} and has no successful completion to verify"
            )
        tracking.verify_outputs(folder, run["config"])
        emit(
            {
                "run_id": run["id"],
                "attempt": attempt["number"],
                "verified": True,
                "outputs": tracking.inventory(folder),
            }
        )
    elif cmd == "logs":
        if remote.find_job(project, args.run_id) and not any(
            j["id"] == args.run_id and j["sync"] == "VERIFIED"
            for j in remote.list_jobs(project)
        ):
            remote_cli.print_logs(project, args)
        else:
            _logs(project, args)
    elif cmd == "cancel":
        if remote.find_job(project, args.run_id):
            emit(remote.cancel(project, args.run_id))
        else:
            execution.cancel(project, args.run_id)
            emit(execution.inspect_run(project, args.run_id))
    elif cmd == "retry":
        if remote.find_job(project, args.run_id):
            raise ValueError(
                "remote job cannot be retried on the laptop; submit a new explicit remote experiment"
            )
        execution.retry(project, args.run_id, resume=args.resume)
        if not args.enqueue:
            execution.drain(project, run_id=args.run_id)
        run = execution.inspect_run(project, args.run_id)
        emit(run)
        return int(not args.enqueue and run["state"] != "SUCCEEDED")
    elif cmd == "reproduce":
        if remote.find_job(project, args.run_id):
            raise ValueError(
                "remote evidence cannot be reproduced implicitly on the laptop; explicitly submit the versioned study"
            )
        original = execution.inspect_run(project, args.run_id)
        if original["state"] != "SUCCEEDED":
            raise ValueError(
                "reproduce requires a completed successful run; use retry for stopped runs"
            )
        from . import tracking

        if remote.record_origin(project, original) != "local":
            raise ValueError(
                "remote execution provenance requires an explicit remote submission"
            )

        # Original version-1 histories can seed a fresh run, but cannot supply
        # verified parent measurements for a comparison.
        legacy = None
        try:
            tracking.verify_outputs(
                results.attempt_path(project, original), original["config"]
            )
        except tracking.UnboundEvidence as exc:
            legacy = str(exc)
        batch = execution.submit(project, [original["config"]], parent_run=args.run_id)
        if args.enqueue:
            emit({"batch_id": batch, "parent_run": args.run_id})
        else:
            execution.drain(project, batch_id=batch)
            run = execution.list_runs(project, batch)[0]
            if legacy:
                emit(
                    {
                        "batch_id": batch,
                        "parent_run": args.run_id,
                        "run_id": run["id"],
                        "state": run["state"],
                        "comparison_unavailable": legacy,
                    }
                )
            else:
                emit(
                    {
                        "batch_id": batch,
                        **results.compare_runs(project, args.run_id, run["id"]),
                    }
                )
            return int(run["state"] != "SUCCEEDED")
    elif cmd == "compare":
        emit(results.compare_runs(project, args.left, args.right))
    elif cmd == "stats":
        emit(
            results.batch_analysis(
                project,
                args.batch,
                metric=args.metric,
                step=args.step,
                methods=args.methods,
                confidence=args.confidence,
                bootstrap_seed=args.bootstrap_seed,
                n_resamples=args.n_resamples,
                missing=args.missing,
                quantile=args.quantile,
            )
        )
    elif cmd in ("contrast", "export", "plot"):
        options = {
            k: v
            for k, v in vars(args).items()
            if k not in ("project", "command") and v is not None
        }
        if cmd == "contrast":
            left, right = options.pop("left"), options.pop("right")
            emit(results.contrast(project, left, right, **options))
        elif cmd == "export":
            from .reporting import export

            emit(export(project, **options))
        else:
            from .visualization import plot_runs

            emit(plot_runs(project, **options))
    elif cmd == "dashboard":
        from .dashboard import serve

        serve(project, port=args.port)
    return 0


def main(argv=None) -> int:
    args = parser().parse_args(argv)
    try:
        return dispatch(args)
    except KeyboardInterrupt:
        print(
            "Dispatcher interrupted. Inspect queued and running work with labkit status.",
            file=sys.stderr,
        )
        return 130
    except (
        ValueError,
        OSError,
        RuntimeError,
        sqlite3.Error,
        ImportError,
        OverflowError,
    ) as exc:
        print(f"labkit: {exc}", file=sys.stderr)
        return 2
