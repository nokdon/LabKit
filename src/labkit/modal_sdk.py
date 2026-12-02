"""The only module that imports Modal; existing objects only, with one explicit create."""

import io
from importlib.metadata import version

from . import snapshots


def _sdk():
    try:
        import modal
    except ImportError:
        raise ValueError(
            "install the labkit-workbench[modal] extra for provider access"
        ) from None
    if version("modal") != "1.7.0":
        raise ValueError("this experimental adapter requires modal==1.7.0")
    return modal


def existing_app(profile):
    modal = _sdk()
    app = modal.App.lookup(
        profile["app_name"],
        environment_name=profile["environment"],
        create_if_missing=False,
    )
    if app.app_id != profile["app_id"]:
        raise ValueError("Modal App identity mismatch")
    return modal, app


class Provider:
    def __init__(self, p, *, purpose="compute"):
        self.modal = _sdk()
        self.p = p
        if purpose not in {"compute", "archive", "lifecycle"}:
            raise ValueError("unknown Modal provider view")
        if purpose == "lifecycle":
            return
        if purpose == "compute":
            _, self.app = existing_app(p)
        self.volume = self.modal.Volume.from_name(
            p["volume_name"],
            environment_name=p["environment"],
            version=2,
            create_if_missing=False,
        ).hydrate()
        if self.volume.object_id != p["volume_id"]:
            raise ValueError("Modal Volume identity mismatch")
        if purpose == "archive":
            return
        # The pinned SDK resolves this specific existing-image handle through
        # ImageFromId. It has no build steps. Providing the verified App prevents
        # creation of an ephemeral App.
        self.image = self.modal.Image.from_id(p["image_id"]).build(app=self.app)
        if self.image.object_id != p["image_id"]:
            raise ValueError("Modal image identity mismatch")

    def upload(self, project, plan):
        base = f"labkit/{plan['batch_id']}"
        records = {r["sha256"]: r for r in plan["manifest"]["files"]}
        with self.volume.batch_upload(force=False) as upload:
            for sha, r in records.items():
                source = snapshots.blob_path(project / ".labkit/remote", sha)
                snapshots.check_bytes(source, sha, r["size"])
                upload.put_file(source, f"{base}/inputs/{sha}")
            upload.put_file(io.BytesIO(snapshots.canonical(plan)), f"{base}/plan.json")

    def create(self, plan, seconds, tags):
        sandbox = self.modal.Sandbox.create(
            "python",
            "-I",
            "-m",
            "labkit.modal_runner",
            plan["batch_id"],
            snapshots.digest(plan),
            app=self.app,
            image=self.image,
            name="labkit-" + plan["batch_id"],
            tags=tags,
            volumes={"/labkit-volume": self.volume},
            environment_name=self.p["environment"],
            timeout=seconds,
            cpu=(plan["cpu"], plan["cpu"]),
            memory=(plan["memory_mib"], plan["memory_mib"]),
            gpu=plan["gpu"],
            runtime="gvisor",
            secrets=[],
            include_oidc_identity_token=False,
            block_network=True,
        )
        return sandbox.object_id

    def observe(self, sandbox_id, tags):
        sandbox = self.modal.Sandbox.from_id(sandbox_id)
        if sandbox.object_id != sandbox_id or sandbox.get_tags() != tags:
            raise ValueError("provider Sandbox tags do not match the authorized batch")
        return sandbox.poll()

    def candidates(self, tags):
        _, app = existing_app(self.p)
        return [
            s.object_id for s in self.modal.Sandbox.list(app_id=app.app_id, tags=tags)
        ]

    def terminate(self, sandbox_id):
        self.modal.Sandbox.from_id(sandbox_id).terminate(wait=False)

    def read(self, path):
        try:
            yield from self.volume.read_file(path)
        except FileNotFoundError:
            raise FileNotFoundError("file absent from existing Modal Volume") from None
        except Exception:
            raise ConnectionError(
                "committed Modal result unavailable; inspect Sandbox and persistent Volume"
            ) from None
