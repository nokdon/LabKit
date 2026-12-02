"""CLI and detached best-effort deadline watcher for dedicated Vast rentals."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

from . import vast


def add_parser(subparsers):
    cloud = subparsers.add_parser(
        "cloud", help="inspect and authorize cloud infrastructure"
    )
    providers = cloud.add_subparsers(dest="provider", required=True)
    from . import modal_cli

    modal_cli.add_parser(providers)
    provider = providers.add_parser(
        "vast", help="manage experimental Vast.ai rental authorizations"
    )
    commands = provider.add_subparsers(dest="vast_action", required=True)
    offers = commands.add_parser(
        "offers", help="search current rentable on-demand offers"
    )
    offers.add_argument("--gpu")
    offers.add_argument("--count", type=int)
    offers.add_argument("--vram-mb", type=int, default=0, help="minimum memory per GPU")
    offers.add_argument("--reliability", default="0")
    offers.add_argument("--disk-gb", default=16, type=int)
    commands.add_parser(
        "instances", help="list account instances and SSH connection coordinates"
    )
    commands.add_parser(
        "leases", help="show local plans, outstanding charges and cleanup warnings"
    )
    usage = commands.add_parser(
        "usage", help="record provider-reported USD for a dedicated rental"
    )
    usage.add_argument("plan_id")
    usage.add_argument("--since", required=True, help="first UTC date, YYYY-MM-DD")
    usage.add_argument(
        "--until", required=True, help="exclusive UTC end date, YYYY-MM-DD"
    )
    plan = commands.add_parser(
        "plan", help="save a dry-run, single-use rental quote with caps"
    )
    for option in ("offer", "disk-gb", "seconds", "max-concurrent"):
        plan.add_argument("--" + option, required=True, type=int)
    for option in (
        "image",
        "max-hourly-usd",
        "max-total-usd",
        "download-gb",
        "upload-gb",
    ):
        plan.add_argument("--" + option, required=True)
    plan.add_argument(
        "--reserve-usd",
        default="0",
        help="allowance for other fees or post-stop storage",
    )
    buy = commands.add_parser(
        "provision", help="review plan or explicitly accept its financial terms"
    )
    buy.add_argument("plan_id")
    buy.add_argument("--authorize-charge", metavar="PLAN_ID")
    buy.add_argument("--authorize-deadline-stop", action="store_true")
    reconcile = commands.add_parser(
        "reconcile", help="reconcile an existing plan with provider inventory"
    )
    reconcile.add_argument("plan_id")
    reconcile.add_argument(
        "--adopt-verified-contract",
        type=int,
        help="confirm ownership after an ambiguous create",
    )
    reconcile.add_argument(
        "--enforce-deadline",
        action="store_true",
        help="perform a previously authorized stop if due",
    )
    watch = commands.add_parser(
        "watch", help="resume best-effort deadline enforcement on this machine"
    )
    watch.add_argument("plan_id")
    for verb in ("stop", "destroy"):
        change = commands.add_parser(
            verb, help=f"review or explicitly {verb} an owned dedicated contract"
        )
        change.add_argument("plan_id")
        change.add_argument("--confirm-instance", type=int)
        change.add_argument(
            "--retry-unconfirmed",
            action="store_true",
            help="repeat only after a fresh positive ownership observation",
        )
        if verb == "destroy":
            change.add_argument(
                "--verified-all-outputs",
                action="store_true",
                help="attest that out-of-band data is also safely backed up",
            )


def start_watcher(project, plan_id):
    # The watcher must survive the terminal and cannot inherit an open stdout pipe.
    # An absolute PYTHONPATH supports developer source checkouts after cwd changes.
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join(str(Path(p or ".").resolve()) for p in sys.path)
    subprocess.Popen(
        [sys.executable, "-m", "labkit.vast_cli", str(project), plan_id],
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        close_fds=True,
        start_new_session=True,
    )


def watch(project, plan_id, api):
    while True:
        row = vast.reconcile(project, api, plan_id, enforce_deadline=True)
        if row["state"] in {"PLANNED", "STOPPED", "DESTROYED"}:
            return row
        remaining = row["deadline"] - time.time() if row["deadline"] else 30
        time.sleep(min(30, remaining) if remaining > 0 else 15)


def dispatch(project, args):
    verb = args.vast_action
    # Inert previews read only the local ledger, even without an API credential.
    if verb == "leases":
        result = vast.lease_records(project)
    elif (verb == "provision" and args.authorize_charge is None) or (
        verb in {"stop", "destroy"} and args.confirm_instance is None
    ):
        result = next(
            (r for r in vast.lease_records(project) if r["id"] == args.plan_id), None
        )
        if result is None:
            raise ValueError("unknown Vast plan")
        result = {"dry_run": True, "action": verb, "lease": result}
    else:
        api = vast.VastAPI()
        if verb == "offers":
            result = api.offers(
                disk_gb=args.disk_gb,
                gpu=args.gpu,
                count=args.count,
                vram_mb=args.vram_mb,
                reliability=args.reliability,
            )
        elif verb == "instances":
            result = vast.inventory(project, api)
        elif verb == "usage":
            result = vast.reported_usage(
                project, api, args.plan_id, args.since, args.until
            )
        elif verb == "plan":
            result = vast.plan(
                project,
                api,
                offer_id=args.offer,
                image=args.image,
                disk_gb=args.disk_gb,
                seconds=args.seconds,
                max_hourly_usd=args.max_hourly_usd,
                max_total_usd=args.max_total_usd,
                max_concurrent=args.max_concurrent,
                download_gb=args.download_gb,
                upload_gb=args.upload_gb,
                reserve_usd=args.reserve_usd,
            )
        elif verb == "provision":
            result = vast.authorize(
                project,
                api,
                args.plan_id,
                authorize_charge=args.authorize_charge,
                authorize_deadline_stop=args.authorize_deadline_stop,
                start_watcher=start_watcher,
            )
        elif verb == "reconcile":
            result = vast.reconcile(
                project,
                api,
                args.plan_id,
                adopt=args.adopt_verified_contract,
                enforce_deadline=args.enforce_deadline,
            )
        elif verb == "watch":
            result = watch(project, args.plan_id, api)
        else:
            result = vast.cleanup(
                project,
                api,
                args.plan_id,
                verb,
                confirm_instance=args.confirm_instance,
                retry_unconfirmed=args.retry_unconfirmed,
                outputs_reviewed=getattr(args, "verified_all_outputs", False),
            )
    print(json.dumps(result, indent=2, allow_nan=False))
    if isinstance(result, dict) and (
        result.get("observed") == "unknown"
        or result.get("state")
        in {"SUBMITTING", "UNKNOWN_CREATE", "STOPPING", "DESTROYING"}
    ):
        return 2
    return 0


if __name__ == "__main__":
    watch(Path(sys.argv[1]), sys.argv[2], vast.VastAPI())
