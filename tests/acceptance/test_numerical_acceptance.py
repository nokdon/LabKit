"""Release acceptance checks using exact integer/rational reference calculations."""

import json
import math
import subprocess
import sys
from fractions import Fraction

import numpy as np
import pytest

from labkit.statistics import compare_samples, convergence, summarize


def run_cli(project, *args, check=True):
    return subprocess.run(
        [sys.executable, "-m", "labkit", "--project", str(project), *args],
        capture_output=True,
        text=True,
        check=check,
    )


def test_known_quadrature_and_cancelling_bootstrap_through_cli(tmp_path):
    # The seven deterministic fixture seeds enumerate controlled inputs. This tests
    # mathematical calculations; it makes no statistical coverage claim.
    (tmp_path / "measure.py").write_text(
        """from labkit import Experiment
with Experiment.from_environment() as e:
    n = 2 ** (1 + e.seed)
    midpoint = sum(((j + 0.5) / n)**2 for j in range(n)) / n
    residuals = [-1e16] + [1e16] * 5 + [1.0]
    e.log(step=0, metrics={"integral": midpoint, "residual": residuals[e.seed]})
"""
    )
    (tmp_path / "study.yaml").write_text(
        "name: quadrature\nentrypoint: measure.py\nseeds: 7\n"
        "metrics: [integral, residual]\nresources: {max_parallel: 2}\n"
    )
    batch = json.loads(run_cli(tmp_path, "run", "study.yaml").stdout)
    assert [row["state"] for row in batch["runs"]] == ["SUCCEEDED"] * 7
    command = ["stats", batch["batch_id"], "--step", "0"]
    quadrature = json.loads(
        run_cli(tmp_path, *command, "--metric", "integral", "--method", "mean").stdout
    )
    (group,) = quadrature["groups"]
    # Composite midpoint on x² has exactly -1/(12*n²) bias for integer n.
    exact = [Fraction(1, 3) - Fraction(1, 12 * 4 ** (s + 1)) for s in range(7)]
    assert [o["value"] for o in group["observations"]] == [float(v) for v in exact]
    assert group["statistics"]["results"]["mean"] == float(sum(exact) / 7)

    bootstrap = json.loads(
        run_cli(
            tmp_path,
            *command,
            "--metric",
            "residual",
            "--method",
            "bootstrap_ci",
            "--bootstrap-seed",
            "7331",
            "--n-resamples",
            "9999",
        ).stdout
    )
    # Replay fixed PCG64 indices and compute exact resample totals by *counts*.
    draws = np.random.Generator(np.random.PCG64(7331)).integers(7, size=(9999, 7))
    minus, unit = (draws == 0).sum(axis=1), (draws == 6).sum(axis=1)
    totals = sorted(
        (7 - 2 * int(m) - int(u)) * 10**16 + int(u) for m, u in zip(minus, unit)
    )
    # Both bracketing order statistics at the 2.5% and 97.5% ranks agree.
    assert totals[249] == totals[250] == 1
    assert totals[9748] == totals[9749] == 7 * 10**16
    assert bootstrap["groups"][0]["statistics"]["results"]["bootstrap_ci"] == [
        1 / 7,
        1e16,
    ]


def test_coefficient_of_paired_contrast_preserves_small_terms():
    treatment = {11: 10**16, 23: -(10**16)}
    control = {23: 1, 11: 1}
    result = compare_samples(
        treatment, control, design="paired", methods=["mean_difference", "effect_size"]
    )
    assert result["results"]["mean_difference"] == -1
    assert result["results"]["effect_size"] == pytest.approx(
        -1 / (10**16 * math.sqrt(2)), rel=1e-14, abs=0
    )


def test_interpolated_quantile_uses_exact_binary_input_rank():
    x = [-(10**16), 10**16]
    q = math.nextafter(0.5, 1.0)
    expected = Fraction(x[0]) + (x[1] - x[0]) * Fraction(q)
    assert summarize(x, methods=["quantile"], quantile=q)["results"][
        "quantile"
    ] == float(expected)


def test_integer_threshold_cannot_trigger_a_false_convergence():
    exact_threshold = 2**53 + 1
    # An explicit precision error is admissible. A positive detection is incorrect.
    try:
        result = convergence([(4, 2**53)], target=exact_threshold, direction="at_least")
    except ValueError as exc:
        assert "exact" in str(exc)
    else:
        assert result["confirmation_step"] is None


def test_plot_preserves_separate_integer_steps_or_reports_precision_loss(tmp_path):
    (tmp_path / "clock.py").write_text(
        "from labkit import Experiment\nwith Experiment.from_environment() as e:\n"
        "    e.log(step=2**53, metrics={'y':0})\n    e.log(step=2**53+1, metrics={'y':1})\n"
    )
    (tmp_path / "clock.yaml").write_text(
        "name: clock\nentrypoint: clock.py\nmetrics: [y]\n"
    )
    batch = json.loads(run_cli(tmp_path, "run", "clock.yaml").stdout)
    (source,) = batch["runs"]
    assert source["state"] == "SUCCEEDED"
    output = tmp_path / "clock.svg"
    proc = run_cli(
        tmp_path,
        "plot",
        source["id"],
        "--metric",
        "y",
        "--kind",
        "line",
        "--output",
        str(output),
        check=False,
    )
    assert proc.returncode != 0 and "exact" in proc.stderr.lower()
    assert not output.exists()


@pytest.mark.parametrize(
    "design,correct_effect", [("paired", 1 / math.sqrt(2)), ("unpaired", 1.0)]
)
def test_resolving_small_units_preserves_dimensionless_effect_and_interval(
    design, correct_effect
):
    unit = math.ulp(0.0)
    left = {0: 0, 1: unit}
    right = {0: 0, 1: 0}
    out = compare_samples(left, right, design=design, methods=["effect_size", "t_ci"])
    assert out["results"]["effect_size"] == pytest.approx(correct_effect)
    # Both intervals have df=1, centre u/2 and standard error u/2.
    tcrit = math.tan(math.pi * (0.975 - 0.5))
    assert out["results"]["t_ci"] == [
        ((1 - tcrit) / 2) * unit,
        ((1 + tcrit) / 2) * unit,
    ]
    summary = summarize([0, unit], methods=["variance", "t_ci"])
    assert summary["results"]["variance"] is None
    assert "range" in summary["unavailable"]["variance"]
    assert summary["results"]["t_ci"] == out["results"]["t_ci"]
