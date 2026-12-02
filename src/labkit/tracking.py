"""Portable attempt files, output verification, and local provenance."""

from __future__ import annotations

import hashlib
import importlib.metadata
import json
import math
import os
import platform
import re
import stat
import subprocess
import sys
import tempfile
from collections import Counter
from collections.abc import Iterator
from pathlib import Path
from typing import Any, BinaryIO

MIB = 1024 * 1024
OUTPUT_KINDS = {"artifact": "artifacts", "checkpoint": "checkpoints"}


def _unique_pairs(pairs: list[tuple[str, Any]]) -> dict:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON key {key!r}")
        result[key] = value
    return result


def _invalid_constant(value: str) -> None:
    raise ValueError(f"invalid JSON number {value}")


def _json(data: bytes | str) -> Any:
    return json.loads(
        data, object_pairs_hook=_unique_pairs, parse_constant=_invalid_constant
    )


def _plain_reader(path: Path) -> BinaryIO:
    """Open ordinary files only. A damaged registry must never send a reader to a FIFO."""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        os.close(fd)
        raise ValueError(f"expected a regular file: {path}")
    return os.fdopen(fd, "rb")


def _read_json(path: Path, default: Any = None) -> Any:
    try:
        with _plain_reader(path) as src:
            return _json(src.read())
    except FileNotFoundError:
        return default


def _fsync_dir(directory: Path) -> None:
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def write_json(path: Path, value: Any) -> None:
    with tempfile.NamedTemporaryFile(
        dir=path.parent, delete=False, prefix=".labkit-tmp-"
    ) as tmp:
        temp = Path(tmp.name)
        try:
            tmp.write(
                json.dumps(value, allow_nan=False, sort_keys=True, indent=2).encode()
                + b"\n"
            )
            tmp.flush()
            os.fsync(tmp.fileno())
            os.replace(temp, path)
            _fsync_dir(path.parent)
        finally:
            temp.unlink(missing_ok=True)


def safe_name(name: str) -> str:
    """Output names use unambiguous relative POSIX paths."""
    if not isinstance(name, str) or not name or "\\" in name:
        raise ValueError(f"invalid output name {name!r}")
    if (
        any(not part or part.startswith(".") for part in name.split("/"))
        or not name.isprintable()
    ):
        raise ValueError(f"unsafe output name {name!r}")
    return name


def owned_path(base: Path, name: str) -> Path:
    if base.is_symlink():
        raise ValueError(f"symlinked output root: {base}")
    path = base
    for part in safe_name(name).split("/"):
        path = path / part
        if path.is_symlink():
            raise ValueError(f"symlinked output path: {path}")
    return path


class UnboundEvidence(ValueError):
    """Legacy checksums establish file integrity but cannot establish attempt ownership."""


def _attempt_owner(attempt: Path) -> dict | None:
    # Resolve relative to the run tree so a complete quiescent backup can move.
    # Standalone SDK files outside the managed queue have no run assignment.
    if attempt.parent.name != "attempts":
        return None
    run = attempt.parent.parent
    if run.parent.name != "runs" or run.parent.parent.name != ".labkit":
        return None
    from .execution import attempt_binding

    with _plain_reader(run / "config.json") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    binding = attempt_binding(run.parent.parent.parent, run.name, int(attempt.name))
    return {
        "run_id": run.name,
        "attempt": attempt.name,
        "config_sha256": digest,
        "admission": binding,
    }


def write_inventory(attempt: Path, records: list[dict]) -> None:
    write_json(
        attempt / "outputs.json",
        {
            "version": 2,
            "owner": _attempt_owner(attempt),
            "outputs": records,
        },
    )


def inventory(
    attempt: Path, *, verified: bool = False, require_owner: bool = False
) -> list[dict]:
    """Read the registered manifest; existence and byte integrity are checked by verify_outputs."""
    manifest = _read_json(attempt / "outputs.json", {"version": 1, "outputs": []})
    if (
        not isinstance(manifest, dict)
        or type(manifest.get("version")) is not int
        or manifest["version"] not in (1, 2)
    ):
        raise ValueError("invalid outputs.json schema version")
    records = manifest.get("outputs")
    if not isinstance(records, list):
        raise ValueError("invalid outputs.json records")
    if manifest["version"] == 2:
        if "owner" not in manifest or manifest["owner"] != _attempt_owner(attempt):
            raise ValueError(f"output inventory owner mismatch at {attempt}")
    elif require_owner and records:
        raise UnboundEvidence(
            "legacy output inventory has no verifiable checkpoint owner"
        )
    seen = set()
    for record in records:
        if not isinstance(record, dict) or set(record) != {
            "kind",
            "name",
            "path",
            "size",
            "sha256",
        }:
            raise ValueError("invalid output record")
        kind = record["kind"]
        name = safe_name(record["name"])
        if (
            not isinstance(kind, str)
            or kind not in OUTPUT_KINDS
            or (kind, name) in seen
        ):
            raise ValueError(f"invalid or duplicate output: {name}")
        seen.add((kind, name))
        if record["path"] != f"{OUTPUT_KINDS[kind]}/{name}":
            raise ValueError(f"invalid manifest path for {name}")
        if type(record["size"]) is not int or record["size"] < 0:
            raise ValueError(f"invalid output size for {name}")
        if not isinstance(record["sha256"], str) or not re.fullmatch(
            r"[a-f0-9]{64}", record["sha256"]
        ):
            raise ValueError(f"invalid output digest for {name}")
    if verified:
        seal = _receipt(attempt, required=True)
        if (
            hashlib.sha256(json.dumps(records, sort_keys=True).encode()).hexdigest()
            != seal["outputs_sha256"]
        ):
            raise ValueError("outputs.json checksum mismatch")
    return records


def _verify_record(attempt: Path, record: dict) -> Path:
    path = owned_path(attempt, record["path"])
    try:
        with _plain_reader(path) as stream:
            if os.fstat(stream.fileno()).st_size != record["size"]:
                raise ValueError(f"output size changed: {record['path']}")
            if hashlib.file_digest(stream, "sha256").hexdigest() != record["sha256"]:
                raise ValueError(f"output checksum mismatch: {record['path']}")
    except FileNotFoundError as exc:
        raise ValueError(f"registered output is missing: {record['path']}") from exc
    return path


def checkpoint_path(attempt: Path, name: str) -> Path:
    safe_name(name)
    for record in inventory(attempt, require_owner=True):
        if record["kind"] == "checkpoint" and record["name"] == name:
            return _verify_record(attempt, record)
    raise FileNotFoundError(f"checkpoint {name!r} is not registered in {attempt}")


def validate_event(event: Any) -> None:
    if not isinstance(event, dict) or set(event) != {"step", "metrics"}:
        raise ValueError("metric row requires step and metrics")
    if type(event["step"]) is not int or event["step"] < 0:
        raise ValueError("step must be a nonnegative integer")
    metrics = event["metrics"]
    if not isinstance(metrics, dict) or not metrics:
        raise ValueError("metrics must be a nonempty mapping")
    for name, value in metrics.items():
        if not isinstance(name, str) or not name.strip() or not name.isprintable():
            raise ValueError(f"invalid metric name {name!r}")
        if type(value) not in (int, float) or (
            type(value) is float and not math.isfinite(value)
        ):
            raise ValueError(f"metric {name!r} requires a finite real number")


def _receipt(attempt: Path, *, required: bool = False) -> dict | None:
    try:
        with _plain_reader(attempt / "verified.json") as stream:
            seal = _json(stream.read())
    except FileNotFoundError:
        if required:
            raise ValueError(f"missing integrity receipt for {attempt}")
        return None
    if not isinstance(seal, dict) or type(seal.get("version")) is not int:
        raise ValueError("malformed integrity receipt")
    version = seal["version"]
    fields = {"version", "metrics_sha256", "outputs_sha256", "sidecars"}
    if version == 2:
        fields.update(("owner", "logs"))
    if (
        version not in (1, 2)
        or set(seal) != fields
        or not isinstance(seal["sidecars"], dict)
    ):
        raise ValueError("malformed integrity receipt")
    if version == 1 and required:
        raise UnboundEvidence(
            "legacy receipt lacks run/attempt ownership and log hashes; preserve the original and replay the frozen configuration"
        )
    if version == 2:
        if seal["owner"] != _attempt_owner(attempt):
            raise ValueError(f"completion receipt owner mismatch at {attempt}")
        logs = seal["logs"]
        if not isinstance(logs, dict) or set(logs) - {"stdout.log", "stderr.log"}:
            raise ValueError("malformed log registry")
        for value in logs.values():
            if not isinstance(value, str) or not re.fullmatch(r"[a-f0-9]{64}", value):
                raise ValueError("invalid log digest")
    if set(seal["sidecars"]) - {"environment.json", "progress.json", "metadata.json"}:
        raise ValueError("unexpected file in integrity receipt")
    for value in (
        seal["metrics_sha256"],
        seal["outputs_sha256"],
        *seal["sidecars"].values(),
    ):
        if not isinstance(value, str) or not re.fullmatch(r"[a-f0-9]{64}", value):
            raise ValueError("invalid digest in integrity receipt")
    return seal


def _sidecar(attempt: Path, filename: str) -> tuple[dict | None, str | None]:
    try:
        with _plain_reader(attempt / filename) as stream:
            raw = stream.read()
    except FileNotFoundError:
        return None, None
    value = _json(raw)
    if not isinstance(value, dict):
        raise ValueError(f"expected a JSON object in {filename}")
    return value, hashlib.sha256(raw).hexdigest()


def read_sidecar(
    attempt: Path, filename: str, *, verified: bool = False
) -> dict | None:
    """Read an owned JSON sidecar and check any available completion receipt."""
    if filename not in {"environment.json", "metadata.json", "progress.json"}:
        raise ValueError("unknown attempt sidecar")
    seal = _receipt(attempt, required=verified)
    value, digest = _sidecar(attempt, filename)
    if seal is not None and digest != seal["sidecars"].get(filename):
        raise ValueError(f"{filename} checksum mismatch")
    return value


def read_environment(attempt: Path, *, verified: bool = False) -> dict | None:
    value = read_sidecar(attempt, "environment.json", verified=verified)
    if verified and value is None:
        raise ValueError("missing environment.json on successful attempt")
    return value


def open_log(attempt: Path, filename: str, *, verified: bool = False) -> BinaryIO:
    """Open captured console output; check complete bytes before serving a sealed log."""
    if filename not in ("stdout.log", "stderr.log"):
        raise ValueError("unknown attempt log")
    seal = _receipt(attempt, required=True) if verified else None
    try:
        stream = _plain_reader(attempt / filename)
    except FileNotFoundError:
        if verified:
            raise ValueError(f"missing recorded log: {filename}") from None
        raise
    if seal is not None:
        try:
            if hashlib.file_digest(stream, "sha256").hexdigest() != seal["logs"].get(
                filename
            ):
                raise ValueError(f"captured log checksum mismatch: {filename}")
            stream.seek(0)
        except BaseException:
            stream.close()
            raise
    return stream


def read_metrics(
    attempt: Path, *, live: bool = False, verified: bool = False
) -> Iterator[dict]:
    """Stream metric records in write order. Live readers may omit an incomplete trailing record."""
    previous: dict[str, int] = {}
    sha = hashlib.sha256()
    seal = _receipt(attempt, required=verified)
    try:
        stream = _plain_reader(attempt / "metrics.jsonl")
    except FileNotFoundError:
        stream = None
    if stream is not None:
        with stream:
            if verified:
                if (
                    hashlib.file_digest(stream, "sha256").hexdigest()
                    != seal["metrics_sha256"]
                ):
                    raise ValueError("metrics.jsonl checksum mismatch")
                stream.seek(0)
            number = 0
            while line := stream.readline(MIB + 1):
                number += 1
                try:
                    if len(line) > MIB:
                        raise ValueError("metric row exceeds 1 MiB")
                    if not line.endswith(b"\n"):
                        if live and seal is None:
                            break
                        raise ValueError("incomplete metric row")
                    sha.update(line)
                    event = _json(line)
                    validate_event(event)
                    for key in event["metrics"]:
                        if event["step"] <= previous.get(key, -1):
                            raise ValueError(f"non-increasing step for metric {key!r}")
                        previous[key] = event["step"]
                except (ValueError, RecursionError) as exc:
                    raise ValueError(f"metrics.jsonl line {number}: {exc}") from exc
                yield event
    if seal is not None and (
        not isinstance(seal, dict) or seal.get("metrics_sha256") != sha.hexdigest()
    ):
        raise ValueError("metrics.jsonl checksum mismatch")


def _check_outputs(attempt: Path, config: dict, *, finalize: bool) -> None:
    existing = _receipt(attempt, required=not finalize)
    if finalize and existing is not None:
        raise ValueError("attempt already has a verification receipt")
    if not attempt.is_dir() or attempt.is_symlink():
        raise ValueError(f"invalid attempt directory {attempt}")
    records = inventory(attempt, require_owner=True)
    registered = {record["path"] for record in records}
    for record in records:
        _verify_record(attempt, record)
    for directory in OUTPUT_KINDS.values():
        root = owned_path(attempt, directory)
        if root.exists() and not root.is_dir():
            raise ValueError(f"expected an output directory: {root}")
        for path in root.rglob("*"):
            if path.is_symlink() or (
                not path.is_dir() and str(path.relative_to(attempt)) not in registered
            ):
                raise ValueError(f"unregistered or unsafe output: {path}")
    missing = {f"artifacts/{name}" for name in config.get("artifacts", [])} - registered
    if missing:
        raise ValueError(f"missing declared artifacts: {sorted(missing)}")
    observed = set()
    for event in read_metrics(attempt):
        observed.update(event["metrics"])
    if required := set(config.get("metrics", [])) - observed:
        raise ValueError(f"missing declared metrics: {sorted(required)}")
    if config.get("metrics") and (extra := observed - set(config["metrics"])):
        raise ValueError(f"undeclared metrics: {sorted(extra)}")
    # Bind the raw stream and inventory to this finished attempt. This also covers
    # manifest truncation/deletion when every lost output was optional.
    try:
        with _plain_reader(attempt / "metrics.jsonl") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
    except FileNotFoundError:
        digest = hashlib.sha256(b"").hexdigest()
    sidecars = {}
    for name in ("environment.json", "progress.json", "metadata.json"):
        _, checksum = _sidecar(attempt, name)
        if checksum is not None:
            sidecars[name] = checksum
    owner = _attempt_owner(attempt)
    logs = {}
    for filename in ("stdout.log", "stderr.log"):
        try:
            with _plain_reader(attempt / filename) as stream:
                logs[filename] = hashlib.file_digest(stream, "sha256").hexdigest()
        except FileNotFoundError:
            if owner is not None:
                raise ValueError(f"missing recorded log: {filename}") from None
    if existing is not None and logs != existing["logs"]:
        raise ValueError("captured log checksum mismatch")
    receipt = {
        "version": 2,
        "owner": owner,
        "logs": logs,
        "metrics_sha256": digest,
        "sidecars": sidecars,
        "outputs_sha256": hashlib.sha256(
            json.dumps(records, sort_keys=True).encode()
        ).hexdigest(),
    }
    path = attempt / "verified.json"
    if not finalize:
        if existing != receipt:
            raise ValueError("attempt verification receipt differs from outputs")
    else:
        write_json(path, receipt)


def finalize_outputs(attempt: Path, config: dict) -> None:
    """Supervisor-only publication after successful process exit."""
    _check_outputs(attempt, config, finalize=True)


def verify_outputs(attempt: Path, config: dict) -> None:
    """Verify completed evidence against its existing receipt without changing any files."""
    _check_outputs(attempt, config, finalize=False)


def _git(project: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [
            "git",
            "-c",
            "core.fsmonitor=false",
            "-c",
            "core.hooksPath=/dev/null",
            "--literal-pathspecs",
            *args,
        ],
        cwd=project,
        capture_output=True,
        timeout=10,
        env={
            "PATH": os.defpath,
            "LC_ALL": "C",
            "GIT_OPTIONAL_LOCKS": "0",
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CEILING_DIRECTORIES": str(project.parent),
            "GIT_TERMINAL_PROMPT": "0",
        },
    )


def _git_state(project: Path) -> dict:
    if not (project / ".git").exists():
        return {"available": False, "reason": "no project-local .git"}
    try:
        top = _git(project, "rev-parse", "--show-toplevel")
        if (
            top.returncode
            or Path(os.fsdecode(top.stdout.rstrip(b"\n"))).resolve() != project
        ):
            return {"available": False, "reason": "project is not a Git worktree root"}
        rev = _git(project, "rev-parse", "--verify", "HEAD")
        # Strip names immediately. Report only scoped status counts, never diffs, remotes or URLs.
        # --no-renames gives each NUL-terminated record exactly one project-relative path.
        changes = _git(
            project,
            "status",
            "--porcelain=v1",
            "-z",
            "--no-renames",
            "--untracked-files=normal",
            "--ignore-submodules=all",
            "--",
            ".",
        )
        if changes.returncode:
            return {"available": False, "reason": "git status failed"}
        counts = Counter(
            os.fsdecode(line[:2])
            for line in changes.stdout.split(b"\0")
            if line
            and line[3:].split(b"/", 1)[0]
            not in {b".labkit", b".venv", b".pytest_cache", b"__pycache__"}
        )
        return {
            "available": True,
            "commit": rev.stdout.decode().strip() if rev.returncode == 0 else None,
            "dirty": bool(counts),
            "status_counts": dict(sorted(counts.items())),
        }
    except (OSError, subprocess.SubprocessError) as exc:
        return {"available": False, "reason": type(exc).__name__}


def _entrypoint(project: Path, config: dict) -> Path:
    relative = Path(config.get("working_dir", ".")) / config["entrypoint"]
    if relative.is_absolute() or ".." in relative.parts:
        raise ValueError("entrypoint must be inside the project")
    return owned_path(project, relative.as_posix())


def _source(project: Path, config: dict) -> dict:
    entrypoint = _entrypoint(project, config)
    with _plain_reader(entrypoint) as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    source = {
        "entrypoint": str(entrypoint.relative_to(project)),
        "sha256": digest,
        "files": {},
    }
    files = config.get("source_files", [])
    if len(files) > 64:
        raise ValueError("source_files accepts up to 64 explicitly named Python files")
    for name in files:
        path = owned_path(project, name)
        if path.suffix != ".py" or re.search(
            r"credential|secret|token|password", name, re.IGNORECASE
        ):
            raise ValueError(f"excluded source snapshot path: {name}")
        with _plain_reader(path) as stream:
            data = stream.read(MIB + 1)
        if len(data) > MIB:
            raise ValueError(f"source snapshot exceeds 1 MiB: {name}")
        source["files"][name] = {
            "sha256": hashlib.sha256(data).hexdigest(),
            "utf8": data.decode("utf-8"),
        }
    return source


def _dependencies() -> dict[str, list[str]]:
    versions: dict[str, set[str]] = {}
    for dist in importlib.metadata.distributions():
        name = dist.metadata.get("Name")
        if name:
            normalized = re.sub(r"[-_.]+", "-", name).lower()
            versions.setdefault(normalized, set()).add(dist.version)
    return {key: sorted(values) for key, values in sorted(versions.items())}


def _proc_value(path: str, key: str) -> str | None:
    try:
        with open(path) as stream:
            for line in stream:
                name, sep, value = line.partition(":")
                if sep and name.strip() == key:
                    return value.strip()
    except OSError:
        pass
    return None


def capture_environment(project: Path, config: dict, resources: dict) -> dict:
    """Evidence from the launching interpreter and local project, prior to experiment execution."""
    project = project.resolve(strict=True)
    env = {**os.environ, **config.get("env", {}), **resources.get("environment", {})}
    permitted = (
        "CUDA_VISIBLE_DEVICES",
        "XLA_PYTHON_CLIENT_PREALLOCATE",
        "XLA_PYTHON_CLIENT_MEM_FRACTION",
        "XLA_PYTHON_CLIENT_ALLOCATOR",
        "JAX_PLATFORMS",
        "OMP_NUM_THREADS",
        "OPENBLAS_NUM_THREADS",
        "MKL_NUM_THREADS",
    )
    return {
        "schema_version": 1,
        "source": _source(project, config),
        "git": _git_state(project),
        "python": {
            "implementation": platform.python_implementation(),
            "version": sys.version,
            "executable": sys.executable,
        },
        "dependencies": _dependencies(),
        "os": {
            "system": platform.system(),
            "release": platform.release(),
            "distribution": platform.freedesktop_os_release().get("PRETTY_NAME")
            if Path("/etc/os-release").exists()
            else None,
        },
        "hardware": {
            "machine": platform.machine(),
            "logical_cpus": os.cpu_count(),
            "affinity_cpus": len(os.sched_getaffinity(0)),
            "cpu_model": _proc_value("/proc/cpuinfo", "model name"),
            "memory": _proc_value("/proc/meminfo", "MemTotal"),
        },
        "resources": resources,
        "execution_variables": {
            **{key: env[key] for key in permitted if key in env},
            # Null means the launcher saw no override. Older receipts did not
            # capture this setting, so comparisons must distinguish a missing key.
            "JAX_ENABLE_X64": env.get("JAX_ENABLE_X64"),
            "PYTHONHASHSEED": env.get("PYTHONHASHSEED"),
        },
    }


def environment_diff(left: dict, right: dict) -> dict:
    """Return differing leaf values keyed by JSON Pointer. Absent keys remain distinct from null."""
    changes = {}

    def visit(a: dict, b: dict, prefix: str) -> None:
        for key in sorted(a.keys() | b.keys()):
            pointer = prefix + "/" + key.replace("~", "~0").replace("/", "~1")
            if (
                key in a
                and key in b
                and isinstance(a[key], dict)
                and isinstance(b[key], dict)
            ):
                visit(a[key], b[key], pointer)
            elif (
                key not in a
                or key not in b
                or json.dumps(a[key], sort_keys=True)
                != json.dumps(b[key], sort_keys=True)
            ):
                changes[pointer] = {
                    label: item[key]
                    for label, item in (("left", a), ("right", b))
                    if key in item
                }

    visit(left, right, "")
    return changes
