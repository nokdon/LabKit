"""Independent client-side accounting and integrity checks against a real CPU export."""

import json
from pathlib import Path

import pytest

from labkit import modal_backend, modal_runner, remote, snapshots
from .test_modal_runner import prepared


class VolumeReader:
    def __init__(self, path: Path):
        self.volume = path
        self.downloaded = {}

    def read(self, name):
        with (self.volume / name).open("rb") as stream:
            while chunk := stream.read(997):
                self.downloaded[name] = self.downloaded.get(name, 0) + len(chunk)
                yield chunk


def test_repeated_archive_log_reads_preserve_utf8_and_bound_provider_transfer(
    tmp_path, prepared
):
    volume, prefix, plan = prepared
    assert (
        modal_runner.run(
            volume,
            plan["batch_id"],
            scratch=tmp_path / "work",
            plan_sha256=snapshots.digest(plan),
            commit=lambda: None,
        )
        == 1
    )
    api = VolumeReader(volume)
    project = tmp_path / "laptop"
    project.mkdir()
    with remote._db(project, create=True):
        pass
    rid = plan["run_ids"][0]
    offset = 0
    pieces = []
    for _ in range(3):
        transport = modal_backend.ArchiveTransport(
            project, {}, api, plan, sandbox_id="sb-actualfixture"
        )
        page = transport.call(
            "logs",
            dict(
                queue_id=plan["queue_id"],
                snapshot=plan["snapshot"],
                run_id=rid,
                filename="stdout.log",
                attempt=1,
                offset=offset,
            ),
        )
        pieces.append(page["text"])
        offset = page["next_offset"]
    expected = "x" * 65535 + "λ\n"
    assert offset == len(expected.encode())
    assert "".join(pieces) == expected
    assert (
        sum(count for name, count in api.downloaded.items() if "/results/" in name)
        == offset
    )

    other = tmp_path / "another-laptop"
    other.mkdir()
    with remote._db(other, create=True):
        pass
    marker = prefix / "runs" / rid / "descriptor.json"
    changed = json.loads(marker.read_text())
    changed["plan_sha256"] = "0" * 64
    marker.write_text(json.dumps(changed))
    with pytest.raises(ValueError, match="authorized plan"):
        modal_backend.ArchiveTransport(
            other, {}, api, plan, sandbox_id="sb-actualfixture"
        ).call(
            "status",
            {"queue_id": plan["queue_id"], "snapshot": plan["snapshot"], "run_id": rid},
        )
