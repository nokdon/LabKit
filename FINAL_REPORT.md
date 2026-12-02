# LabKit 0.1.0 verification report

**Release scope.** LabKit executes, records, compares and reports researcher-defined experiments on a single Linux host. The researcher chooses the algorithms, parameter combinations, seeds, endpoints, statistical methods and interpretations. The repository includes an installable Python package, a working local browser interface, runnable examples, example exports, benchmarks and independent audit regressions.

Start with the [quickstart](QUICKSTART.md). The [example report](examples/results/study.md), [underlying observations](examples/results/observations.csv), [vector figure](examples/results/area.svg), [optimization curves](examples/results/optimization.pdf) and [LaTeX fragment](examples/results/study.tex) are outputs from the released workflow.

## What was implemented and exercised

| Capability | Status and acceptance evidence |
|---|---|
| Installation | Implemented. Clean Linux virtual environments installed the package and analysis extras. A separate Python 3.13 environment installed a regular wheel offline with PyYAML as its only application dependency. That CLI validated and executed an eight-run CPU design, verified a historical receipt and computed both means. The wheel contained all dashboard assets. |
| Design, preview and SDK | Implemented. Strict literal YAML and Python mappings share validation. Explicit combinations, deterministic Cartesian grids, counted/explicit seeds, guard limits and full dry-run previews are tested. The 4 × 4 × 2 × 20 configuration expands to 640 unique runs. Ordinary scripts can run unchanged. The SDK supplies scientific settings and records scalar/time-series metrics, metadata, owned artifacts and checkpoints. |
| Local execution | Implemented. Transactional persistent claims, guarded process launch, per-attempt logs, admission limits, cancellation, timeout, retry, checkpoint resume and interrupted-run reconciliation passed cross-process tests. Competing drainers and process deaths were exercised on Linux. Each completed run or failed attempt remains inspectable. |
| GPU allocation | Implemented for eligible full NVIDIA devices. Two real GPU-required runs on an RTX 3050 Laptop GPU with 4096 MiB and driver 580.105.08 received an exclusive UUID allocation, observed one CUDA device and round-tripped 64 bytes through device memory. Both succeeded without CPU fallback. Multi-device assignment, contention, shared slots, low memory and unavailable devices were tested with mocked inventory. |
| Framework integration | Implemented and exercised on CPU with actual NumPy 2.5.5, SciPy 1.18.1, JAX/jaxlib 0.12.1 and PyTorch 2.15.0+cpu. Each script produced the expected seeded dot product of 2189, recorded the empty GPU mask and passed output validation. Separate JAX and PyTorch reproductions also succeeded. Framework GPU kernels and distributed collectives remain unverified. [Framework evidence](docs/framework-verification.md) |
| Historical evidence and reproduction | Implemented for the recorded evidence. Config, seed, versions, local Git state when available, entrypoint digest, explicit source snapshots, execution settings, timing, exit code and files are recorded. Reproduction creates a new run with a parent link and reports differences. Full source and environment reconstruction are partial and depend on external inputs the researcher versions. The release demonstration had no project-local Git worktree, so its commit entry correctly says unavailable. |
| Analysis and reporting | Implemented. Seed-level means, sample variance/SD, standard errors, quantiles, t and seeded bootstrap intervals, paired/unpaired comparisons, effect sizes, sensitivity and convergence are available. Estimates include observation counts and an insufficient-data reason where applicable. CSV, JSON, Markdown, LaTeX and ten figure types with PNG/SVG/PDF export were exercised. Matplotlib figure manifests preserve data and settings. The tutorial LaTeX fragment compiled in a plain article without overfull boxes. |
| Monitoring | Implemented. Localhost read-only HTTP interface with explorer, filters, attempt details, live logs and curves, CPU/GPU monitoring, output inventory, explicitly selected seed summaries, and comparisons. HTTP tests used real sockets. A separate Chrome 140.0.7339.127 / Node 22.21.1 browser smoke test exercised real data, selection, charts, text escaping, artifacts and comparisons. |
| Remote and distributed execution | Intentionally excluded. The process execution interface provides a local backend. Automated SSH transport, Slurm, provider adapters and multi-host recovery have no operational implementation. A user can log in to a remote Linux machine and invoke the same CLI locally. |
| Hardware and failure limits | Partially verified. Physical multi-GPU scheduling, MIG, disk/power loss under hardware fault, hard memory isolation, hundred-thousand-run queues and bitwise numerical replay are unverified. Simulated ENOSPC, process termination and metadata corruption are covered separately. |

## Selected stack

Python 3.11–3.13, the standard library, PyYAML and SQLite form the execution core. SQLite serializes claims and lifecycle changes. Append-only metric streams and attempt-owned files avoid expensive database writes per metric. Numbered attempts, gated child execution and receipts address concrete failure modes. Optional NumPy, SciPy and Matplotlib provide numerical and publication tooling. A read-only local HTTP server serves packaged client assets. NVIDIA discovery uses the installed driver utility. Frameworks remain part of the research environment. The [tool evaluation](ARCHITECTURE.md) and [decision records](docs/decisions/001-local-storage.md) explain the alternatives and trade-offs.

## Verification results

| Environment | Result |
|---|---|
| Fedora Linux x86-64, CPython 3.11.14 | **152 passed** in 25.62 s |
| Same host, CPython 3.12.12 | **152 passed** in 28.36 s |
| Same host, clean CPython 3.13.7 environment | **152 passed** in 26.12 s |

Each row is a full run of the same suite. Loopback sockets, local subprocesses, SciPy comparisons, mocked GPU policies and native LaTeX compilation were enabled. The physical CUDA and browser exercises ran separately. Package versions and installation details are in the [compatibility record](docs/compatibility.md). CI is configured for the three interpreters. Verification in this delivery ran locally.

The final walkthrough produced the following actual results.

- The disk-area batch `c564d140cbfb4bfe9037229876e998ea` completed all eight runs. Four seeds at sample size 1,000 produced a mean of 3.14 and a requested 95% Student interval of [3.040713, 3.239287]. At 10,000 the corresponding values were 3.1374 and [3.125949, 3.148851]. The individual observations and full-precision outputs are linked above.
- Optimization batch `7a6405595c5c499a98635511660a13de` produced two 31-step objective trajectories, two registered endpoint artifacts and a PDF with the selected log scale.
- Run `16286fe7870b4382ab46e635fda81272` retained its failed first attempt and completed on its second after explicit resume from `progress.txt`. A separate reproduction of a successful disk-area run preserved its seed, recorded its new ID and reported its environment comparison.
- GPU batch `0c7a84503bc244748266da019d7c01fa` completed both repetitions on the physical workstation. The preserved local project has the attempt records, logs, metrics and allocation evidence under `.labkit`. Source distributions include portable CPU example exports. Running the walkthrough generates a fresh complete project history.

A restore rehearsal copied the quiescent 14-run demo project to a new directory, verified a historical receipt there, and reproduced its first disk-area run. The new child preserved the step-1,000 observation of 3.156 and its parent link.

## Measured performance

Measured on an AMD Ryzen 5 5600H workstation with 12 available logical CPUs and 15,747,160 kB total RAM, Linux 6.16.7, CPython 3.13.7, PyYAML 6.0.4. The benchmark used a temporary project on local storage. All trials, units and hardware details are in the [raw measurement record](benchmarks/reference.json).

| Operation | Median | Trials |
|---|---:|---:|
| Expand 1,000 fully resolved configurations in memory | 17.38 ms | 9 |
| Begin queue drain to first script timestamp | 148.89 ms | 5 |
| SDK log call, 10,000 scalar events per trial | 28.93 µs/event | 5 |
| Direct empty Python process, launch through exit | 13.10 ms | 5 |
| Submit and finish eight empty runs with four workers | 599.89 ms | 3 |
| List 29 queue records | 0.66 ms | 15 |
| Read an artifact inventory | 0.051 ms | 25 |
| Loopback HTTP overview, including client JSON decode | 1.95 ms | 7 |

Provenance collection, process isolation and durable state impose a noticeable startup cost for millisecond-scale experiments. Metric timings end before context close and final verification. The HTTP timing measures retrieval of the overview. The detailed monitor reads the selected stream to validate it, so long trajectories carry additional I/O cost. These measurements do not establish large-queue, sustained GPU or browser rendering performance.

## Audit and corrections

Separate authors owned configuration/API integration, scheduling, tracking and statistical computation. Cross-component reviewers wrote fault tests, owners corrected defects, and reviewers reran the original cases. The finding records include severity, conditions, expected and observed behavior, corrections and regression names.

| Area | Defects corrected |
|---|---|
| Configuration and scheduling | Legacy YAML silently changed common scientific values; inspection could diverge from frozen config; pending GPU reservations could exceed free memory. Replays exercised transaction rollback, concurrent schedulers and death of a live supervisor. [Core audit](docs/audit-core.md) |
| Scientific results and integrity | Rounding two large means separately erased a real contrast. Altered environment evidence, mismatched seed metadata and missing success receipts could be accepted. Finalization is now distinct from verification. Typed config and endpoint comparisons are stricter. [Scientific audit](docs/audit-science.md) |
| Reporting and operations | An export could combine a queued row with statistics computed after completion. A queue worker could omit a concurrent failing submission from its reported outcome. Exported LaTeX exceeded paper margins. Corrections were checked with real state changes, bounded work scopes, concurrent exports, compiled output and reruns. Storage tests injected partial writes and ENOSPC and checked receipt integrity after retry. [Reporting and storage audit](docs/audit-reporting.md) |

## Independent replay

From an extracted source tree on Linux:

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e '.[test,analysis]'
python -m pip check
python -m pytest -q
labkit validate examples/monte_carlo.yaml --preview
python examples/walkthrough.py
python benchmarks/run.py --output local-benchmark.json
```

With a local NVIDIA CUDA installation, `labkit run examples/gpu.yaml` requires one eligible GPU and exercises the driver. To exercise the browser, install Node 22+ and Chrome/Chromium, then run `LABKIT_PYTHON=.venv/bin/python node tests/browser/dashboard_smoke.mjs`. The output directory printed by the walkthrough contains the fresh run IDs, raw CSV, report, estimates and figure manifests. Use `labkit verify RUN_ID` for a full stored-output check.

## Remaining risks and recommended next steps

Use a local filesystem, one active host/PID namespace for each queue, and explicit input data versioning. Test a representative research workload and its checkpoint restart before committing long GPU jobs. Back up the entire quiescent project, and rehearse a restore into a new directory. Physical multi-GPU validation and larger historical-query benchmarks would extend the current evidence. Introduce a remote backend only when transfer integrity, reconnect behavior and resource cleanup can be verified end to end. Details are in [known limitations](KNOWN_LIMITATIONS.md).
