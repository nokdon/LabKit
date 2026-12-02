"""Noninteractive, host-key-verified OpenSSH transport for the LabKit host helper."""

from __future__ import annotations

import base64
import fnmatch
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import tempfile

from . import tracking
from . import snapshots

_TRAILER = b"\nLABKIT_QUEUE_V1 "
_MAX_RESPONSE = 128 * 1024 * 1024
_LOCALE = {
    "LANG",
    "LANGUAGE",
    "LC_ALL",
    "LC_CTYPE",
    "LC_NUMERIC",
    "LC_TIME",
    "LC_COLLATE",
    "LC_MONETARY",
    "LC_MESSAGES",
    "LC_PAPER",
    "LC_NAME",
    "LC_ADDRESS",
    "LC_TELEPHONE",
    "LC_MEASUREMENT",
    "LC_IDENTIFICATION",
}


class SSHUnavailable(ConnectionError):
    """The host did not acknowledge the request; an operation may already have run."""


def _client_env() -> dict:
    # SSH can apply SendEnv from a trusted alias. Never offer the application
    # environment (provider API keys, cloud credentials, experiment variables).
    return {
        k: os.environ[k]
        for k in ("PATH", "HOME", "LANG", "LC_ALL", "SSH_AUTH_SOCK")
        if k in os.environ
    }


class SSHTransport:
    def __init__(self, profile: dict):
        self.host = profile["host"]
        self.root = profile["root"]
        self.python = profile["python"]
        if not isinstance(self.host, str) or not re.fullmatch(
            r"(?:[a-zA-Z0-9_][a-zA-Z0-9_.-]*@)?[a-zA-Z0-9][a-zA-Z0-9_.-]*", self.host
        ):
            raise ValueError("use an OpenSSH host alias, optionally prefixed by user@")
        for value in (self.root, self.python):
            if (
                not isinstance(value, str)
                or not value.startswith("/")
                or value == "/"
                or not value.isprintable()
                or ".." in Path(value).parts
            ):
                raise ValueError(
                    "remote root and Python must be explicit absolute paths"
                )
        self.options = [
            "-T",
            "-a",
            "-x",
            "-o",
            "BatchMode=yes",
            "-o",
            "StrictHostKeyChecking=yes",
            "-o",
            "UpdateHostKeys=no",
            "-o",
            "ForwardAgent=no",
            "-o",
            "ClearAllForwardings=yes",
            "-o",
            "ControlPath=none",
            "-o",
            "PermitLocalCommand=no",
            "-o",
            "ConnectTimeout=10",
            "-o",
            "ServerAliveInterval=15",
            "-o",
            "ServerAliveCountMax=3",
        ]
        for key in ("ssh_config", "known_hosts"):
            if key in profile:
                path = os.fspath(profile[key])
                if not Path(path).is_absolute() or not path.isprintable():
                    raise ValueError(f"{key} must name an absolute local path")
                if key == "ssh_config":
                    self.options.extend(["-F", path])
                else:
                    if any(c in path for c in ('"', "\\", "%", "${")):
                        raise ValueError(
                            "unsupported OpenSSH expansion in known_hosts path"
                        )
                    self.options.extend(
                        [
                            "-o",
                            f'UserKnownHostsFile="{path}"',
                            "-o",
                            "GlobalKnownHostsFile=none",
                            "-o",
                            "KnownHostsCommand=none",
                            "-o",
                            "VerifyHostKeyDNS=no",
                        ]
                    )
        if "port" in profile:
            port = profile["port"]
            if type(port) is not int or not 1 <= port <= 65535:
                raise ValueError("SSH port must be an integer between 1 and 65535")
            self.options.extend(["-p", str(port)])

    def endpoint(self) -> tuple[str, int]:
        command = ["ssh", "-G", *self.options, "--", self.host]
        try:
            result = subprocess.run(
                command, capture_output=True, timeout=15, check=True, env=_client_env()
            )
            fields = {}
            for line in result.stdout.decode().splitlines():
                key, _, value = line.partition(" ")
                if key == "setenv":
                    names = [entry.partition("=")[0] for entry in shlex.split(value)]
                    if any(n not in _LOCALE for n in names):
                        raise ValueError(
                            "SSH profile SetEnv may set locale values only; use the experiment environment for execution settings"
                        )
                if key == "sendenv" and any(
                    fnmatch.fnmatchcase(name, pattern)
                    for pattern in value.split()
                    for name in ("SSH_AUTH_SOCK", "PATH", "HOME")
                ):
                    raise ValueError(
                        "SSH profile SendEnv would forward local client settings"
                    )
                fields[key] = value
            return fields["hostname"], int(fields["port"])
        except (KeyError, OSError, subprocess.SubprocessError) as exc:
            raise SSHUnavailable(
                "could not resolve configured OpenSSH endpoint"
            ) from exc

    def call(
        self,
        op: str,
        payload: dict,
        *,
        source: Path | None = None,
        destination: Path | None = None,
    ) -> dict:
        if (op == "put") != (source is not None) or (op == "get") != (
            destination is not None
        ):
            raise ValueError(
                "put requires a source file and get requires a destination file"
            )
        self.endpoint()  # Check effective SetEnv/SendEnv, including alias and included files.
        request = json.dumps(
            {
                "root": self.root,
                "op": op,
                "payload": payload,
                "protocol": snapshots.PROTOCOL,
                "labkit_version": snapshots.PACKAGE_VERSION,
            },
            allow_nan=False,
            separators=(",", ":"),
        ).encode()
        # OpenSSH's remote command is interpreted by a login shell. The executable
        # is shell-quoted. The experiment, paths and parameters travel on stdin.
        args = [self.python, "-I", "-m", "labkit.remote_host"]
        if source is not None:
            args += ["upload", base64.urlsafe_b64encode(request).decode("ascii")]
        command = ["ssh", *self.options, "--", self.host, shlex.join(args)]
        temp = None
        try:
            if destination is None:
                output = tempfile.TemporaryFile()
            else:
                output = tempfile.NamedTemporaryFile(
                    dir=destination.parent, delete=False
                )
                temp = Path(output.name)
            with output:
                try:
                    if source is None:
                        result = subprocess.run(
                            command,
                            input=request,
                            stdout=output,
                            stderr=subprocess.PIPE,
                            env=_client_env(),
                            timeout=86400 if destination is not None else 900,
                        )
                    else:
                        with tracking._plain_reader(source) as stream:
                            result = subprocess.run(
                                command,
                                stdin=stream,
                                stdout=output,
                                stderr=subprocess.PIPE,
                                env=_client_env(),
                                timeout=86400,
                            )
                except (OSError, subprocess.TimeoutExpired) as exc:
                    raise SSHUnavailable(f"OpenSSH failed for {self.host}") from exc
                if result.returncode == 255 or result.returncode < 0:
                    raise SSHUnavailable(
                        f"SSH session to {self.host} was not confirmed; reconnect"
                    )
                if result.returncode:
                    diagnostic = result.stderr.decode(errors="replace").splitlines()
                    message = next(
                        (
                            line[13:][:1000]
                            for line in reversed(diagnostic)
                            if line.startswith("LABKIT_ERROR ")
                        ),
                        None,
                    )
                    if message is None:
                        raise SSHUnavailable(
                            "host helper unavailable; check the configured Python and installed LabKit"
                        )
                    raise ValueError(message)
                if destination is not None:
                    trailer = _TRAILER + payload["queue_id"].encode("ascii")
                    if output.tell() < len(trailer):
                        raise SSHUnavailable("incomplete file transfer")
                    output.seek(-len(trailer), os.SEEK_END)
                    length = output.tell()
                    if output.read() != trailer:
                        raise ValueError(
                            "file transfer has no matching queue acknowledgement"
                        )
                    output.truncate(length)
                    output.flush()
                    os.fsync(output.fileno())
                    reply = {"queue_id": payload["queue_id"], "size": length}
                else:
                    if output.tell() > _MAX_RESPONSE:
                        raise ValueError("host response exceeds control-message limit")
                    output.seek(0)
                    reply = tracking._json(output.read())
                    if not isinstance(reply, dict) or not re.fullmatch(
                        r"[a-f0-9]{32}", str(reply.get("queue_id", ""))
                    ):
                        raise ValueError("invalid SSH host response")
                    if op != "doctor" and reply["queue_id"] != payload.get("queue_id"):
                        raise ValueError("SSH host queue identity mismatch")
            if destination is not None:
                os.replace(temp, destination)
                temp = None
            return reply
        finally:
            if temp is not None:
                temp.unlink(missing_ok=True)
