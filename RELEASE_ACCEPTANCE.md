# LabKit 0.1.0 release acceptance

**NO-GO for using published 0.1.0 as the system of record for real research.** The release produced an incorrect paired estimate and bootstrap interval, accepted another seed's checkpoint, and certified two misfiled attempts. Ordinary successful exits and the original test suite did not reveal these errors. The evidence below applies to the published source at [7f10714](https://github.com/nokdon/LabKit/commit/7f10714da1d1a11acc1514f0714fb0e5cf0c2bff).

**Conditional GO for new studies on the corrected 0.1.1.dev0 candidate.** This decision covers trusted experiments on one Linux host with local storage, CPU execution and the single-device JAX CUDA configuration tested below. Use attempt-owned scratch for parallel runs, pin scientific inputs and precision settings, and assert actual device placement for GPU-only research. All confirmed high-severity software defects were fixed and independently rechecked. The candidate is a local development build.

**Existing studies need targeted review.** Keep a quiescent copy of the complete project. Check seed-to-output and checkpoint attribution against independent source records. Recompute affected estimates from attributable raw observations. Check precision settings, hash-based partitions and source snapshots before pooling. Where attribution or execution cannot be established, replay from versioned inputs and record the result as a new experiment. An upgrade cannot establish who produced historical bytes.

## What was audited

The audit started with a clean copy of the published revision and compared all 83 distributed repository files with the initial workspace. Python package files and browser assets in the original local wheel were checked against that revision. We installed the wheel and PyYAML into a new CPython 3.13 environment with system site-packages disabled. The original CLI was exercised from an unrelated temporary directory containing only the synthetic study. We separately ran the historical suite from the pinned source. Its 152 tests passed in 26.77 seconds. Prior reports supplied no acceptance evidence.

The host ran Fedora Linux 41, kernel 6.16.7, x86-64, a six-core AMD Ryzen 5 5600H and SQLite 3.46.1. Tests used local disk and disposable research directories. Separate reviewers worked on scientific calculations, process lifetime and JAX. The integrator tested evidence attribution, installation and the researcher workflow. Reviewers then replayed one another's changes with different inputs, subprocesses or restored stores.

A separate baseline run applied 26 new acceptance cases to that same published code. **22 failed and four passed in 16.74 seconds.** Several cases exercise the same underlying defect. Three additional cases specific to the candidate’s legacy-format and cache policies were deselected. The four passing control cases cover the crash commit boundary, multi-device allocation, attempt scratch, and the shared-working-directory experiment.

The original wheel used for installation had SHA-256 `5b08cbd9e5a6672059dfc3fbe81c2516db2fec710af974ac6bd9ed86f238f5f6`. The corrected wheel was built from the local candidate and carries version `0.1.1.dev0`. Its SHA-256 is `81bb9f6fde83945fc2c34f16e6456d04d75759ac7ab5e7a903e154aabeeea956`. These identify the specific local artifacts under test.

| Final candidate verification | Result |
|---|---|
| CPython 3.11.14, complete suite from source | 181 passed in 54.44 s |
| CPython 3.12.12, complete suite from source | 181 passed in 60.76 s |
| CPython 3.13.7, complete suite against a noneditable wheel from outside the checkout | 181 passed in 57.08 s |
| Clean 3.13 analysis environment | `pip check` passed. PyYAML 6.0.4, NumPy 2.5.5, SciPy 1.18.1, Matplotlib 3.11.2. All 17 installed Python and browser assets matched the candidate source byte-for-byte. |
| Seven real CPU runs through headless Chrome 140 | Passed against the installed wheel, including exact-integer rejection, run selection, paired comparison, selected statistics and resource monitoring. |

The 181-test runs included actual Linux process and loopback HTTP tests, numerical references and simulated device inventory. Physical JAX tests use a separate executable and environment. The full suite reported no skips on these three interpreters.

## First-use experiments and positive controls

- **An exact finite sum.** From an empty project we previewed, enqueued and drained four runs using two concurrent workers. The study measured Σ k(k+s) for k = 1…n. For n = 8 and seeds 3, 7 the results were 312 and 456, mean 384 and sample variance 10,368. For n = 16 they were 1,904 and 2,448, mean 2,176 and variance 147,968. All four matched the integer power-sum identity. A linked replay matched its parent. Preview created no store. The installed original took approximately 1.25 seconds for the preview-through-replay workflow after installation. Candidate CSV and LaTeX exports preserved the endpoints, and the LaTeX contained the requested means. The candidate SVG manifest identified all four runs and matched a fresh SHA-256 of the figure. [Seed attribution regression](tests/acceptance/test_evidence_acceptance.py)
- **Independent quadrature.** Seven real CPU runs evaluated midpoint quadrature for x² on [0,1] with n = 2, 4, …, 128. Each endpoint and their mean matched the rational oracle 1/3 − 1/(12n²) on both versions. Seeds index deterministic test inputs in this fixture. It tests computation and makes no inference about sampling coverage. [Quadrature and bootstrap](tests/acceptance/test_numerical_acceptance.py)
- **Crash at the commit boundary.** A real supervisor exited with code 87 immediately after publishing a receipt and before committing its terminal state. Two recoverers competed. Exactly one changed the run to INTERRUPTED. Explicit retry produced a new successful attempt with the correct result 49 and preserved the original receipt bytes. Both versions passed. [Crash fixture](tests/acceptance/test_runtime_acceptance.py)
- **Concurrent allocation.** Two independent batches held one simulated GPU each. Real child processes took exclusive file locks on the assigned IDs. A third, two-device request acquired neither while blocked, then acquired both after release. Discovery alone was mocked. A separate three-seed run wrote the same attempt-relative filename concurrently and retained 14, 21 and 35. [Allocation and isolation fixtures](tests/acceptance/test_runtime_acceptance.py)
- **Working directory boundary.** We synchronized two real scripts so that both wrote `work.dat` before either collected the final value. In their shared configured working directory both saw seed 7. In their respective attempt directories they saw 3 and 7. Both versions behaved this way. In existing projects, direct intermediate files, caches and relative outputs to `Experiment.attempt_dir` or `LABKIT_ATTEMPT_DIR` before parallelizing. [Reproducible control](tests/acceptance/test_independent_controls.py)
- **External input drift.** From a disposable project without Git, a script summed the squares of integers read from `inputs.txt`. After the first run, change `3 4` to `5 12` and reproduce. Both versions showed 25 → 169 alongside empty configuration and environment differences. This demonstrates the limit of a manifest match even with an unchanged entrypoint. Version the data or explicitly register an input manifest for studies that depend on it.

## Confirmed defects and disposition

High severity means an ordinary successful operation could silently change a research result, its attribution, or the execution being certified. Medium severity identifies a narrower but reproducible error or an operational ambiguity. Every high-severity software finding below has a correction and an executable regression. The hardware policy observation is a tested configuration boundary.

### Scientific computation

The test module includes actual input values, methods and fixed seeds. Exact integer or rational references were computed independently of LabKit. [Scientific regression cases](tests/acceptance/test_numerical_acceptance.py)

| ID and severity | Procedure and expected result | Observed on 0.1.0 | Correction and verification |
|---|---|---|---|
| N1 · High | Bootstrap the mean of [−10¹⁶, 10¹⁶, 10¹⁶, 10¹⁶, 10¹⁶, 10¹⁶, 1], PCG64 seed 7331, 9,999 resamples, 95% percentile interval. Sort exact totals computed by counts. | Lower endpoint 0. Both order statistics bracketing the lower percentile equal 1/7 after division. Upper endpoint 10¹⁶ was correct. | Sum each resample using exact integer numerators, then divide. The CLI returns [1/7, 10¹⁶] rounded to binary64. |
| N2 · High | Pair [10¹⁶, −10¹⁶] with [1, 1] by seed. The mean paired difference is −1. | Returned 0. Early rounding erased both small terms. | Keep paired differences as exact dyadic rationals until evaluating the estimator. Independent four-pair test returned −2, formerly 0. |
| N3 · High | Ask whether observation 2⁵³ reaches integer threshold 2⁵³+1. | Reported a threshold crossing below the target. | Reject integer analysis inputs that lose precision in binary64 conversion. Raw stored integers remain available. |
| N4 · Medium | Request the linear quantile of [−10¹⁶, 10¹⁶] at the next binary64 number above 0.5. | Returned 2. Exact interpolation of the supplied numbers rounds to 2.220446049250313. | Compute the rank and interpolation weights before rounding the result. |
| N5 · Medium | Export two trajectory points at consecutive integer steps 2⁵³ and 2⁵³+1. | SVG placed both at x = 270.451563, giving the appearance of a vertical change at one step. | Refuse an export that cannot represent the exact integer coordinate. The verified raw data retains both steps. |
| N6 · Medium | Set u to the smallest positive binary64 value. Compare [0,u] with [0,0]. Paired and pooled effects are 1/√2 and 1. The 95% interval with one degree of freedom rounds to [−6u,7u]. | Both effects were 0. Interval endpoints were [−13u,13u]. | Normalize small magnitudes by a power of two for standardization and interval evaluation. Positive dispersion below representable range has an explicit unavailable reason. Both designs passed the independent t-reference case. |

A second numerical oracle used 2,049 draws, five different PCG64 seeds and four confidence levels. It computed the order statistics of integer totals and interpolated them as fractions. Five of forty published endpoints differed by more than one ULP from the oracle. All forty corrected endpoints matched exactly for these inputs. Another reviewer used a different 5,432-resample calculation and rescaled effect-size fixtures. Exact arithmetic has a measured cost. For 256 observations and 5,000 resamples the median of three local calls rose from 7.45 ms to 50.72 ms. This measurement is for bootstrap analysis on this host. [Cross-review oracle](tests/acceptance/test_independent_controls.py)

### Execution and provenance

| ID and severity | Reproduction and expected behavior | Observed on 0.1.0 | Correction and independent check |
|---|---|---|---|
| E1 · High | Restore two complete successful attempt directories into each other's seed slots. Also swap failed attempts containing identically named per-seed checkpoints. Verification, aggregation and resume must detect the mismatch. | Both verifies succeeded. The mean stayed unchanged while the seed labels for 1,904 and 2,448 reversed. Retry could consume the other seed's checkpoint. | Bind successful receipts and registered-output inventories to run ID, attempt number, frozen config and durable admission. Whole-project moves still verify. A second reviewer forked a queued backup, ran the same ID/attempt independently to obtain 121 and 144, and substituted one result. That defeated the first path-only fix. The final admission binding rejected it. [Restore and checkpoint tests](tests/acceptance/test_evidence_acceptance.py) |
| E2 · High | Run a plain Python script that prints Σ k² for k = 1…16. Remove its only output or replace `1496` with same-length `1497`. | Both altered successful attempts still verified. | Seal stdout and stderr. Recheck successful logs before serving them to the CLI or dashboard. Tests cover deletion, replacement and both readers. Independently produced 0.1.0 historical receipts remain preserved, with explicitly unavailable verified comparisons. [Console and historical evidence](tests/acceptance/test_evidence_acceptance.py) |
| E3 · High | Exit with a living subprocess in a different process group in the same attempt session. Repeat after loss of the supervisor, then cancel a fresh nested helper with a SIGTERM flush handler. | A surviving helper could outlive a reported success and reservation release. Cancellation did not deliver the graceful stop to that helper. | Identify the entire recorded POSIX session and signal its members using PID file descriptors, retaining the reservation on uncertain ownership. The helper terminated, its graceful marker was written during cancellation, and a separate session was untouched. [Runtime tests](tests/acceptance/test_runtime_acceptance.py) · [Independent cancellation replay](tests/acceptance/test_researcher_runtime_replay.py) |
| E4 · High | Compile a timestamp-based Python cache. Edit an explicitly snapshotted helper from gain 2 to 3 while preserving file size and modification time. Reproduce the run. | Snapshot recorded gain 3. Execution returned 12 instead of 18. | Use a fresh cache prefix for each attempt with selected source snapshots, including its Python subprocesses. Conflicting explicit cache paths fail validation. A separately authored squared-gain subprocess returned 81 on the original and linked replay under the candidate, previously 36 despite a snapshot showing gain 9. [Source replay](tests/acceptance/test_researcher_runtime_replay.py) |
| E5 · High | Add a project Python startup hook that records each interpreter PID inside its attempt. Launch one entrypoint. | The same PID registered twice. Researcher initialization ran inside the internal launch gate before its durable release as well as in the actual experiment. | Start the internal gate with Python isolated and site initialization disabled. Normal researcher initialization runs once per payload interpreter. Both single and nested interpreter tests passed. [Startup and nested replay](tests/acceptance/test_runtime_acceptance.py) |
| E6 · High | Run actual JAX on CPU with inherited x64 enabled, then reproduce with it disabled. Compute the gap between 2²⁴+1 and 2²⁴ in the default floating type. Drain two seeds of one batch under different settings. | Results were 1 and 0, with empty environment differences. Mixed-precision results pooled to 0.5. | Record the launch value of `JAX_ENABLE_X64`, including observed absence. Compare exposes the change and pooling errors out. Real JAX replay and a dependency-light automated regression exercised both paths. [Precision tests](tests/acceptance/test_precision_provenance.py) |
| E7 · High | Compute `hash("holdout-A") % 997` with inherited `PYTHONHASHSEED=13`, then reproduce with 41. | On the tested interpreter the partition changed from 440 to 726 with an empty environment diff. | Capture the effective setting, including observed absence. CLI comparison now reports both values. An unset/random hash seed still cannot reconstruct the sampled salt. [Hash partition replay](tests/acceptance/test_evidence_acceptance.py) |

The v2 receipt checks detect accidental damage or mixed backups in a trusted, intact queue. They provide no signature against a party able to rewrite both the database and evidence. Raw diagnostics from failed runs may be incomplete. The candidate refuses verified use of v1 receipts and refuses resume from v1 checkpoint inventories without attributable ownership. A linked reproduction from the preserved historical configuration creates a fresh v2 run. The old bytes remain accessible. Independent review exercised this migration with a store generated by the actual 0.1.0 wheel. [Reproduction and historical storage](REPRODUCIBILITY.md)

### Research interface

**U1 · Low, corrected.** In headless Chrome 140, turn off live refresh, open a run with step 2⁵³+1 and then select a valid run. The released UI restored the valid curve while displaying the previous run's red precision error. The candidate clears the stale warning when selecting another run or attempt. The seven-run browser test failed at this assertion against the published code and passed on corrected code. Delaying the actual requests in both reply orders preserved the current selection and message. The underlying data guard worked on both releases. A step or metric of 2⁵³−1 arrived exactly. Oversized values returned an explicit HTTP 400, the previous curve disappeared and raw JSONL retained the exact integer. [Browser test](tests/browser/dashboard_smoke.mjs)

## GPU placement and hardware coverage

Both installed versions passed a separate physical reservation test on the 4,096 MiB NVIDIA GeForce RTX 3050 Laptop GPU, compute capability 8.6, driver 580.105.08. Two independent CLI drainers each requested one exclusive device with CPU fallback disabled. While the first child held its GPU and its independent nonblocking file lock, the second run stayed queued with zero attempts. After release both ran on the same recorded UUID and returned the expected squared seeds, 121 and 169. This check exercised scheduling and device visibility. The JAX program separately tests kernel placement.

**Real JAX CUDA passed on the original and the corrected wheel.** The isolated GPU environment used JAX, jaxlib, CUDA 13 plugin and PJRT 0.12.1, NVIDIA CUDA runtime 13.5.37 and cuDNN 9.29.0.40. The probe JIT-compiled the energy Σ(k+s)² and its derivative with respect to s for a seeded permutation of k = 0…256. It blocked for completion, checked the dtype and array device, and queried the NVIDIA driver for the tuple of assigned device UUID and running experiment PID. All six GPU processes matched. Both empty-mask CPU controls returned the correct CPU result. The CUDA plugin emitted an initialization diagnostic when it encountered the empty mask in the corrected CPU control. A second reviewer independently opened both stores, recalculated all eight results using integer sums and ran the respective wheel's verifier on every run.

| Study | Energy | Derivative | Original 0.1.0 run | Corrected 0.1.1.dev0 run |
|---|---:|---:|---|---|
| GPU, seed 17 | 6,817,953 | 74,530 | `825a4f5a263c4d02bcb972af4587db61` | `2dd0ed90aadd4aae840e711d7af1e55b` |
| GPU, seed 31 | 7,911,745 | 81,726 | `e4c38879db454204a27ba8c81e3b1e19` | `a9318200ed1b40ca92286521f39c98c6` |
| Linked GPU replay, seed 17 | 6,817,953 | 74,530 | `79f433e0393d4ee7b0a1bfe3399875a4` | `e576c5c763e347c4991434e4dcbfa4e8` |
| CPU control, seed 17 | 6,817,953 | 74,530 | `9edd22cf1a2f4b3abeb8f91caf98f550` | `df67d947e5e14e5982b32566c198c918` |

The permutation SHA-256 for seed 17 was `d4afb199a354bda90c79b6fabbf0290e39f42634cffaf3b02b32d2fc9a04531e` across the original, replay and CPU controls. Seed 31 produced `d027f88603a43565882d90b54c97688a7a118b1f21cf580423c1089c3cd67391`. This checks the actual seeded input order as well as an order-invariant integral-valued sum. It establishes compatibility for this computation on this stack.

**H1 · Medium, operational boundary.** A real GPU allocation with `gpus: 1` and `allow_cpu_fallback: false` succeeded under a CPU-only JAX installation. The JAX expression computed 121 on CPU. The UUID in the reservation described admission accurately, but could not establish where the framework executed the kernel. Repeating the run with `JAX_PLATFORMS: cuda` failed as expected. For a GPU-only experiment, require that platform, choose precision explicitly, wait for the JIT result and assert its actual device. This keeps placement under researcher control. [GPU execution guidance](GPU_EXECUTION.md) · [Physical audit program](tests/acceptance/jax_hardware.py)

To reproduce H1 on a workstation with an NVIDIA GPU and a CPU-only JAX wheel, use the following entrypoint with that resource request. Record the first run without a platform override and then repeat with `env: {JAX_PLATFORMS: cuda}`. To reproduce E6 in a CPU study, use the same gap metric with `JAX_ENABLE_X64=true labkit run study.yaml` followed by `JAX_ENABLE_X64=false labkit reproduce RUN_ID`. A separate reviewer repeated this precision experiment using real JAX 0.12.1 against both published source and the final installed candidate.

```python
import jax
import jax.numpy as jnp
from labkit import Experiment

with Experiment.from_environment() as exp:
    square = jax.jit(lambda x: x * x)(jnp.array(11)).block_until_ready()
    pair = jnp.array([2**24 + 1, 2**24], dtype=float)
    exp.log(metrics={"square": int(square), "gap": float(pair[0] - pair[1])})
    exp.set_metadata({"actual_platform": square.device.platform})
```

## Complexity and operating limits

The published runtime comprised 4,647 lines in 14 Python modules. A clean core install pulled in one runtime dependency, PyYAML. SQLite and the local supervisor were sufficient to run the studies, recover a crashed worker and arbitrate simultaneous claims. The gated child launch has a concrete job at the failure boundary we exercised. The broad reporting and plotting modules are separable from the execution path. These experiments gave no reason to introduce services, rewrite working components or add another backend.

Admission limits are project-local. Shared working directories, external datasets, unselected imports and intentionally detached process sessions remain under researcher control. Pin inputs and framework settings, use attempt-owned scratch, and maintain quiescent backups. Finite statistical accuracy tests cannot guarantee inference validity, independence or bitwise reproduction. Full-log verification incurs IO proportional to log size. Physical power loss, simultaneous use of multiple physical GPUs, PyTorch CUDA execution, other GPU models and drivers, malicious modification and cluster schedulers were outside this acceptance run.

## Independent rerun

Use a disposable local Linux project. From the corrected repository, the following commands build an isolated, noneditable installation and test the installed module. The full suite includes ephemeral loopback HTTP listeners. The statistical and figure tests need the analysis extra. The default automated suite runs without JAX or a physical GPU.

```sh
ROOT=$(pwd -P)
AUDIT=$(mktemp -d)
python3 -m venv "$AUDIT/env"
"$AUDIT/env/bin/python" -m pip install "$ROOT[analysis,test]"
"$AUDIT/env/bin/python" -m pip check
cd "$AUDIT"
env -u PYTHONPATH OPENBLAS_NUM_THREADS=1 MPLCONFIGDIR="$AUDIT/mpl" \
  "$AUDIT/env/bin/python" -m pytest -q -c /dev/null "$ROOT/tests"
```

For baseline replay, check out the pinned commit in a second directory and install it in a second isolated environment with the analysis and test extras. From a temporary working directory run that environment's Python with `-m pytest -q -c /dev/null /absolute/path/to/corrected/tests/acceptance`. For a minimal demonstration select `test_evidence_acceptance.py::test_first_experiment_and_restore_ownership` or `test_numerical_acceptance.py::test_coefficient_of_paired_contrast_preserves_small_terms`. The assertions specify the correct behavior and should fail against 0.1.0. Several other tests explicitly check candidate-only receipt and cache policies. The published suite itself runs from the pinned tree with `python -m pytest -q`.

For the opt-in physical test, install the locally appropriate CUDA-enabled JAX in a separate environment containing the LabKit artifact under review. Run `python tests/acceptance/jax_hardware.py --project /path/to/empty/directory` with local NVIDIA device access. It retains the study, compares exact energy and derivative values, verifies the receipt, queries NVIDIA's process inventory, and checks both replay and CPU visibility. Only the test process and the experiment's own assignment are used. [JAX installation](https://docs.jax.dev/en/latest/installation.html)
