# Publication figures

Install the analysis extra (`python -m pip install '.[analysis]'`) and choose successful run IDs from `labkit status`. Each figure uses verified metric streams from the final successful attempt. Exporting requires an existing destination directory and a new filename ending in `.png`, `.svg` or `.pdf`. The output is headless and can be generated over SSH.

```sh
labkit plot RUN_ID_1 RUN_ID_2 --metric loss --kind line --output convergence.svg
```

```python
from pathlib import Path
from labkit.visualization import plot_runs

result = plot_runs(
    Path("."), run_ids,
    metric="loss", kind="band", interval="t_ci", confidence=0.95,
    output=Path("loss-band.pdf"),
    xlabel="Iteration", ylabel=r"Objective $L(\theta)$",
    width=6.5, height=3.5, dpi=300, font_family="DejaVu Sans", font_size=10,
)
print(result["manifest"])
```

| Kind | Selection and calculation |
| --- | --- |
| `line`, `scatter`, `convergence` | Each selected run has its own trajectory and legend entry. Each point is a recorded observation. Line segments connect consecutive observations. Convergence displays the original trajectory. |
| `histogram` | One endpoint per selected run. The same equally spaced numeric bin edges apply across groups. Set `bins` (default 10). The ordinate is a raw count. |
| `ecdf` | Each group's empirical cumulative probability uses equal weight for each selected endpoint, including ties. |
| `box` | Each group's median and quartiles, whiskers at the most extreme observations within 1.5 interquartile ranges of the quartiles, and all points beyond the whiskers. |
| `violin` | Groupwise Gaussian kernel-density estimate with Scott bandwidth. It requires two distinct observations per group. |
| `band` | Select `interval="t_ci"` or `"bootstrap_ci"`. Each group's mean and pointwise two-sided interval are calculated across independent repetitions at exactly matching steps, without interpolation. At least two distinct seeds per group are required. Bootstrap intervals require `bootstrap_seed`, and `n_resamples` controls the resampling budget. |
| `sensitivity` | Supply `parameter="x", aggregate="mean"`. The ordinate is the mean selected endpoint at each numeric factor level, with the other settings held fixed. |
| `heatmap` | Supply `parameter="x", parameter_y="y", aggregate="mean"`. Each cell shows the mean selected endpoint on a complete two-factor grid. Numeric levels appear as evenly spaced categories. A colorbar identifies the metric. |

Set `step=100` to select the observation at exactly step 100 for distributions and factor plots. The default `step="last"` selects each run's own last observed metric value. Runs can end at different steps, which the sidecar records. Curve plots use every logged step. A missing observation, failed run, invalid receipt or duplicate run ID raises an error. The caller selects the run set. Report cohort completeness separately through batch reporting. A figure containing selected endpoints cannot establish how many planned runs failed or were left out.

Group membership depends on submission batch, resolved configuration excluding seed, and recorded source, software and hardware profile. Distributions and bands keep distinct groups separate. Each aggregate rejects repeated seeds at one configuration. A factor plot requires one batch and profile, with only the selected axis parameters and seed varying. Each group's run IDs, counts and inputs are available in the sidecar. Statistical assumptions, the observational unit, and whether a mean or interval suits the metric remain the researcher's responsibility. Pointwise bands provide individual-step intervals; simultaneous coverage of the entire trajectory requires a different procedure. [Statistical methods](STATISTICS.md)

## Presentation and provenance

All figure types accept `xlabel`, `ylabel`, `title`, `width` and `height` in inches, `dpi`, `font_size` in points, and `font_family`. Include units directly in the axis labels. Matplotlib mathtext supports mathematical notation. The default categorical color palette uses blue, vermilion and green accents; heatmaps use viridis. Select `xscale="log"` or `yscale="log"` explicitly. Nonpositive coordinates and invalid categorical-axis transformations raise errors. Histograms use linear numeric bin boundaries, including on a logarithmic x axis. Raw trajectories apply no smoothing.

For `loss-band.pdf`, the companion `loss-band.pdf.json` records the run IDs, attempt numbers, seeds, resolved configurations and their hashes, execution-profile fingerprints, plotted metric observations, analysis options, axis labels, derived band limits or aggregate values, Matplotlib version and the SHA-256 digest of the image. Keep the two files together when sharing. Compare the stored digest with `sha256sum loss-band.pdf` to detect changes.

Export stages both files locally and publishes the manifest before the image using exclusive hard links. Existing exports are preserved. If the machine or exporter stops between the two publications, a manifest may exist without its image. Inspect it and choose a new output name for the next export. The destination must support ordinary local file creation and hard links. Timing or metadata in vector files can vary across exports and library versions. The actual input values and analysis settings remain available in the manifest.

```sh
python -m pytest -q tests/integration/test_figures.py
```

Trajectory steps and plotted metric values must be representable as binary64 coordinates. If an integer timestamp or counter cannot be represented exactly, record elapsed steps from an explicitly chosen origin for plotting. The source stream preserves the original exact integers.
