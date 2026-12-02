# LabKit

LabKit runs researcher-defined Python experiments on a Linux workstation or server. Give it a script, parameters and seeds. It validates the design, schedules isolated attempts, captures evidence, and computes the statistics you request.

**Release acceptance.** Independent testing found scientific and provenance defects in published 0.1.0. Use the corrected candidate for evaluation and consult the [acceptance decision and reproduction cases](RELEASE_ACCEPTANCE.md) before relying on results. Historical 0.1.0 records need separate review.

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install '.[analysis]'
labkit validate examples/monte_carlo.yaml --preview
labkit run examples/monte_carlo.yaml
labkit dashboard
```

The example launches eight CPU runs. For a complete demonstration with actual reports, a figure, a checkpoint resume and a linked reproduction, run `python examples/walkthrough.py`. Source installations also include an opt-in NVIDIA CUDA memory test. See the [five-minute quickstart](QUICKSTART.md).

## Use it for research

| Task | Entry point |
|---|---|
| Specify the exact design, seed sequence and size limit | [Configuration](CONFIGURATION.md) |
| Integrate a Python script, log metrics or register a checkpoint | [Experiment SDK](EXPERIMENT_API.md) |
| Assign NVIDIA devices or control memory policy | [GPU execution](GPU_EXECUTION.md) |
| Monitor logs, devices, trajectories and run history in a browser | [Dashboard](DASHBOARD.md) |
| Inspect provenance, replay a configuration or verify saved outputs | [Reproducibility](REPRODUCIBILITY.md) |
| Compute seed-level uncertainty or compare paired groups | [Statistical methods](STATISTICS.md) |
| Export PNG, SVG, PDF and associated data | [Figures](VISUALIZATION.md) |
| Export attributable tables and reports | [Reporting](docs/REPORTING.md) |
| Diagnose failed runs or recover interrupted work | [Troubleshooting](docs/TROUBLESHOOTING.md) |

Use `labkit --help` and `labkit COMMAND --help` for option syntax. Set the project explicitly with `labkit --project DIRECTORY COMMAND`. Installation into an existing research environment requires only PyYAML for execution. The analysis extra adds NumPy, SciPy and Matplotlib. CPU runs require no accelerator or service. The researcher supplies their own framework and controls its numerical setup.

## Storage

```text
.labkit/
  queue.sqlite3                    run, attempt and reservation history
  runs/<run-id>/
    config.json                    immutable resolved parameters, resources and seed
    attempts/1/
      environment.json             launch provenance
      stdout.log, stderr.log       captured process output
      metrics.jsonl                observations, one record per logging step
      artifacts/, checkpoints/     attempt-owned registered payloads
      outputs.json                 names, byte lengths and SHA-256 digests
      metadata.json, progress.json SDK metadata and progress, if supplied
      verified.json                successful output verification receipt
  reports/                         optional export destination
```

Files appear when produced. Inspect a run with `labkit inspect RUN_ID`. Run `labkit verify RUN_ID` to recheck a successful attempt, including registered artifact bytes. There is no automatic expiration. For a portable backup, stop dispatching, wait for or cancel admitted work, then copy the entire project including the hidden storage directory.

## Implementation and evidence

Read the [architecture and upstream evaluation](ARCHITECTURE.md), [known limits](KNOWN_LIMITATIONS.md), [verification and benchmark report](FINAL_REPORT.md) and [contributor guide](CONTRIBUTING.md). The [development status](DEVELOPMENT_STATUS.md) records the release state. Linux on a single host with a local filesystem is the supported execution environment. Use the same CLI after logging in to a remote server if desired. Automated remote dispatch is future work.

[View an actual generated report](examples/results/study.md) and its [publication figure](examples/results/area.svg).
