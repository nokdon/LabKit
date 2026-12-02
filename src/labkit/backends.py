"""Researcher-facing backend operations. Infrastructure leases have a separate lifecycle."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import json
import platform
import sys

from . import config, execution, remote, resources, results, tracking


@dataclass
class LocalExecutor:
    project: Path
    name = "local"
    infrastructure_cleanup = "external to the local executor"
    capabilities = (
        "inspect",
        "validate_resources",
        "submit",
        "status",
        "logs",
        "retrieve",
        "cancel",
        "recover",
        "checkpoint_resume",
        "manual_retention",
    )

    def inspect(self):
        try:
            devices, issue = resources.discover(), None
        except resources.ResourceUnavailable as exc:
            devices, issue = [], str(exc)
        return {
            "backend": self.name,
            "devices": devices,
            "gpu_error": issue,
            "python": sys.executable,
            "platform": platform.platform(),
        }

    def validate_resources(self, request):
        active = []
        if execution._database(self.project).exists():
            with execution._connection(self.project) as db:
                active = [
                    json.loads(row[0])
                    for row in db.execute(
                        "SELECT resources FROM attempts WHERE state='RUNNING'"
                    )
                ]
        info = self.inspect()
        return {
            "preview": resources.allocation(
                config.resource_request(request),
                info["devices"],
                active,
                info["gpu_error"],
            ),
            "reservation": False,
        }

    def submit(self, configs, *, jobs=1, enqueue=False, submission_id=None):
        if submission_id is not None:
            raise ValueError("submission IDs apply to remote backends")
        batch = execution.submit(self.project, configs)
        if enqueue:
            return {"batch_id": batch}
        execution.drain(self.project, batch_id=batch, jobs=jobs)
        return {"batch_id": batch, "runs": execution.list_runs(self.project, batch)}

    def status(self, run_id):
        return execution.inspect_run(self.project, run_id)

    def logs(self, run_id, *, stream="stdout", attempt=None, offset=0):
        record = self.status(run_id)
        if not record["attempts"]:
            return {"text": "", "next_offset": 0}
        folder = results.attempt_path(self.project, record, attempt)
        state = record["attempts"][int(folder.name) - 1]["state"]
        with tracking.open_log(
            folder, stream + ".log", verified=state == "SUCCEEDED"
        ) as output:
            output.seek(offset)
            data = output.read(65536)
            return {
                "text": data.decode(errors="replace"),
                "next_offset": output.tell(),
                "finished": state in remote.TERMINAL,
            }

    def retrieve(self, run_id):
        run = self.status(run_id)
        if run["state"] != "SUCCEEDED":
            raise ValueError("complete successful evidence required")
        folder = results.attempt_path(self.project, run)
        tracking.verify_outputs(folder, run["config"])
        return {
            "directory": str(folder),
            "outputs": tracking.inventory(folder, verified=True),
        }

    def cancel(self, run_id):
        execution.cancel(self.project, run_id)
        return self.status(run_id)

    def recover(self):
        return execution.recover(self.project)


@dataclass
class RemoteExecutor:
    project: Path
    profile: str
    name = ""

    def _check_batch(self, batch):
        record = remote._batch(self.project, batch)
        if (record["backend"], record["profile"]) != (self.name, self.profile):
            raise ValueError("remote job belongs to a different backend or profile")

    def _check_run(self, run_id):
        batch, _ = remote._expected(self.project, run_id)
        self._check_batch(batch)

    def status(self, run_id):
        self._check_run(run_id)
        return remote.status(self.project, run_id)

    def logs(self, run_id, **options):
        self._check_run(run_id)
        return remote.logs(self.project, run_id, **options)

    def retrieve(self, run_id, **options):
        self._check_run(run_id)
        return remote.sync(self.project, run_id, **options)

    def cancel(self, run_id):
        self._check_run(run_id)
        return remote.cancel(self.project, run_id)

    def recover(self, batch):
        self._check_batch(batch)
        return remote.recover(self.project, batch)


class SSHExecutor(RemoteExecutor):
    name = "ssh"
    infrastructure_cleanup = "researcher-owned host, manual"
    capabilities = (
        "inspect",
        "validate_resources",
        "submit",
        "status",
        "logs",
        "retrieve",
        "cancel",
        "recover",
        "selective_checkpoint_retrieval",
        "manual_retention",
    )

    def inspect(self):
        return remote.doctor(self.project, self.profile)

    def validate_resources(self, request):
        kind, locator, item = remote.profile(self.project, self.profile, self.name)
        transport = remote._connection(
            {
                "backend": kind,
                "locator": remote._dump(locator),
                "instance_id": item.get("instance_id"),
            },
            require_active=True,
        )
        info = transport.call("doctor", {})
        return transport.call(
            "validate_resources",
            {"queue_id": info["queue_id"], "request": config.resource_request(request)},
        )

    def submit(self, configs, *, jobs=1, enqueue=False, submission_id=None):
        data = remote.prepare(
            self.project,
            configs,
            backend=self.name,
            name=self.profile,
            jobs=jobs,
            submission_id=submission_id,
        )
        if not enqueue:
            try:
                reply = remote.send(self.project, data["batch_id"])
            except (OSError, ValueError) as exc:
                raise ValueError(
                    f"batch {data['batch_id']} is recorded locally: {exc}; inspect remote status before retry"
                ) from exc
            data.update(reply)
        return data


class VastExecutor(SSHExecutor):
    name = "vast"
    infrastructure_cleanup = "cloud vast stop or destroy, separately authorized"


class ModalExecutor(RemoteExecutor):
    name = "modal"
    infrastructure_cleanup = "cloud modal cancel or release, separately authorized"
    capabilities = (
        "inspect_profile",
        "validate_resources",
        "stage",
        "authorized_batch_submission",
        "status",
        "retrieve",
        "published_logs",
        "batch_cancel",
        "reconcile",
        "manual_retention",
    )

    def inspect(self):
        return remote.doctor(self.project, self.profile)

    def validate_resources(self, request):
        from . import modal_backend

        return modal_backend.validate_resources(self.project, self.profile, request)

    def submit(self, configs, *, jobs=1, enqueue=False, submission_id=None):
        # Spending is a separate, plan-specific CLI/API operation.
        return remote.prepare(
            self.project,
            configs,
            backend=self.name,
            name=self.profile,
            jobs=jobs,
            submission_id=submission_id,
        )


SUPPORTED = {
    "local": LocalExecutor,
    "ssh": SSHExecutor,
    "vast": VastExecutor,
    "modal": ModalExecutor,
}


def executor(project, name, profile=None):
    if name not in SUPPORTED:
        raise ValueError(f"unsupported execution backend: {name}")
    if name == "local":
        if profile:
            raise ValueError("local execution takes no remote profile")
        return LocalExecutor(project)
    if not profile:
        raise ValueError("a named remote profile is required")
    return SUPPORTED[name](project, profile)
