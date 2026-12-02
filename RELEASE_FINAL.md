# LabKit 0.2.0 final release acceptance

The 0.2.0 candidate is suitable for the documented local Linux workflow and for SSH after host qualification. Vast.ai and Modal remain experimental for paid work. This release freezes the existing feature set.

| Backend | Decision | Qualification |
|---|---|---|
| Local Linux | **GO** | Clean package install, CPU and physical single-GPU computation, verified historical evidence, statistics and exports. |
| SSH on existing Linux | **GO after host qualification** | Real OpenSSH on loopback with pinned keys; real CPU and CUDA work persisted over client and listener shutdown. Qualify the actual server's key, environment, queue filesystem and placement. |
| Vast.ai | **NO-GO for production paid execution** | Local quote and authorization tests passed. A real OpenSSH endpoint worked with a simulated Vast response. Live account, rates, GPU, metering and cleanup are awaiting authorized access. |
| Modal Sandbox | **NO-GO for production paid execution** | Local staging and a pinned SDK exercise passed. Simulated Sandboxes and Volume publication covered durable import. Real image/runtime, GPU, compute termination and storage charges still require provider acceptance. |
| Other providers and Slurm | **Unsupported** | Existing local and remote workflows cover the release. |

## Baseline and compatibility

The starting branch was `develop/0.2-remote-compute` at `d078ca0`. All three GitHub Actions jobs passed, including their OpenSSH setup, pytest and CPU examples. The installed development wheel independently passed **266 tests in 135.66 s** on Python 3.13.7 with zero skips. Earlier findings and regression procedures remain in the acceptance records. [Baseline GitHub Actions](https://github.com/nokdon/LabKit/actions/runs/46983786315) · [0.1 audit](RELEASE_ACCEPTANCE.md) · [0.2 development audit](RELEASE_ACCEPTANCE_0.2.md)

The installed 0.2.0 wheel read an actual 0.1.0 project, refused its unbound legacy receipt with the expected diagnostic, and ran a separately linked reproduction. The wheel also verified a completed development-build SSH import offline. Finish and sync outstanding development batches with their original builds. Install the same stable wheel on the client and host for new remote work. [Reproducibility](REPRODUCIBILITY.md) · [SSH upgrade procedure](REMOTE_EXECUTION.md#retention-and-recovery-limits)

## Final installed-package regression matrix

| CPython | Passed | Failed | Skipped | Elapsed |
|---|---:|---:|---:|---:|
| 3.11.14 | 266 | 0 | 0 | 352.76 s |
| 3.12.12 | 266 | 0 | 0 | 395.28 s |
| 3.13.7 | 266 | 0 | 0 | 384.53 s |

The suite ran against the non-editable 0.2.0 wheel from outside the source directory. The SSH tests used the same wheel in a separate minimal host environment with real OpenSSH. The complete suite includes the previous scientific and provenance regressions, file corruption, simulated multi-GPU scheduling, and provider financial safety. `pip check` passed. The tested wheel SHA-256 is `bc7c89227783a147863bae640cf743af559ad9d763d27cc06cc46dfaa64fbb8c`.

The hosted `v0.2.0` tag resolves to `6a31d6f213832317d7b97d71d2087dbb0a9ba291`. The GitHub Actions run triggered by that tag passed on Python 3.11, 3.12 and 3.13, including the full pytest suite and the CPU example. A development branch push also passed all three jobs on the same commit. [Tagged CI run](https://github.com/nokdon/LabKit/actions/runs/46988520777) · [Development branch CI run](https://github.com/nokdon/LabKit/actions/runs/46988094969)

## Analytical study

The calculation is `F(s) = Σ(k+s)²` for `k = 1…16`. Independently, the integer sums are `Σk² = 1496` and `Σk = 136`. Thus `F(s) = 1496 + 272s + 16s²`, giving **2456** for seed **3** and **6424** for seed **11**. The batch mean is **4440**. The entrypoint computes the sum in PyTorch and checks tensor placement, dtype and assigned device identity. It logs the seed and result and publishes the registered `result.json` artifact and `state.json` checkpoint. Use this same source when qualifying any backend. [Entrypoint](examples/acceptance_gpu.py) · [Study](examples/acceptance_gpu.yaml) · [Acceptance harness](tests/remote/final_analytical.py)

The installed wheel completed all eight runs with PyTorch 2.9.1+cu128 on CPython 3.13.7. The physical device was one NVIDIA GeForce RTX 3050 Laptop GPU with 4096 MiB and driver 580.105.08. All CUDA runs verified the assigned UUID against PyTorch's device properties. Both SSH cohorts finished with the client disconnected and listener stopped. They verified after reconnection, full import and teardown of the disposable host. An independent standard-library reader checked the original SQL attempts, entrypoint and file hashes, seeds, device records, receipt and import bindings. The CLI and dashboard read the imported observations, each cohort had the expected mean, and CSV export retained all source run IDs.

| Execution | Device | Seed 3 run ID | Seed 11 run ID |
|---|---|---|---|
| Local | `cpu` | `48527049244f4249b4a02b111a80461f` | `6cebed77b3a243e8b35ad6718bbfefaa` |
| Local | `cuda:0` | `652f2008f0b643c69366c2bd069d8d11` | `96da23e493de4f6e96419bacd6c56aa4` |
| Loopback SSH | `cpu` | `fb35140a079750f8a6b821d87361af47` | `94524cf8fdfb575aac5f7a1ff658c8d4` |
| Loopback SSH | `cuda:0` | `8a89b37437be58068bc308fd04e0870d` | `104814929d985b93a8bb443936bdc545` |

A follow-up physical CUDA batch used remote recovery, read both remote logs, retrieved just the checkpoints first, then synced each run twice. The original attempts stayed identical on both imports. The run IDs were `32ebd7101f4452f282f987b5cf795349` and `5e334d4867565718bfe4f40fd7804ac4`.

Run the probe with the tested wheel installed in an environment that already has CUDA-enabled PyTorch. The harness creates a disposable real OpenSSH listener on loopback. It supports `--device cpu` on a CPU-only workstation.

```sh
python tests/remote/final_analytical.py --project /tmp/labkit-020-acceptance
```

### Confirmed defect

**High for the qualification probe.** With 16 terms and seed `2147483648`, the initial PyTorch probe published a successful `584115553752` after integer overflow. An independent exact calculation gives `73786976878953760216`, above the signed 64-bit bound. The correction validates the exact result's range before calculating the tensor and compares the tensor result against exact integer arithmetic before logging. The opt-in regression changes the seed to the overflowing value and requires a failed run, the overflow diagnostic and zero published observations or registered outputs. The defect was confined to the new probe’s tensor calculation. [Corrected probe](examples/acceptance_gpu.py) · [Regression](tests/remote/final_analytical.py)

## Researcher onboarding

A fresh Python 3.13 environment installed the wheel with PyYAML as its only runtime dependency. A thin SDK entrypoint wrapped an independently defined Python calculation in an otherwise empty research project. Preview preserved the YAML parameters and both seeds. Both receipts verified, the CLI compared the runs, and CSV export retained the observations and their run IDs. The mean was 4440. A separate headless Chrome run against the installed package passed the read-only dashboard checks for run history, artifacts, individual and paired statistics, resource state, fixture-based provider accounting and large-integer diagnostics. [First-use guide](START_HERE.md) · [Browser check](tests/browser/dashboard_smoke.mjs)

## Paid acceptance and cleanup

Actual provider charges from this acceptance were **USD 0**. No real provider resource was acquired, uploaded to or mutated. There are no acceptance resource IDs to clean up. Cleanup behavior was tested with isolated fixtures.

- **Vast.ai.** The current process had no scoped `VAST_API_KEY`. The filtered read-only offer command stopped before sending a request. Live authentication, offer ranking, price estimation, inventory and cleanup could therefore not be observed. The isolated suite passed 23 provider and financial peer regressions and one additional Vast routing test combining real loopback SSH and a provider fixture. These exercises covered single-use admission, scope mismatch, stale pricing, failed and ambiguous cleanup, and refusal to destroy while registered outputs were unsynced. [Read-only quote procedure](VAST_AI.md) · [Financial controls](COST_CONTROLS.md)
- **Modal.** No authorized workspace, App, immutable Image or Volume v2 was supplied for this checkout, and no explicit credential binding was available. The read-only CLI preview remained `PLANNED` with no Sandbox ID. The 24 focused provider, attribution, transfer, billing and cleanup cases passed offline. The installed Modal 1.7.0 SDK exercised both existing-image outcomes against an in-memory RPC stub. [Sandbox procedure](SERVERLESS.md)

For future authorized smoke tests propose **USD 5 combined**, one GPU at a time, and an initial maximum of 900 seconds for each provider including startup, transfer and collection. First get actual account rates and choose the least expensive suitable device with the required CUDA runtime. Obtain the exact resource ID, quote and authorization before any billable operation. Allocate up to USD 2.50 per backend including compute, storage and transfer, subject to a reviewed account quote. Extend neither time nor price limits without separate approval. Reuse an existing compatible Modal image and Volume when authorized. A new image build or storage allocation requires its own cost lines and explicit approval. Current hourly rates and estimates remain unknown.

For a dedicated Vast instance, keep the independent provider console open, collect and verify both runs, destroy the owned contract with confirmation and verify inventory and billing, including any remaining storage. For Modal, confirm the Sandbox terminated, collect and verify both runs from Volume v2, then record retained storage or separately approve its removal. Compare reported usage and final billing independently. Preserve an unknown operation and reconcile the same resource ID before considering any retry. The local authorization estimate does not cap provider billing.

## Release preparation

The release commit entered `main` by fast-forward from `develop/0.2-remote-compute`. This report records the hosted CI result in a documentation follow-up on `main`. Feature work is frozen. Vast.ai and Modal remain experimental until real-provider acceptance is completed.

Install from the source archive with `python -m pip install '.[analysis]'` or install the 0.2.0 wheel in an isolated Linux Python environment. Run the existing CPU example first. Use the same wheel on both ends for SSH. [Start here](START_HERE.md) · [Release notes](RELEASE_NOTES_0.2.0.md) · [Known limits](KNOWN_LIMITATIONS.md)
