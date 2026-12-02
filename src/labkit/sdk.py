"""Small in-process interface for researcher-owned entrypoints."""

from __future__ import annotations

import fcntl
import hashlib
import json
import numbers
import os
import shutil
import stat
import tempfile
import threading
from collections.abc import Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import Any, BinaryIO

from . import tracking


class Experiment:
    """An attempt-local writer. The execution engine owns process lifecycle and final status."""

    def __init__(
        self,
        *,
        config: dict,
        attempt_dir: Path,
        run_id: str,
        resources: dict,
        resume_path: Path | None = None,
    ):
        self.config = config["parameters"]
        self.seed = config["seed"]
        self.resources = resources
        self.run_id = run_id
        self.attempt_dir = attempt_dir
        self.resume_path = resume_path
        self._metric_names = set(config.get("metrics", []))
        self._checkpoint_names = set(config.get("checkpoints", []))
        self._steps: dict[str, int] = {}
        self._owner_pid = os.getpid()
        self._log_lock = threading.Lock()
        self._fd: int | None = None
        self._closed = False

    @classmethod
    def from_environment(cls) -> Experiment:
        keys = (
            "LABKIT_CONFIG",
            "LABKIT_ATTEMPT_DIR",
            "LABKIT_RUN_ID",
            "LABKIT_RESOURCES",
        )
        missing = [key for key in keys if key not in os.environ]
        if missing:
            raise ValueError(f"launch through labkit run; missing {', '.join(missing)}")
        attempt = Path(os.environ["LABKIT_ATTEMPT_DIR"])
        config = Path(os.environ["LABKIT_CONFIG"])
        if (
            not config.is_absolute()
            or not attempt.is_absolute()
            or not attempt.is_dir()
            or attempt.is_symlink()
        ):
            raise ValueError("invalid LabKit attempt or configuration path")
        with tracking._plain_reader(config) as stream:
            resolved = tracking._json(stream.read())
        resume = os.environ.get("LABKIT_RESUME")
        return cls(
            config=resolved,
            attempt_dir=attempt,
            run_id=os.environ["LABKIT_RUN_ID"],
            resources=tracking._json(os.environ["LABKIT_RESOURCES"]),
            resume_path=Path(resume) if resume else None,
        )

    def _ensure_open(self) -> None:
        if self._owner_pid != os.getpid():
            raise ValueError("use the Experiment writer in its creating process")
        if self._closed:
            raise ValueError("Experiment is closed")
        if (self.attempt_dir / "verified.json").exists():
            raise ValueError("attempt has already been verified")

    def __enter__(self) -> Experiment:
        self._ensure_open()
        return self

    def close(self) -> None:
        self._closed = True
        if self._fd is not None:
            fd, self._fd = self._fd, None
            try:
                os.fsync(fd)
            finally:
                os.close(fd)

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    def _metric_writer(self) -> int:
        if self._fd is None:
            path = self.attempt_dir / "metrics.jsonl"
            fd = os.open(
                path,
                os.O_CREAT | os.O_WRONLY | os.O_APPEND | os.O_NOFOLLOW | os.O_NONBLOCK,
                0o600,
            )
            try:
                if not stat.S_ISREG(os.fstat(fd).st_mode):
                    raise ValueError("expected metrics.jsonl to be a regular file")
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                for event in tracking.read_metrics(self.attempt_dir):
                    for key in event["metrics"]:
                        self._steps[key] = event["step"]
            except BaseException:
                os.close(fd)
                raise
            self._fd = fd
        return self._fd

    def log(
        self, *, metrics: Mapping[str, numbers.Real], step: int | None = None
    ) -> None:
        """Append one event. An omitted step advances beyond the largest written step."""
        with self._log_lock:
            self._log_event(metrics, step)

    def _log_event(self, metrics: Mapping[str, numbers.Real], step: int | None) -> None:
        self._ensure_open()
        fd = self._metric_writer()
        values = {}
        for key, value in metrics.items():
            if isinstance(value, bool) or not isinstance(value, numbers.Real):
                raise ValueError(f"metric {key!r} requires a real scalar")
            values[key] = (
                int(value) if isinstance(value, numbers.Integral) else float(value)
            )
        step = max(self._steps.values(), default=-1) + 1 if step is None else step
        event = {"step": step, "metrics": values}
        tracking.validate_event(event)
        if self._metric_names and (unknown := values.keys() - self._metric_names):
            raise ValueError(f"undeclared metrics: {sorted(unknown)}")
        if any(step <= self._steps.get(key, -1) for key in values):
            raise ValueError("step must increase for each metric")
        data = (
            json.dumps(event, allow_nan=False, separators=(",", ":")) + "\n"
        ).encode()
        if len(data) > tracking.MIB:
            raise ValueError("metric row exceeds 1 MiB")
        if os.write(fd, data) != len(data):
            raise OSError("short metric write; attempt output is incomplete")
        self._steps.update(dict.fromkeys(values, step))

    @contextmanager
    def _registry_lock(self):
        fd = os.open(
            self.attempt_dir / ".registry.lock",
            os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK,
            0o600,
        )
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise ValueError("expected a regular registry lock file")
            fcntl.flock(fd, fcntl.LOCK_EX)
            self._ensure_open()
            yield
        finally:
            os.close(fd)

    @contextmanager
    def _stage(self, name: str, kind: str):
        self._ensure_open()
        name = tracking.safe_name(name)
        if (
            kind == "checkpoint"
            and self._checkpoint_names
            and name not in self._checkpoint_names
        ):
            raise ValueError(f"undeclared checkpoint: {name}")
        relative = f"{tracking.OUTPUT_KINDS[kind]}/{name}"
        target = tracking.owned_path(self.attempt_dir, relative)
        with tempfile.NamedTemporaryFile(
            dir=self.attempt_dir, prefix=".output-", delete=False
        ) as tmp:
            stage = Path(tmp.name)
            try:
                yield tmp
                tmp.flush()
                os.fchmod(tmp.fileno(), 0o444)
                os.fsync(tmp.fileno())
                tmp.seek(0)
                record = {
                    "kind": kind,
                    "name": name,
                    "path": relative,
                    "size": os.fstat(tmp.fileno()).st_size,
                    "sha256": hashlib.file_digest(tmp, "sha256").hexdigest(),
                }
                with self._registry_lock():
                    records = tracking.inventory(self.attempt_dir)
                    if any(item["path"] == relative for item in records):
                        raise FileExistsError(f"output already registered: {relative}")
                    target.parent.mkdir(parents=True, exist_ok=True)
                    tracking.owned_path(self.attempt_dir, relative)
                    os.link(stage, target)
                    directory = target.parent
                    while directory != self.attempt_dir:
                        tracking._fsync_dir(directory)
                        directory = directory.parent
                    tracking.write_json(
                        self.attempt_dir / "outputs.json",
                        {"version": 1, "outputs": [*records, record]},
                    )
            finally:
                stage.unlink(missing_ok=True)

    def _register(self, name: str, source: Path | str, kind: str) -> Path:
        with (
            tracking._plain_reader(Path(source)) as src,
            self._stage(name, kind) as dest,
        ):
            shutil.copyfileobj(src, dest, length=tracking.MIB)
        return self.attempt_dir / tracking.OUTPUT_KINDS[kind] / name

    def _save(self, name: str, data: Any, kind: str) -> Path:
        with self._stage(name, kind) as dest:
            self._serialize(dest, name, data)
        return self.attempt_dir / tracking.OUTPUT_KINDS[kind] / name

    @staticmethod
    def _serialize(dest: BinaryIO, name: str, data: Any) -> None:
        if isinstance(data, str):
            dest.write(data.encode("utf-8"))
        elif isinstance(data, (bytes, bytearray, memoryview)):
            dest.write(data)
        elif name.endswith(".npy"):
            import numpy as np

            np.save(dest, data, allow_pickle=False)
        else:
            raise TypeError(
                "use bytes, UTF-8 text, .npy data, or register an existing file"
            )

    def register_artifact(self, name: str, path: Path | str) -> Path:
        return self._register(name, path, "artifact")

    def register_checkpoint(self, name: str, path: Path | str) -> Path:
        return self._register(name, path, "checkpoint")

    def save_artifact(self, name: str, data: Any) -> Path:
        return self._save(name, data, "artifact")

    def save_checkpoint(self, name: str, data: Any) -> Path:
        return self._save(name, data, "checkpoint")

    def set_metadata(self, values: Mapping[str, Any]) -> None:
        """Merge researcher-supplied JSON fields into metadata.json."""
        if not isinstance(values, Mapping) or any(
            not isinstance(key, str) for key in values
        ):
            raise ValueError("metadata requires a mapping with string keys")
        with self._registry_lock():
            target = self.attempt_dir / "metadata.json"
            existing = tracking._read_json(target, {})
            if not isinstance(existing, dict):
                raise ValueError("malformed metadata.json")
            tracking.write_json(target, {**existing, **values})

    def status(self, message: str) -> None:
        """Publish the latest researcher-supplied progress message."""
        if not isinstance(message, str):
            raise ValueError("status message must be a string")
        with self._registry_lock():
            tracking.write_json(
                self.attempt_dir / "progress.json", {"message": message}
            )
