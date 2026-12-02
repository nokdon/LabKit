"""Explicit, content-addressed execution snapshots for trusted research projects."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import stat
import tempfile
from pathlib import Path
from typing import BinaryIO

from . import tracking

PROTOCOL = 1
PACKAGE_VERSION = "0.2.0.dev0"
_BLOCK = 1024 * 1024
_HASH = re.compile(r"[a-f0-9]{64}")
_EXCLUDED_COMPONENTS = {
    "venv",
    "virtualenv",
    "__pycache__",
    "node_modules",
    "site-packages",
    "dist-packages",
    "authorized_keys",
    "known_hosts",
    "ssh_config",
    "pip.conf",
    "pip.ini",
    "pypirc",
    "netrc",
    "pyvenv.cfg",
    "auth.json",
    "kubeconfig",
    "labkit.profiles.json",
    "labkit_remote_profiles.json",
}
_SENSITIVE_NAME = re.compile(
    r"credential|password|passwd|secret|private[-_]?key|api[-_]?key|access[-_]?token|"
    r"(^|[._-])token([._-]|$)|^id_(rsa|dsa|ecdsa|ed25519)|\.(pem|key|p12|pfx|kdbx)$",
    re.I,
)
_PRIVATE_HEADER = re.compile(rb"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----")
_CREDENTIAL_URL = re.compile(rb"(?:https?|ssh)://[^\s/@:]{1,256}:[^\s/@]{1,256}@", re.I)
_SECRET_LITERAL = re.compile(
    rb"""(?ix)(?<![a-z0-9_])(?:[a-z0-9_]*(?:api_key|access_token|secret_key|private_key|password|passwd|passphrase)|credentials?)["']?\s*[:=]\s*["'][^"'\s]"""
)
_CONFIG_SUFFIXES = {
    ".cfg",
    ".conf",
    ".ini",
    ".json",
    ".properties",
    ".toml",
    ".yaml",
    ".yml",
}
_CONFIG_ASSIGNMENT = re.compile(
    rb"""(?im)(?:^|[,{])[ \t]*(?:export[ \t]+)?["']?"""
    rb"""(?:[a-z0-9_.-]*(?:password|passwd|passphrase|api[_-]?key|access[_-]?key|"""
    rb"""secret[_-]?key|private[_-]?key|[_-]token)|token|secret|credentials?)"""
    rb"""["']?[ \t]*[:=][ \t]*([^#;,\r\n]+)"""
)
_VARIABLE_REFERENCE = re.compile(
    rb"\$(?:[a-zA-Z_][a-zA-Z0-9_]*|\{[a-zA-Z_][a-zA-Z0-9_]*\})"
)


def _check_settings(data: bytes) -> None:
    for match in _CONFIG_ASSIGNMENT.finditer(data):
        value = match[1].strip()
        reference = _VARIABLE_REFERENCE.fullmatch(value) or (
            value.endswith(b"}") and _VARIABLE_REFERENCE.fullmatch(value[:-1])
        )
        if value and not reference:
            raise ValueError(
                "selected settings contain a sensitive credential assignment"
            )


def canonical(value: object) -> bytes:
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode()


def digest(manifest: dict) -> str:
    return hashlib.sha256(canonical(manifest)).hexdigest()


def validate_digest(value: str) -> str:
    if type(value) is not str or not _HASH.fullmatch(value):
        raise ValueError("invalid SHA-256 digest")
    return value


def safe_root(path: Path) -> Path:
    raw = Path(path).absolute()
    if raw != raw.resolve():
        raise ValueError("storage directory contains a symbolic link or traversal")
    return raw


def _safe_file(name: str) -> str:
    tracking.safe_name(name)
    if any(
        p.lower() in _EXCLUDED_COMPONENTS or _SENSITIVE_NAME.search(p)
        for p in name.split("/")
    ):
        raise ValueError(f"excluded snapshot file: {name}")
    return name


def _check_data(block: bytes) -> None:
    if (
        _PRIVATE_HEADER.search(block)
        or _CREDENTIAL_URL.search(block)
        or _SECRET_LITERAL.search(block)
    ):
        raise ValueError(
            "selected snapshot content resembles a credential or private key"
        )


def blob_path(root: Path, sha256: str) -> Path:
    return safe_root(Path(root) / "blobs") / validate_digest(sha256)


def check_bytes(path: Path, checksum: str, size: int) -> None:
    with tracking._plain_reader(path) as stream:
        if (
            os.fstat(stream.fileno()).st_size != size
            or hashlib.file_digest(stream, "sha256").hexdigest() != checksum
        ):
            raise ValueError(f"size or SHA-256 mismatch: {path.name}")


def has_blob(root: Path, sha256: str, size: int) -> bool:
    _size(size)
    try:
        check_bytes(blob_path(root, sha256), sha256, size)
    except FileNotFoundError:
        return False
    return True


def _size(n: int) -> int:
    if type(n) is not int or n < 0:
        raise ValueError("file size must be a nonnegative integer")
    return n


def _persist_blob(
    root: Path,
    stream: BinaryIO,
    size: int,
    expected: str | None,
    *,
    save: bool,
    inspect_settings: bool = False,
) -> str:
    """Stream, verify and atomically install one blob without replacing existing data."""
    _size(size)
    blob_dir = safe_root(Path(root) / "blobs")
    stage = None
    if save:
        blob_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        stage = tempfile.NamedTemporaryFile(dir=blob_dir, delete=False)
    try:
        count = 0
        checksum = hashlib.sha256()
        tail = b""
        while block := stream.read(min(_BLOCK, size - count + 1)):
            count += len(block)
            if count > size:
                raise ValueError("snapshot stream exceeds declared file size")
            _check_data(tail + block)
            if inspect_settings:
                _check_settings(tail + block)
            tail = (tail + block)[-1024:]
            checksum.update(block)
            if stage:
                stage.write(block)
        observed = checksum.hexdigest()
        if count != size or (expected is not None and observed != expected):
            raise ValueError("snapshot stream size or SHA-256 mismatch")
        if stage:
            stage.flush()
            os.fchmod(stage.fileno(), 0o400)
            os.fsync(stage.fileno())
            stage.close()
            target = blob_path(root, observed)
            try:
                os.link(stage.name, target)
            except FileExistsError:
                check_bytes(target, observed, count)
            tracking._fsync_dir(blob_dir)
        return observed
    finally:
        if stage:
            stage.close()
            Path(stage.name).unlink(missing_ok=True)


def store_blob(root: Path, sha256: str, size: int, stream: BinaryIO) -> None:
    _persist_blob(root, stream, size, validate_digest(sha256), save=True)


def build(
    project: Path,
    configs: list[dict],
    files=(),
    dependencies=(),
    inputs=(),
    *,
    cache: bool = True,
) -> dict:
    project = safe_root(project)
    roles: dict[str, str] = {}
    if not isinstance(configs, list) or not configs:
        raise ValueError("at least one resolved run is required")
    for group, role in (
        (files, "source"),
        (dependencies, "dependency"),
        (inputs, "input"),
    ):
        if not isinstance(group, (list, tuple)):
            raise ValueError(
                f"{role} file declarations must be a list of relative paths"
            )
        for name in group:
            name = _safe_file(name)
            if name in roles:
                raise ValueError(f"duplicate snapshot file declaration: {name}")
            roles[name] = role
    for config in configs:
        for name in [
            str(Path(config["working_dir"]) / config["entrypoint"]),
            *config["source_files"],
        ]:
            if roles.setdefault(_safe_file(name), "source") != "source":
                raise ValueError(f"conflicting role for experiment source: {name}")
    records = []
    for name, role in sorted(roles.items()):
        path = tracking.owned_path(project, name)
        if any(
            (p / "pyvenv.cfg").is_file()
            for p in path.parents
            if p.is_relative_to(project)
        ):
            raise ValueError("virtual environments cannot be included in snapshots")
        with tracking._plain_reader(path) as src:
            size = os.fstat(src.fileno()).st_size
            sha = _persist_blob(
                project / ".labkit" / "remote",
                src,
                size,
                None,
                save=cache,
                inspect_settings=path.suffix.lower() in _CONFIG_SUFFIXES,
            )
        records.append(dict(path=name, role=role, sha256=sha, size=size))
    manifest = dict(
        protocol=PROTOCOL,
        labkit_version=PACKAGE_VERSION,
        configs=configs,
        files=records,
    )
    validate_manifest(manifest)
    return manifest


def validate_manifest(manifest: dict) -> None:
    if not isinstance(manifest, dict) or set(manifest) != {
        "protocol",
        "labkit_version",
        "configs",
        "files",
    }:
        raise ValueError("invalid execution snapshot manifest")
    if (
        type(manifest["protocol"]) is not int
        or manifest["protocol"] != PROTOCOL
        or manifest["labkit_version"] != PACKAGE_VERSION
    ):
        raise ValueError("incompatible execution snapshot version")
    configs = manifest["configs"]
    if type(configs) is not list or not configs or type(manifest["files"]) is not list:
        raise ValueError("invalid execution snapshot records")
    _check_data(canonical(configs))
    seen = {}
    for record in manifest["files"]:
        if type(record) is not dict or set(record) != {
            "path",
            "role",
            "sha256",
            "size",
        }:
            raise ValueError("invalid snapshot file record")
        name = _safe_file(record["path"])
        validate_digest(record["sha256"])
        _size(record["size"])
        if name in seen or record["role"] not in ("source", "dependency", "input"):
            raise ValueError("duplicate or invalid snapshot file role")
        seen[name] = record["role"]
    for name in seen:
        if any(p.as_posix() in seen for p in Path(name).parents):
            raise ValueError("snapshot file conflicts with a directory")
    for config in configs:
        if type(config) is not dict or type(config.get("seed")) is not int:
            raise ValueError(
                "snapshot expects resolved configurations with explicit seeds"
            )
        work = config.get("working_dir")
        if work != ".":
            _safe_file(work)
        entry = _safe_file(config.get("entrypoint"))
        for name in [str(Path(work) / entry), *config.get("source_files", ())]:
            if seen.get(name) != "source":
                raise ValueError("entrypoint or declared source absent from snapshot")


def verify_selected(work: Path, manifest: dict) -> None:
    """Rehash each declared file in an independent execution workspace."""
    safe_root(work)
    for r in manifest["files"]:
        check_bytes(tracking.owned_path(work, r["path"]), r["sha256"], r["size"])


def verify_workspace(work: Path, manifest: dict) -> None:
    """Check every declared byte and reject extra, missing or linked workspace entries."""
    expected_files = {r["path"] for r in manifest["files"]}
    expected_dirs = {
        str(d) for n in expected_files for d in Path(n).parents if str(d) != "."
    }
    observed_files, observed_dirs = set(), set()
    for path in work.rglob("*"):
        name = path.relative_to(work).as_posix()
        mode = path.lstat().st_mode
        if stat.S_ISDIR(mode):
            observed_dirs.add(name)
        elif stat.S_ISREG(mode):
            observed_files.add(name)
        else:
            raise ValueError(f"unexpected snapshot entry: {name}")
    if expected_files != observed_files or expected_dirs != observed_dirs:
        raise ValueError("snapshot workspace has unexpected or missing entries")
    verify_selected(work, manifest)


def materialize(root: Path, manifest: dict, snapshot: str) -> Path:
    """Publish a verified workspace under the content digest. Re-audit on reuse."""
    validate_manifest(manifest)
    if digest(manifest) != validate_digest(snapshot):
        raise ValueError("execution snapshot digest mismatch")
    directory = safe_root(root / "snapshots")
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    target = safe_root(directory / snapshot)
    work = safe_root(target / "project")
    if not target.exists():
        stage = Path(tempfile.mkdtemp(dir=directory, prefix=".incoming-"))
        try:
            staged = stage / "project"
            staged.mkdir()
            for r in manifest["files"]:
                dst = staged / r["path"]
                dst.parent.mkdir(parents=True, exist_ok=True)
                with (
                    tracking._plain_reader(blob_path(root, r["sha256"])) as src,
                    dst.open("xb") as out,
                ):
                    shutil.copyfileobj(src, out, length=_BLOCK)
                    out.flush()
                    os.fchmod(out.fileno(), 0o444)
                    os.fsync(out.fileno())
            verify_workspace(staged, manifest)
            tracking.write_json(stage / "manifest.json", manifest)
            for path, _, _ in os.walk(staged, topdown=False):
                os.chmod(path, 0o555)
                tracking._fsync_dir(Path(path))
            tracking._fsync_dir(stage)
            try:
                stage.rename(target)
            except OSError:
                if not target.is_dir():
                    raise
            tracking._fsync_dir(directory)
        finally:
            if stage.exists():
                for path, _, _ in os.walk(stage):
                    os.chmod(path, 0o700)
                shutil.rmtree(stage)
    if tracking._read_json(target / "manifest.json", None) != manifest:
        raise ValueError("stored execution snapshot manifest mismatch")
    verify_workspace(work, manifest)
    return work
