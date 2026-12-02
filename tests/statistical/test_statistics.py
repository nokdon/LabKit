import math

import numpy as np
import pytest
from scipy import stats

from labkit.statistics import compare_samples, convergence, sensitivity, summarize


def test_descriptive_reference():
    x = [2, 4, 4, 4, 5, 5, 7, 9]
    result = summarize(
        x, methods=["mean", "variance", "std", "sem", "quantile", "t_ci"], quantile=0.25
    )
    r = result["results"]
    assert result["n"] == result["n_total"] == len(x)
    assert r["mean"] == 5
    assert r["variance"] == pytest.approx(32 / 7)  # denominator n - 1
    assert r["std"] == pytest.approx(np.std(x, ddof=1))
    assert r["sem"] == pytest.approx(stats.sem(x))
    assert r["quantile"] == pytest.approx(np.quantile(x, 0.25))
    assert r["t_ci"] == pytest.approx(
        stats.t.interval(0.95, 7, loc=5, scale=stats.sem(x))
    )


def test_empty_single_constant():
    empty = summarize([], methods=["mean", "variance", "t_ci"])
    assert empty["results"] == dict.fromkeys(["mean", "variance", "t_ci"])
    assert len(empty["unavailable"]) == 3
    single = summarize(
        [3], methods=["mean", "sem", "quantile", "bootstrap_ci"], bootstrap_seed=99
    )
    assert single["results"] == {
        "mean": 3,
        "sem": None,
        "quantile": 3,
        "bootstrap_ci": None,
    }
    constant = summarize([3, 3], methods=["t_ci", "bootstrap_ci"], bootstrap_seed=0)
    assert constant["results"] == {"t_ci": [3, 3], "bootstrap_ci": [3, 3]}


def test_seeded_bootstrap_reference():
    x = np.array([4.3, 5.2, 7.1, 0.2, -3.1, 1.8, 2.4])
    args = {
        "methods": ["bootstrap_ci"],
        "bootstrap_seed": 123,
        "n_resamples": 1001,
        "confidence": 0.90,
    }
    result = summarize(x, **args)
    assert result == summarize(x, **args)
    # Independent reference API. A Generator passed via random_state retains PCG64.
    low, high = stats.bootstrap(
        (x,),
        np.mean,
        method="percentile",
        confidence_level=0.9,
        n_resamples=1001,
        random_state=np.random.Generator(np.random.PCG64(123)),
    ).confidence_interval
    assert result["results"]["bootstrap_ci"] == pytest.approx([low, high])


@pytest.mark.parametrize("bad", [True, math.inf, -math.inf, "3", [5], 10**400])
def test_invalid_observation_never_treated_as_missing(bad):
    with pytest.raises(ValueError):
        summarize([bad], methods=["mean"], missing="omit")


def test_missing_nan_and_cancellation():
    with pytest.raises(ValueError, match="missing"):
        summarize([None], methods=["mean"])
    x = summarize([np.nan, None, 1e16, 1, -1e16], methods=["mean"], missing="omit")
    assert (x["n"], x["n_missing"], x["n_total"]) == (3, 2, 5)
    assert x["results"]["mean"] == pytest.approx(1 / 3)


@pytest.mark.parametrize(
    "opts",
    [
        {"methods": []},
        {"methods": ["mean", "mean"]},
        {"methods": "mean"},
        {"methods": ["bogus"]},
        {"methods": ["quantile"], "quantile": math.nan},
        {"methods": ["t_ci"], "confidence": 1.0},
        {"methods": ["bootstrap_ci"]},
        {"methods": ["bootstrap_ci"], "bootstrap_seed": -1},
        {"methods": ["bootstrap_ci"], "bootstrap_seed": 1, "n_resamples": True},
        {"methods": ["mean"], "missing": "drop"},
    ],
)
def test_invalid_requests(opts):
    with pytest.raises(ValueError):
        summarize([3, 4], **opts)


def test_paired_matches_id_not_position():
    left, right = {1: 6, 8: 8, 9: 5}, {9: 3, 1: 9, 8: 2}
    differences = np.array([-3, 6, 2])
    r = compare_samples(
        left, right, design="paired", methods=["mean_difference", "t_ci", "effect_size"]
    )
    assert r["results"]["mean_difference"] == pytest.approx(np.mean(differences))
    assert r["results"]["t_ci"] == pytest.approx(
        stats.t.interval(
            0.95, 2, loc=np.mean(differences), scale=stats.sem(differences)
        )
    )
    assert r["results"]["effect_size"] == pytest.approx(
        np.mean(differences) / np.std(differences, ddof=1)
    )


def test_unpaired_welch_and_standardization():
    x, y = [2, 4, 5, 8, 10], [19, 51, 22]
    r = compare_samples(
        dict(enumerate(x)),
        dict(enumerate(y)),
        design="unpaired",
        methods=["mean_difference", "t_ci", "effect_size"],
        confidence=0.9,
    )
    reference = stats.ttest_ind(x, y, equal_var=False)
    if hasattr(reference, "confidence_interval"):
        ci = reference.confidence_interval(0.9)
    else:  # SciPy 1.10 predates the ttest result interval method.
        ex = np.var(x, ddof=1) / len(x)
        ey = np.var(y, ddof=1) / len(y)
        df = (ex + ey) ** 2 / (ex**2 / (len(x) - 1) + ey**2 / (len(y) - 1))
        ci = stats.t.interval(
            0.9, df, loc=np.mean(x) - np.mean(y), scale=np.sqrt(ex + ey)
        )
    assert r["results"]["t_ci"] == pytest.approx(ci)
    delta = np.mean(x) - np.mean(y)
    assert r["results"]["mean_difference"] == pytest.approx(delta)
    pooled = math.sqrt((4 * np.var(x, ddof=1) + 2 * np.var(y, ddof=1)) / 6)
    assert r["results"]["effect_size"] == pytest.approx(delta / pooled)


def test_missing_and_unpaired_seeds():
    left, right = {1: 4, 2: 8, 3: np.nan}, {1: 3, 3: None, 4: 2}
    with pytest.raises(ValueError, match="unmatched"):
        compare_samples(left, right, design="paired", methods=["mean_difference"])
    r = compare_samples(
        left,
        right,
        design="paired",
        methods=["mean_difference", "t_ci"],
        missing="omit",
    )
    assert r["excluded_seeds"] == [2, 3, 4]
    assert r["left_n"] == r["right_n"] == 1
    assert r["results"] == {"mean_difference": 1, "t_ci": None}
    assert "t_ci" in r["unavailable"]
    u = compare_samples(
        left, right, design="unpaired", methods=["mean_difference"], missing="omit"
    )
    assert u["left_used_seeds"] == [1, 2] and u["right_used_seeds"] == [1, 4]


@pytest.mark.parametrize("design", ["paired", "unpaired"])
def test_degenerate_effect_size_and_intervals(design):
    r = compare_samples(
        {1: 4, 2: 4}, {1: 3, 2: 3}, design=design, methods=["t_ci", "effect_size"]
    )
    assert r["results"] == {"t_ci": [1, 1], "effect_size": None}
    assert list(r["unavailable"]) == ["effect_size"]


def test_trajectory_threshold():
    points = [(1, 0), (3, 2), (5, 1), (10, 0)]
    assert (
        convergence(points, target=1, direction="at_most", consecutive=2)[
            "confirmation_step"
        ]
        == 10
    )
    assert (
        convergence(points, target=3, direction="at_least")["confirmation_step"] is None
    )
    with pytest.raises(ValueError, match="increasing"):
        convergence([(2, 1), (2, 0)], target=0, direction="at_most")


def test_one_factor_sensitivity():
    rows = [
        ({"name": "t", "seed": s, "parameters": {"a": a, "b": 4}}, (s + a) / 2)
        for s in [1, 2]
        for a in [0, 1]
    ]
    groups = sensitivity(rows, parameter="a", methods=["mean"])
    assert [g["summary"]["results"]["mean"] for g in groups] == [0.75, 1.25]
    with pytest.raises(ValueError, match="duplicate"):
        sensitivity(rows + [rows[0]], parameter="a", methods=["mean"])
    with pytest.raises(ValueError, match="differ outside"):
        sensitivity(
            rows + [({"name": "t", "seed": 3, "parameters": {"a": 0, "b": 5}}, 12)],
            parameter="a",
            methods=["mean"],
        )


def test_extreme_comparisons_fail_clearly():
    with pytest.raises(ValueError, match="range"):
        summarize([1e308, -1e308], methods=["variance"])
    with pytest.raises(ValueError, match="range"):
        compare_samples(
            {0: 1e308}, {0: -1e308}, design="paired", methods=["mean_difference"]
        )
