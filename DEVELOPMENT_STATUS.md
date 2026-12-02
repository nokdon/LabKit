# Development status

## 0.2.0 final release candidate

Feature freeze. The installed 0.2.0 wheel passed all 266 regressions with zero skips on each of CPython 3.11.14, 3.12.12 and 3.13.7. The physical single-GPU probe and authenticated loopback SSH reproduced the exact values for both seeds. The tested Linux workflow is ready for local use and SSH after host qualification. Vast.ai and Modal remain experimental for paid work. Actual provider acceptance awaits a specific authorized resource and budget. The rollout, evidence and publication gate are in [final release acceptance](RELEASE_FINAL.md).

## 0.2 remote compute development · 2026-12-02

Branch `develop/0.2-remote-compute` starts at `9097b36`. The unmodified suite passed all 181 tests in 46.16 seconds. The [baseline GitHub Actions run](https://github.com/nokdon/LabKit/actions/runs/46974492315) succeeded. Development uses an independent laptop-side journal, one remote queue per host resource domain, verified content-addressed snapshots and import of individual terminal records into the existing scientific store. A separate financial ledger governs owned Vast rentals.

The branch delivers the SSH controller and host queue, immutable snapshots, per-attempt workspaces, archival imports, Vast provisioning with explicit financial authority, an experimental Modal Sandbox runner, read-only remote monitoring and scoped provider charge observations. The live-loopback scientific experiment matched local analytical results. Physical JAX and PyTorch passed the two-seed GPU probe on one RTX 3050. A separate PyTorch allocator failure preserved its failed attempt and checkpoint across explicit restoration. Multiprocess tests covered two simulated devices.

The independent audit corrected incomplete-cohort analysis, copied spending-authority reuse, uncertain cancellation, stale Sandbox attribution, mutable imported history, per-run lock contention and unquoted credential-bearing settings. The wheel built from `930e85a` has the final runtime. The later test at `142a802` distinguishes two sibling runs' last observed connections. Detailed verification commands, corrections and backend decisions are in [release acceptance](RELEASE_ACCEPTANCE_0.2.md).

The final installed-wheel matrix passed all 266 tests with zero skips on each of CPython 3.11.14, 3.12.12 and 3.13.7. Independent clean installation, headless Chrome, offline Modal SDK and physical CUDA checks also passed. Local and host-qualified SSH use received GO decisions. Both paid providers require real-provider acceptance before production use.

Remaining qualification requires an independently operated SSH host, two physical GPUs and separately authorized real-provider smoke tests, including actual billing and cleanup. The candidate retains version 0.2.0.dev0. The stable tag and paid-provider acceptance remain open. The 0.1 milestones below are historical.

## Independent release acceptance · 2026-12-02

Published 0.1.0 received a NO-GO for real research. The local 0.1.1.dev0 candidate corrects confirmed numerical, process-lifetime and evidence-attribution defects. The findings, reproduction instructions, independent rechecks, and hardware-specific decision are in [RELEASE_ACCEPTANCE.md](RELEASE_ACCEPTANCE.md). The implementation milestones below are historical.

## Initial decisions

Greenfield Linux package. The project root is explicit and all execution data lives under its .labkit directory. An enclosing Git repository unrelated to this directory must never be scanned. Remote execution and external services are out of scope for this release.

The principal integrator owns configuration, packaging, CLI, examples, integration, and acceptance testing. Separate contributors own the execution engine and resource allocation, provenance and SDK, and statistical computation. Contracts precede implementation and ownership is by file.

## Contracts

- A resolved run is a JSON object with one parameter combination and one integer seed. Paths are relative to the project or working directory. Expansion order is fixed.
- One submission creates one batch. SQLite owns lifecycle state. A run owns an immutable config.json and numbered attempts. Each attempt owns environment.json, stdout.log, stderr.log, metrics.jsonl and registered files.
- Worker processes receive LABKIT_CONFIG, LABKIT_RUN_ID, LABKIT_ATTEMPT_DIR and LABKIT_RESOURCES. An explicit resume supplies LABKIT_RESUME.
- Statistical analysis uses one researcher-selected observation per independent run. Missing outcomes and incomplete groups are reported. Group inclusion and methods are explicit.

## Progress

- Upstream investigation and technology selection completed. Architecture details in ARCHITECTURE.md and docs/decisions.
- P0 implementation underway. No test or hardware claims yet.
- Next gates: complete CPU workflow and fault tests, researcher-facing reports/dashboard, benchmark, adversarial audit, independent recheck, final report.

## Core verification gate

The first integrated suite passed 93 CPU, simulation, reference and fault tests. The eight-run disk area demo completed. Two GPU-required runs on a physical RTX 3050 Laptop GPU verified single-device visibility and a CUDA memory write/read. The independent audit identified and corrected YAML numeric resolution, queue configuration consistency and outstanding GPU memory reservation accounting. P1 visualization, reporting and loopback monitoring are in progress. Follow-up audit is checking environment receipts and numerical conditioning.

## Release state

P0 and P1 delivered and verified on a local Linux workstation. The final implementation includes the dashboard, scientific figures, comparisons and reports, queue recovery, benchmark driver, example exports, CI configuration and independent audit regressions. Supported CPython 3.11.14, 3.12.12 and 3.13.7 environments each passed the 152-test suite. Physical NVIDIA and headless browser checks ran independently. A minimal offline wheel installation completed the CPU study. No known failing release tests remain.

Observable fixes include YAML 1.2 numeric parsing, conservative GPU reservations, scoped queue admission, checksummed metadata, explicit rejection of lost receipts, stable large-baseline contrasts and race-safe report publication. See docs/audit-core.md, docs/audit-science.md and docs/audit-reporting.md for replay procedures.

Remaining work is optional or environment-specific: cross-project/multi-host reservations, remote backends, physical multi-GPU coverage, larger stress tests and data/source environment reconstruction beyond explicit capture. The implementation and limits are summarized in FINAL_REPORT.md. Release artifacts and aggregate measurements use synthetic demonstration data.

Independent real-framework CPU smoke tests completed for NumPy, SciPy, JAX and PyTorch. The two tensor frameworks also completed linked reproductions. Framework versions and exact run evidence appear in docs/framework-verification.md. Framework GPU kernels remain unverified. The local device-level CUDA path was physically exercised on the RTX 3050.
