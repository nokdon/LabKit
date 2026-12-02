"""Cross-review of a native helper, user startup hooks and captured Python source."""

import json
import os
import py_compile
import signal
import subprocess
import sys
import time
from pathlib import Path


def cli(project, *args):
    return [sys.executable, "-m", "labkit", "--project", str(project), *args]


def invoke(project, *args):
    return json.loads(
        subprocess.run(
            cli(project, *args), capture_output=True, check=True, text=True, timeout=20
        ).stdout
    )


def test_cancel_nested_helper_delivers_graceful_stop(tmp_path):
    # The helper is an ordinary child with its own process group and a graceful
    # shutdown marker. It retains the attempt session and should receive SIGTERM.
    (tmp_path / "helper.py").write_text(
        """import os, signal, time
from pathlib import Path
def stop(sig, frame):
    Path("flushed").write_text("checkpoint flushed")
    raise SystemExit(0)
signal.signal(signal.SIGTERM, stop)
Path("identity").write_text(f"{os.getpid()} {os.getsid(0)}")
time.sleep(10)
"""
    )
    (tmp_path / "driver.py").write_text(
        "import subprocess, sys\n"
        "subprocess.run([sys.executable, 'helper.py'], process_group=0, check=True)\n"
    )
    (tmp_path / "study.yaml").write_text("name: native_helper\nentrypoint: driver.py\n")
    wait_for = tmp_path / "identity"
    admission = invoke(tmp_path, "run", "study.yaml", "--enqueue")
    (run,) = invoke(tmp_path, "status", "--batch", admission["batch_id"])
    dispatcher = subprocess.Popen(
        cli(tmp_path, "work", "--batch", admission["batch_id"]), stdout=subprocess.PIPE
    )
    fd = None
    try:
        until = time.monotonic() + 8
        while not wait_for.is_file() or len(wait_for.read_text().split()) != 2:
            assert dispatcher.poll() is None and time.monotonic() < until
            time.sleep(0.025)
        pid, sid = map(int, wait_for.read_text().split())
        fd = os.pidfd_open(pid)
        assert os.getsid(pid) == sid != pid and os.getpgid(pid) == pid
        invoke(tmp_path, "cancel", run["id"])
        out, _ = dispatcher.communicate(timeout=10)
        assert (
            dispatcher.returncode == 1
            and json.loads(out)["runs"][0]["state"] == "CANCELLED"
        )
        assert (tmp_path / "flushed").is_file(), (
            "the session helper never received SIGTERM"
        )
        stat = Path(f"/proc/{pid}/stat")
        assert not stat.exists() or stat.read_text().rsplit(")", 1)[1].split()[0] == "Z"
    finally:
        if fd is not None:
            try:
                signal.pidfd_send_signal(fd, signal.SIGKILL)
            except ProcessLookupError:
                pass
            os.close(fd)
        if dispatcher.poll() is None:
            dispatcher.kill()
            dispatcher.wait()


def test_linked_replay_reads_captured_subprocess_source_and_runs_hooks_once(tmp_path):
    hooks = tmp_path / "hooks"
    hooks.mkdir()
    (hooks / "sitecustomize.py").write_text(
        "import os\nfrom pathlib import Path\n"
        "with (Path(os.environ['LABKIT_ATTEMPT_DIR'])/'hooks.log').open('a') as f:\n"
        "    f.write(str(os.getpid())+'\\n')\n"
    )
    coeff = tmp_path / "coefficient.py"
    stamp = 1_700_000_000
    coeff.write_text("gain = 6\n")
    os.utime(coeff, (stamp, stamp))
    py_compile.compile(
        str(coeff),
        doraise=True,
        invalidation_mode=py_compile.PycInvalidationMode.TIMESTAMP,
    )
    coeff.write_text("gain = 9\n")
    os.utime(coeff, (stamp, stamp))
    (tmp_path / "driver.py").write_text(
        """import os, sys, json, subprocess
from pathlib import Path
value = int(subprocess.check_output([sys.executable, "-c","from coefficient import gain; print(gain**2)"]))
folder = Path(os.environ["LABKIT_ATTEMPT_DIR"])
hooks = (folder/"hooks.log").read_text().splitlines()
(folder/"metrics.jsonl").write_text(json.dumps({"step":0,"metrics":{"square":value,"hooks":len(hooks)}})+"\\n")
"""
    )
    (tmp_path / "study.yaml").write_text(
        f"name: code_replay\nentrypoint: driver.py\nsource_files: [coefficient.py]\n"
        f"env: {{PYTHONPATH: {json.dumps(str(hooks))}}}\nmetrics: [square, hooks]\n"
    )
    baseline = invoke(tmp_path, "run", "study.yaml")["runs"][0]
    assert baseline["state"] == "SUCCEEDED"
    reproduced = invoke(tmp_path, "reproduce", baseline["id"])
    child = invoke(tmp_path, "inspect", reproduced["right"]["run_id"])
    assert child["parent_run"] == baseline["id"] and child["state"] == "SUCCEEDED"
    observed = [reproduced[side]["latest_observed"] for side in ("left", "right")]
    expected = {"square": {"step": 0, "value": 81}, "hooks": {"step": 0, "value": 2}}
    assert observed == [expected, expected]
