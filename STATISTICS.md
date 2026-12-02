# Statistical analysis

Choose the experimental unit and endpoint before inspecting group differences. For a seeded simulation, one final value from each independent seed at fixed parameters can supply one observation. Repeated measurements from a single training trajectory are correlated. Treat steps as an ordered curve. A repeated seed, a resubmitted run or a retry does not increase the number of independent repetitions.

## Summary of independent endpoints

```python
from labkit.statistics import summarize

estimate = summarize(
    [0.62, 0.65, 0.58, None],
    methods=["mean", "sem", "t_ci", "quantile", "bootstrap_ci"],
    missing="omit",
    confidence=0.95,
    quantile=0.25,
    bootstrap_seed=129,
    n_resamples=9999,
)
print(estimate["n_total"], estimate["n"], estimate["n_missing"])
print(estimate["results"], estimate["unavailable"], estimate["methodology"])
```

Each requested calculation includes the analyzed count through the shared field `n`. The finite observations are the same for every method in one summary. Default `missing="error"` rejects `None` and NaN. Explicit `"omit"` counts both as missing. Infinity, booleans and nonnumeric data raise errors under either policy. An empty sample returns null results and reasons. Missing runs can change the scientific population represented by an estimate. Record the failed or absent run IDs alongside reported omissions.

| Method | Calculation and assumptions |
| --- | --- |
| `mean` | Arithmetic sample mean, requiring at least one observation. |
| `variance`, `std` | Sample variance with denominator *n* − 1 and its square root, requiring at least two observations. These estimate population dispersion from a sample. |
| `sem` | Sample standard deviation divided by √*n*. This estimates mean uncertainty for independent, identically distributed repetitions with finite variance. |
| `quantile` | Linearly interpolated empirical quantile at rank (*n* − 1)*q* with zero-based ranks. Set `quantile` in [0, 1]. A single observation is returned for every rank. |
| `t_ci` | Two-sided Student *t* interval for the population mean, with *n* − 1 degrees of freedom. Exact coverage assumes independent normal observations, approximate coverage otherwise depends on the distribution and sample size. Requires SciPy for critical values. |
| `bootstrap_ci` | Two-sided percentile interval for the mean. Draw *n* observations with replacement per resample, then use linearly interpolated quantiles of the resampled means. Requires NumPy, at least two observations, an explicit integer seed and at least two resamples. |

The confidence argument is in (0, 1) and defaults to 0.95 only when an interval is requested. Constant samples yield a zero-width interval under these formulas. Such samples give the bootstrap no evidence about unobserved values. Percentile intervals are sensitive to sample size, skew and dependence. The budget of 9,999 resamples is adjustable. Seed, ordered observations, NumPy version, resample count and PCG64 generator identify the resampling calculation. The bootstrap works in batches. Its output array stores one double per resample. Calculations use finite binary64 observations. An integer without an exact binary64 representation raises a precision error before analysis. To analyze small differences between large counters, subtract an explicit integer origin before conversion. Raw stored observations retain their original values.

Resample totals use exact integer numerators derived from the binary64 observations. Each mean rounds after division. Rank interpolation and paired differences also retain fractional terms until the estimator is evaluated. Small-amplitude samples are rescaled internally by a power of two for standardization and t intervals. A positive sample variance, standard deviation or standard error that would round to zero is reported as unavailable.

## Compare two prespecified groups

```python
from labkit.statistics import compare_samples

comparison = compare_samples(
    {7: 0.61, 8: 0.62, 9: 0.57},
    {9: 0.54, 7: 0.59, 8: 0.60},
    design="paired",
    methods=["mean_difference", "t_ci", "effect_size"],
)
```

Both designs compute left minus right. Inputs map unique seed IDs to one endpoint each. Check for duplicate seeds before constructing a dictionary from raw runs. Paired designs require the same experimental unit in each pair and independence across pairs. LabKit joins the two sets by seed ID. When a seed is missing in either group, default processing raises an error. Explicit omission drops the entire incomplete pair. The paired interval uses Student *t* applied to within-pair differences. Paired standardized effect size is Cohen's *d*<sub>z</sub>, mean difference divided by the sample standard deviation of differences.

Choose `design="unpaired"` for independent groups. An overlapping integer seed label can refer to a shared random stream, so independence must be justified by the researcher. The unpaired interval uses Welch standard errors and Welch–Satterthwaite degrees of freedom. The interval accommodates unequal population variances. The unpaired standardized effect size uses the pooled within-group sample standard deviation, weighted by each group's degrees of freedom. Interpret that standardization in light of population-scale differences. A zero denominator gives a null effect size and an explanation. The result records used seed IDs on each side, excluded seed IDs, input counts and usable counts. No test decision or significance label is generated. [SciPy independent-samples reference](https://docs.scipy.org/doc/scipy/reference/generated/scipy.stats.ttest_ind.html)

## Convergence and sensitivity

`convergence([(0, 3.2), (10, 0.7), (20, 0.6)], target=1, direction="at_most", consecutive=2)` returns confirmation step 20. The criterion applies to successive **recorded observations**. Step numbers must increase, and samples may be unevenly spaced. Choose `at_most` or `at_least`. If no qualifying sequence completes, the confirmation step is null. A threshold crossing describes this trajectory and does not establish mathematical convergence.

`sensitivity(rows, parameter="learning_rate", methods=["mean", "sem"])` accepts pairs of resolved configuration dictionaries and researcher-selected scalar endpoints. All resolved fields other than the varied parameter and seed must match exactly. Duplicate seeds at one level raise an error. Each level returns its seed list and its own summary. Missing or failed planned runs need to be supplied explicitly as missing endpoints to enter the counts. The function performs no extra pairwise comparisons or causal interpretation.

## Verify the computations

```sh
python -m pytest -q tests/statistical
```

The tests cover analytical moments, NumPy quantiles, SciPy *t* intervals, Welch intervals, reproducible percentile bootstrap results, missing pairs, constant and singleton samples, correlations within trajectories, invalid input and overflow. [NumPy quantile definitions](https://numpy.org/doc/stable/reference/generated/numpy.quantile.html) · [SciPy bootstrap reference](https://docs.scipy.org/doc/scipy/reference/generated/scipy.stats.bootstrap.html)
