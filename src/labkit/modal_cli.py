"""Experimental, explicitly authorized Modal batch operations."""

import json


def add_parser(providers):
    parser = providers.add_parser(
        "modal", help="authorize and reconcile a pre-existing Modal Sandbox environment"
    )
    actions = parser.add_subparsers(dest="modal_action", required=True)
    actions.add_parser("leases", help="inspect the local cost ledger")
    usage = actions.add_parser("usage", help="read tag-attributed compute charges for a UTC hour interval")
    usage.add_argument("batch")
    usage.add_argument("--since",required=True)
    usage.add_argument("--until",required=True)
    auth = actions.add_parser(
        "authorize", help="review a prepared batch or authorize its one paid submission"
    )
    auth.add_argument("batch")
    auth.add_argument("--authorize-charge", metavar="BATCH")
    auth.add_argument("--authorize-retained-storage", action="store_true")
    status = actions.add_parser("reconcile")
    status.add_argument("batch")
    status.add_argument(
        "--provider-id",
        help="reconcile an uncertain create against this observed Sandbox ID",
    )
    cancel = actions.add_parser(
        "cancel", help="terminate every run in the named Sandbox"
    )
    cancel.add_argument("batch")
    cancel.add_argument("--confirm-batch", required=True)
    cancel.add_argument("--retry-unconfirmed", action="store_true",help="repeat an unconfirmed termination after verifying the same Sandbox remains active")
    close = actions.add_parser(
        "release", help="close the verified batch and accept ongoing Volume charges"
    )
    close.add_argument("batch")
    close.add_argument("--retain-storage", required=True, metavar="BATCH")
    close.add_argument(
        "--accept-incomplete",
        metavar="BATCH",
        help="release confirmed terminal compute while retaining incomplete scientific evidence and storage charges",
    )


def dispatch(project, args):
    from . import modal_control as c

    action = args.modal_action
    if action == "leases":
        result = c.lease_records(project)
    elif action == "usage":
        from .paid_usage import modal_usage
        result=modal_usage(project,args.batch,args.since,args.until)
    elif action == "authorize":
        result = c.authorize(
            project,
            args.batch,
            confirm=args.authorize_charge,
            retain=args.authorize_retained_storage,
        )
    elif action == "reconcile":
        result = c.reconcile(project, args.batch, provider_id=args.provider_id)
    elif action == "release":
        result = c.release(
            project,
            args.batch,
            args.retain_storage,
            accept_incomplete=args.accept_incomplete,
        )
    else:
        result = c.cancel(project,args.batch,args.confirm_batch,retry_unconfirmed=args.retry_unconfirmed)
    print(json.dumps(result, indent=2, allow_nan=False))
    return 0
