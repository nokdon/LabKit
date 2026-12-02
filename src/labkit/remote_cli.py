"""Command surfaces for durable remote work. Dashboard reads the same local catalog."""

import sys
import time

from . import backends, remote


def add_parser(sub):
    p = sub.add_parser(
        "backend", help="list supported backends or inspect their environment"
    )
    actions = p.add_subparsers(dest="action", required=True)
    actions.add_parser("list")
    p = actions.add_parser("doctor")
    p.add_argument("profile", nargs="?")
    p = sub.add_parser(
        "remote", help="manage SSH submissions, observations and verified imports"
    )
    actions = p.add_subparsers(dest="action", required=True)
    actions.add_parser("doctor").add_argument("profile")
    p = actions.add_parser(
        "status", help="read the local journal, or observe one run from its host"
    )
    p.add_argument("run_id", nargs="?")
    p.add_argument("--batch")
    for action in ("dispatch", "recover", "abort-staged"):
        actions.add_parser(action).add_argument("batch")
    p = actions.add_parser(
        "sync", help="import a terminal run or retrieve named registered files"
    )
    p.add_argument("run_id")
    p.add_argument("--file", action="append", dest="selection")
    p.add_argument("--attempt", type=int)
    actions.add_parser("cancel").add_argument("run_id")


def dispatch(project, args):
    action = args.action
    if args.command == "backend":
        if action == "list":
            return [
                {
                    "backend": name,
                    "capabilities": cls.capabilities,
                    "output_retention": "manual",
                    "infrastructure_cleanup": cls.infrastructure_cleanup,
                }
                for name, cls in backends.SUPPORTED.items()
            ]
        return (
            remote.doctor(project, args.profile)
            if args.profile
            else backends.LocalExecutor(project).inspect()
        )
    if action == "doctor":
        return remote.doctor(project, args.profile)
    if action == "status":
        return (
            remote.status(project, args.run_id)
            if args.run_id
            else remote.list_jobs(project, args.batch)
        )
    if action == "dispatch":
        return remote.send(project, args.batch)
    if action == "abort-staged":
        return remote.abort_staged(project, args.batch)
    if action == "recover":
        return remote.recover(project, args.batch)
    if action == "cancel":
        return remote.cancel(project, args.run_id)
    return remote.sync(
        project, args.run_id, selection=args.selection, attempt=args.attempt
    )


def print_logs(project, args):
    offset = 0
    attempt = args.attempt
    while True:
        record = remote.logs(
            project, args.run_id, stream=args.stream, attempt=attempt, offset=offset
        )
        sys.stdout.write(record["text"])
        sys.stdout.flush()
        attempt = record.get("attempt") or attempt
        if record["next_offset"] != offset:
            offset = record["next_offset"]
            continue
        if not args.follow or record["finished"]:
            return
        time.sleep(1)
