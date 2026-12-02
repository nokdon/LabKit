"""Descriptive and inferential computations with researcher-selected methods."""

from __future__ import annotations

import json
import math
import statistics as std
from collections.abc import Iterable, Mapping, Sequence
from fractions import Fraction
from numbers import Integral, Real
from typing import Any

SUMMARY_METHODS = ("mean", "variance", "std", "sem", "quantile", "t_ci", "bootstrap_ci")
COMPARISON_METHODS = ("mean_difference", "t_ci", "effect_size")


def _methods(methods: Iterable[str], supported: Sequence[str]) -> list[str]:
    if isinstance(methods, str):
        raise ValueError("methods must be a sequence of method names")
    chosen = list(methods)
    if not chosen or any(method not in supported for method in chosen):
        raise ValueError(f"select one or more methods from {', '.join(supported)}")
    if len(set(chosen)) != len(chosen):
        raise ValueError("duplicate statistical method")
    return chosen


def _value(value: Any) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, Real):
        raise ValueError(
            f"expected a real scalar or missing value, got {type(value).__name__}"
        )
    try:
        x = float(value)
    except OverflowError as exc:
        raise ValueError("observation exceeds floating-point range") from exc
    if math.isnan(x):
        return None
    if math.isinf(x):
        raise ValueError("infinite observation")
    return x


def _finite(x: float) -> float:
    if not math.isfinite(x):
        raise ValueError("statistical result exceeds floating-point range")
    return x


def _missing_policy(missing: str) -> None:
    if missing not in ("error", "omit"):
        raise ValueError("missing must be 'error' or 'omit'")


def _confidence(confidence: float) -> None:
    if _value(confidence) is None or not 0 < confidence < 1:
        raise ValueError("confidence must be strictly between zero and one")


def _integer(value: int, minimum: int, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, Integral) or value < minimum:
        raise ValueError(f"{name} must be an integer >= {minimum}")
    return int(value)


def _t_interval(mean: float, se: float, df: float, confidence: float) -> list[float]:
    if se == 0:
        return [mean, mean]
    try:
        from scipy.stats import t
    except ImportError as exc:
        raise ValueError(
            "Student t intervals require SciPy; install the analysis extra"
        ) from exc
    radius = float(t.isf((1 - confidence) / 2, df)) * se
    return [_finite(mean - radius), _finite(mean + radius)]


def _quantile(x: list[float], q: float) -> float:
    ordered = sorted(x)
    position = (len(ordered) - 1) * q
    a, b = math.floor(position), math.ceil(position)
    fraction = position - a
    return (1 - fraction) * ordered[a] + fraction * ordered[b]


def _bootstrap(
    x: list[float], confidence: float, seed: int, resamples: int
) -> list[float]:
    try:
        import numpy as np
    except ImportError as exc:
        raise ValueError(
            "bootstrap intervals require NumPy; install the analysis extra"
        ) from exc
    rng = np.random.Generator(np.random.PCG64(seed))
    observed = np.asarray(x, dtype=float)
    means = np.empty(resamples)
    # Bound the temporary index matrix independently of the resample count.
    batch = max(1, min(256, 262144 // len(observed)))
    for start in range(0, resamples, batch):
        size = min(batch, resamples - start)
        indices = rng.integers(len(observed), size=(size, len(observed)))
        with np.errstate(over="raise", invalid="raise"):
            try:
                means[start : start + size] = observed[indices].mean(axis=1)
            except FloatingPointError as exc:
                raise ValueError("bootstrap mean exceeds floating-point range") from exc
    tail = (1 - confidence) / 2
    limits = np.quantile(means, [tail, 1 - tail], method="linear")
    return [_finite(float(v)) for v in limits]


def summarize(
    values: Iterable[Real | None],
    *,
    methods: Iterable[str],
    confidence: float = 0.95,
    bootstrap_seed: int | None = None,
    missing: str = "error",
    quantile: float = 0.5,
    n_resamples: int = 9999,
) -> dict:
    """Summarize one observation per independent repetition of one configuration."""
    chosen = _methods(methods, SUMMARY_METHODS)
    _missing_policy(missing)
    methodology: dict[str, Any] = {"methods": chosen, "missing": missing}
    if "t_ci" in chosen or "bootstrap_ci" in chosen:
        _confidence(confidence)
        methodology["confidence"] = confidence
    if "quantile" in chosen:
        if _value(quantile) is None or not 0 <= quantile <= 1:
            raise ValueError("quantile must be between zero and one inclusive")
        methodology.update(quantile=quantile, quantile_method="linear")
    if "bootstrap_ci" in chosen:
        bootstrap_seed = _integer(bootstrap_seed, 0, "bootstrap_seed")
        n_resamples = _integer(n_resamples, 2, "n_resamples")
        methodology.update(
            bootstrap_seed=bootstrap_seed,
            n_resamples=n_resamples,
            bootstrap_method="percentile",
            generator="PCG64",
        )

    x = []
    absent = 0
    for raw in values:
        value = _value(raw)
        if value is None:
            if missing == "error":
                raise ValueError(
                    "missing observation; select missing='omit' to exclude and count it"
                )
            absent += 1
        else:
            x.append(value)
    results = {}
    unavailable = {}
    for method in chosen:
        minimum = 1 if method in ("mean", "quantile") else 2
        if len(x) < minimum:
            results[method] = None
            unavailable[method] = f"requires at least {minimum} observations"
            continue
        if method == "mean":
            result = std.mean(x)
        elif method == "variance":
            try:
                result = std.variance(x)
            except OverflowError as exc:
                raise ValueError(
                    "sample variance exceeds floating-point range"
                ) from exc
        elif method == "std":
            result = std.stdev(x)
        elif method == "sem":
            result = std.stdev(x) / math.sqrt(len(x))
        elif method == "quantile":
            result = _quantile(x, quantile)
        elif method == "t_ci":
            result = _t_interval(
                std.mean(x), std.stdev(x) / math.sqrt(len(x)), len(x) - 1, confidence
            )
        else:
            result = _bootstrap(x, confidence, bootstrap_seed, n_resamples)
        results[method] = _finite(result) if isinstance(result, float) else result
    return {
        "n_total": len(x) + absent,
        "n": len(x),
        "n_missing": absent,
        "results": results,
        "unavailable": unavailable,
        "methodology": methodology,
    }


def _seed_values(group: Mapping[int, Real | None]) -> dict[int, float | None]:
    if not isinstance(group, Mapping):
        raise ValueError("each group must map unique seed IDs to observations")
    return {_integer(k, 0, "seed"): _value(v) for k, v in group.items()}


def compare_samples(
    left: Mapping[int, Real | None],
    right: Mapping[int, Real | None],
    *,
    design: str,
    methods: Iterable[str],
    confidence: float = 0.95,
    missing: str = "error",
) -> dict:
    """Compute left minus right for two explicit groups, pairing only by seed ID."""
    chosen = _methods(methods, COMPARISON_METHODS)
    _missing_policy(missing)
    if design not in ("paired", "unpaired"):
        raise ValueError("design must be 'paired' or 'unpaired'")
    methodology = {
        "design": design,
        "methods": chosen,
        "missing": missing,
        "direction": "left minus right",
    }
    if "t_ci" in chosen:
        _confidence(confidence)
        methodology.update(
            confidence=confidence,
            interval="paired Student t" if design == "paired" else "Welch",
        )
    if "effect_size" in chosen:
        methodology["standardization"] = (
            "paired dz" if design == "paired" else "pooled Cohen d"
        )
    a, b = _seed_values(left), _seed_values(right)
    a_valid = {k for k, v in a.items() if v is not None}
    b_valid = {k for k, v in b.items() if v is not None}
    if design == "paired":
        kept = sorted(a_valid & b_valid)
        a_ids = b_ids = kept
        excluded = sorted((a.keys() | b.keys()) - set(kept))
    else:
        a_ids, b_ids = sorted(a_valid), sorted(b_valid)
        excluded = sorted((a.keys() - a_valid) | (b.keys() - b_valid))
    if excluded and missing == "error":
        raise ValueError(
            f"missing observations or unmatched pairs for seeds {excluded}"
        )
    x, y = [a[k] for k in a_ids], [b[k] for k in b_ids]
    differences = [_finite(a[k] - b[k]) for k in a_ids] if design == "paired" else []
    delta = None
    if x and y:
        if differences:
            delta = std.mean(differences)
        else:
            # Separately rounding two large means can erase a small contrast.
            first = sum(map(Fraction.from_float, x)) / len(x)
            second = sum(map(Fraction.from_float, y)) / len(y)
            try:
                delta = float(first - second)
            except OverflowError as exc:
                raise ValueError(
                    "mean difference exceeds floating-point range"
                ) from exc
    results = {}
    unavailable = {}
    for method in chosen:
        if delta is None or (method != "mean_difference" and min(len(x), len(y)) < 2):
            unavailable[method] = (
                "requires observations in both groups"
                if method == "mean_difference"
                else "requires at least two observations per group"
            )
            results[method] = None
        elif method == "mean_difference":
            results[method] = delta
        elif design == "paired":
            sd = std.stdev(differences)
            if method == "t_ci":
                results[method] = _t_interval(
                    delta, sd / math.sqrt(len(x)), len(x) - 1, confidence
                )
            elif sd:
                results[method] = _finite(delta / sd)
            else:
                results[method] = None
                unavailable[method] = "zero standard deviation of paired differences"
        else:
            nx, ny = len(x), len(y)
            sx, sy = std.stdev(x), std.stdev(y)
            if method == "t_ci":
                ex, ey = sx / math.sqrt(nx), sy / math.sqrt(ny)
                se = _finite(math.hypot(ex, ey))
                # Normalized weights avoid squaring large or tiny raw variances.
                df = (
                    1 / ((ex / se) ** 4 / (nx - 1) + (ey / se) ** 4 / (ny - 1))
                    if se
                    else 1
                )
                results[method] = _t_interval(delta, se, df, confidence)
            else:
                dof = nx + ny - 2
                pooled = math.hypot(
                    math.sqrt((nx - 1) / dof) * sx, math.sqrt((ny - 1) / dof) * sy
                )
                if pooled:
                    results[method] = _finite(delta / pooled)
                else:
                    results[method] = None
                    unavailable[method] = "zero pooled standard deviation"
    return {
        "left_total": len(a),
        "right_total": len(b),
        "left_n": len(x),
        "right_n": len(y),
        "left_used_seeds": a_ids,
        "right_used_seeds": b_ids,
        "excluded_seeds": excluded,
        "results": results,
        "unavailable": unavailable,
        "methodology": methodology,
    }


def convergence(
    points: Iterable[tuple[int, Real]],
    *,
    target: Real,
    direction: str,
    consecutive: int = 1,
) -> dict:
    """First completed sequence of qualifying recorded observations along a trajectory."""
    threshold = _value(target)
    count = _integer(consecutive, 1, "consecutive")
    if threshold is None or direction not in ("at_most", "at_least"):
        raise ValueError("select a finite target and direction at_most or at_least")
    n = streak = 0
    previous = reached = None
    for step, raw in points:
        step = _integer(step, 0, "step")
        value = _value(raw)
        if value is None or (previous is not None and step <= previous):
            raise ValueError(
                "convergence requires finite values and strictly increasing steps"
            )
        hit = value <= threshold if direction == "at_most" else value >= threshold
        streak = streak + 1 if hit else 0
        if streak == count and reached is None:
            reached = step
        n += 1
        previous = step
    return {
        "n_steps": n,
        "confirmation_step": reached,
        "target": threshold,
        "direction": direction,
        "consecutive": count,
    }


def sensitivity(
    rows: Iterable[tuple[dict, Real | None]],
    *,
    parameter: str,
    methods: Iterable[str],
    **options: Any,
) -> list[dict]:
    """Summarize a one-factor sweep from (resolved configuration, endpoint) pairs."""
    chosen = _methods(methods, SUMMARY_METHODS)
    reference = None
    groups: dict[str, dict[int, Real | None]] = {}
    for config, value in rows:
        parameters = dict(config["parameters"])
        if parameter not in parameters:
            raise ValueError(f"missing sensitivity parameter {parameter}")
        level = json.dumps(parameters.pop(parameter), sort_keys=True, allow_nan=False)
        fixed = {**config, "parameters": parameters}
        seed = _integer(fixed.pop("seed"), 0, "seed")
        fingerprint = json.dumps(fixed, sort_keys=True, allow_nan=False)
        if reference is not None and fingerprint != reference:
            raise ValueError(
                "configurations differ outside the selected sensitivity parameter and seed"
            )
        reference = fingerprint
        group = groups.setdefault(level, {})
        if seed in group:
            raise ValueError(f"duplicate seed {seed} for parameter level {level}")
        group[seed] = value
    return [
        {
            "parameter": parameter,
            "level": json.loads(level),
            "seeds": sorted(group),
            "summary": summarize(
                (group[s] for s in sorted(group)), methods=chosen, **options
            ),
        }
        for level, group in sorted(groups.items())
    ]
