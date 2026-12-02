"""Cross-review controls built independently from the numerical and scheduler fixes."""

import json
import subprocess
import sys
from fractions import Fraction

import numpy as np

from labkit.statistics import compare_samples, summarize


def test_bootstrap_against_integer_order_statistics_across_seeds():
    values = [-(2**55), 2**55, 2, 2**55, 2**55, 2**55, 2**55]
    for seed in (2, 22, 222, 2222, 4201):
        draws = np.random.Generator(np.random.PCG64(seed)).integers(
            len(values), size=(2049, len(values))
        )
        totals = sorted(sum(values[i] for i in row) for row in draws)
        for confidence in (0.875, 0.5, 0.75, 0.9375):
            tail = (1 - Fraction(confidence)) / 2
            expected = []
            for probability in (tail, 1 - tail):
                rank, remainder = divmod(probability * (len(totals) - 1), 1)
                exact = totals[rank] * (1 - remainder) + totals[rank + 1] * remainder
                expected.append(float(exact / len(values)))
            result = summarize(
                values,
                methods=["bootstrap_ci"],
                bootstrap_seed=seed,
                confidence=confidence,
                n_resamples=len(totals),
            )
            assert result["results"]["bootstrap_ci"] == expected
    contrast = compare_samples(
        dict(enumerate([2**55, -(2**55)] * 2)),
        dict.fromkeys(range(4), 2),
        design="paired",
        methods=["mean_difference"],
    )
    assert contrast["results"]["mean_difference"] == -2


def test_concurrent_scripts_share_cwd_and_have_private_attempt_scratch(tmp_path):
    source = """from pathlib import Path
import time
from labkit import Experiment

def wait(filename):
    deadline = time.monotonic() + 10
    while not Path(filename).exists():
        if time.monotonic() > deadline:
            raise TimeoutError(filename)
        time.sleep(0.01)

with Experiment.from_environment() as exp:
    scratch = exp.attempt_dir if exp.config['private'] else Path.cwd()
    if exp.seed == 7:
        wait('first_ready')
    (scratch / 'work.dat').write_text(str(exp.seed))
    Path('first_ready' if exp.seed == 3 else 'second_ready').touch()
    wait('second_ready')
    exp.log(metrics={'seed_seen': int((scratch / 'work.dat').read_text())})
"""
    for private, expected in ((False, {3: 7, 7: 7}), (True, {3: 3, 7: 7})):
        project = tmp_path / str(private)
        project.mkdir()
        (project / "entry.py").write_text(source)
        (project / "study.yaml").write_text(
            json.dumps(
                {
                    "name": "isolation",
                    "entrypoint": "entry.py",
                    "seeds": [3, 7],
                    "parameters": {"private": private},
                    "resources": {"max_parallel": 2},
                    "metrics": ["seed_seen"],
                }
            )
        )
        cli = [sys.executable, "-m", "labkit", "--project", str(project)]
        batch = json.loads(
            subprocess.check_output(
                [*cli, "run", "study.yaml", "--jobs", "2"], timeout=30
            )
        )
        results = json.loads(
            subprocess.check_output(
                [
                    *cli,
                    "stats",
                    batch["batch_id"],
                    "--metric",
                    "seed_seen",
                    "--step",
                    "0",
                    "--method",
                    "mean",
                ],
                timeout=30,
            )
        )
        obs = results["groups"][0]["observations"]
        assert {o["seed"]: o["value"] for o in obs} == expected
