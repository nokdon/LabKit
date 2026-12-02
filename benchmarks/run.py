"""Measure public operations on a new temporary CPU project. Run on a quiet machine."""

from __future__ import annotations

import argparse
import importlib.metadata
import json
import os
import platform
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from urllib.request import build_opener, ProxyHandler

from labkit import config, dashboard, execution, tracking


def sample(function, repetitions):
    timings = []
    for _ in range(repetitions):
        start = time.perf_counter_ns()
        function()
        timings.append((time.perf_counter_ns() - start) / 1e6)
    return dict(unit="ms", median=statistics.median(timings), samples=timings)


def measure(project):
    nmetrics = 10000
    script = project / "probe.py"
    script.write_text(
        "from time import perf_counter_ns\n"
        "entered=perf_counter_ns()\n"
        "from labkit import Experiment\n"
        "with Experiment.from_environment() as exp:\n"
        "    start=perf_counter_ns()\n"
        f"    for step in range({nmetrics}):\n"
        "        exp.log(step=step,metrics={'value':step/2})\n"
        "    elapsed=perf_counter_ns()-start\n"
        "    exp.save_artifact('timings.txt',f'{entered} {elapsed}')\n"
    )
    spec = dict(name="benchmark", entrypoint="probe.py", resources={"max_parallel": 4})
    base = config.plan(spec, project)
    grid = config.plan(
        {**spec, "sweep": {"a": list(range(10)), "b": list(range(5))}, "seeds": 20},
        project,
    )
    output = {"expand_1000": sample(lambda: list(grid.runs()), 9)}
    execution.initialize(project)
    starts = []
    rates = []
    for _ in range(5):
        identifier = execution.submit(project, base.runs())
        start = time.perf_counter_ns()
        execution.drain(project, batch_id=identifier)
        (row,) = execution.list_runs(project, identifier)
        if row["state"] != "SUCCEEDED":
            raise RuntimeError(str(row))
        folder = project / ".labkit" / "runs" / row["id"] / "attempts/1"
        entry, elapsed = map(
            int, (folder / "artifacts/timings.txt").read_text().split()
        )
        starts.append((entry - start) / 1e6)
        rates.append(elapsed / nmetrics / 1e3)
    output["dispatch_to_first_script_statement"] = dict(
        unit="ms", median=statistics.median(starts), samples=starts
    )
    output["sdk_log_call"] = dict(
        unit="us/event",
        events_per_trial=nmetrics,
        median=statistics.median(rates),
        samples=rates,
    )
    # Use empty uninstrumented research scripts to isolate concurrency overhead.
    script.write_text("pass\n")
    output["direct_python_process"] = sample(
        lambda: subprocess.run([sys.executable, str(script)], check=True), 5
    )
    design = config.plan({**spec, "seeds": 8}, project)

    def parallel():
        batch = execution.submit(project, design.runs())
        execution.drain(project, batch_id=batch, jobs=4)
        assert all(
            r["state"] == "SUCCEEDED" for r in execution.list_runs(project, batch)
        )

    output["eight_empty_runs_four_jobs"] = sample(parallel, 3)
    output["list_queue"] = sample(lambda: execution.list_runs(project), 15)
    output["list_queue"]["run_count"] = len(execution.list_runs(project))
    output["get_inventory"] = sample(lambda: tracking.inventory(folder), 25)
    with dashboard.server(project) as httpd:
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        opener = build_opener(ProxyHandler({}))

        def request():
            url = f"http://127.0.0.1:{httpd.server_port}/api/overview"
            with opener.open(url, timeout=10) as response:
                json.loads(response.read())

        try:
            output["dashboard_overview_http"] = sample(request, 7)
        finally:
            httpd.shutdown()
            thread.join()
    cpu_model = next(
        (
            line.split(":", 1)[1].strip()
            for line in Path("/proc/cpuinfo").read_text().splitlines()
            if line.startswith("model name")
        ),
        None,
    )
    return dict(
        measured_utc=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        hardware=dict(
            cpu=cpu_model,
            available_cpus=len(os.sched_getaffinity(0)),
            memory=Path("/proc/meminfo").read_text().splitlines()[0],
            platform=platform.platform(),
        ),
        software=dict(
            python=sys.version.split()[0],
            **{
                p: importlib.metadata.version(p) for p in ("labkit-workbench", "PyYAML")
            },
        ),
        measurements=output,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="labkit-bench-") as work:
        report = json.dumps(measure(Path(work)), indent=2, allow_nan=False) + "\n"
    if args.output:
        with args.output.open("x") as stream:
            stream.write(report)
    else:
        print(report, end="")
