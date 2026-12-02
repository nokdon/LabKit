"""Disposable, unprivileged OpenSSH server with a pinned host key and private identity."""

import getpass
import io
import os
import shutil
import socket
import subprocess
import time
from contextlib import contextmanager


class Loopback:
    def __init__(self, path, python):
        path.mkdir(mode=0o700)
        self.directory = path
        self.process = None
        self.sshd = shutil.which("sshd") or "/usr/sbin/sshd"
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            self.port = sock.getsockname()[1]
        for name in ("server", "client"):
            subprocess.run(
                ["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(path / name)],
                check=True,
            )
        hostname = "127.0.0.1"
        (path / "pinned").write_text(
            f"[{hostname}]:{self.port} " + (path / "server.pub").read_text()
        )
        self.user = getpass.getuser()
        (path / "sshd_config").write_text(
            f"Port {self.port}\nListenAddress {hostname}\nHostKey {path / 'server'}\n"
            f"PidFile {path / 'sshd.pid'}\nAuthorizedKeysFile {path / 'client.pub'}\n"
            f"AllowUsers {self.user}\n"
            "UsePAM no\nPasswordAuthentication no\nKbdInteractiveAuthentication no\n"
            "PermitEmptyPasswords no\nPubkeyAuthentication yes\nAuthenticationMethods publickey\n"
            # Disposable keys are under a private directory below a sticky temp root.
            "StrictModes no\nAllowTcpForwarding no\nAllowAgentForwarding no\n"
            "PermitUserEnvironment no\nPermitTTY no\nX11Forwarding no\nLogLevel ERROR\n"
        )
        (path / "client_config").write_text(
            f"Host labkit-loop\n HostName {hostname}\n Port {self.port}\n User {self.user}\n"
            f' IdentityFile "{path / "client"}"\n IdentitiesOnly yes\n GlobalKnownHostsFile /dev/null\n'
            " IdentityAgent none\n"
        )
        self.profile = {
            "host": "labkit-loop",
            "root": str(path / "host-queue"),
            "python": str(python),
            "ssh_config": str(path / "client_config"),
            "known_hosts": str(path / "pinned"),
        }

    def start(self):
        with (self.directory / "server.log").open("ab") as log:
            self.process = subprocess.Popen(
                [self.sshd, "-D", "-e", "-f", str(self.directory / "sshd_config")],
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=log,
            )
        for _ in range(100):
            if self.process.poll() is not None:
                raise RuntimeError(
                    "test sshd exited: "
                    + (self.directory / "server.log").read_text()[-1500:]
                )
            try:
                with socket.create_connection(("127.0.0.1", self.port), timeout=0.1):
                    return
            except OSError:
                time.sleep(0.025)
        raise TimeoutError("test sshd failed to open loopback socket")

    def stop(self):
        if self.process is not None:
            self.process.terminate()
            self.process.wait(timeout=10)
            self.process = None


@contextmanager
def loopback(path, python):
    if not os.path.isabs(python):
        raise ValueError("use an absolute interpreter path")
    host = Loopback(path, python)
    try:
        host.start()
        yield host
    finally:
        host.stop()


class InProcessHost:
    def __init__(self, path):
        self.path = path

    def call(self, operation, payload, *, source=None, destination=None):
        from labkit import remote_host, snapshots

        packet = {
            "root": str(self.path),
            "op": operation,
            "payload": payload,
            "protocol": snapshots.PROTOCOL,
            "labkit_version": snapshots.PACKAGE_VERSION,
        }
        out = io.BytesIO()
        reply = remote_host.dispatch(
            packet, io.BytesIO(source.read_bytes() if source else b""), out
        )
        if destination is not None:
            record = remote_host._TRAILER + payload["queue_id"].encode("ascii")
            assert out.getvalue().endswith(record)
            destination.write_bytes(out.getvalue()[: -len(record)])
            return {"queue_id": payload["queue_id"]}
        return reply
