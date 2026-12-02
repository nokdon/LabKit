# Reconstructing an execution

Use `labkit inspect RUN_ID` for the frozen parameters, seed, resource request and attempt history. Each attempt starts with a fresh output directory under `.labkit/runs/RUN_ID/attempts/NUMBER/`. Exact command syntax is available through `labkit --help`.

| Evidence | What it establishes | What the researcher supplies |
|---|---|---|
| Resolved config and seed | Literal design for one repetition, independent of subsequent YAML edits | Meaning and validity of the design, explicit initialization of every RNG |
| Source SHA-256, Git commit and scoped status | Byte identity of the entrypoint and identity of a project-local Git revision when available | Archive that commit, additional imports and all inputs, or explicitly list source snapshots |
| Environment manifest | Launching Python version, interpreter path, visible installed distribution names/versions, Linux hardware, OS, effective selected environment variables, assigned GPUs | Rebuild compatible binaries, drivers, libraries, modules and numerical settings |
| Independent runs, states and selected analysis settings | Inputs for assessing statistical reproducibility under the chosen design | Justification of independence, sampling methodology and analysis |
| Output size, SHA-256 and completion checks | Evidence of output integrity at completion, subject to the integrity of the run store | Numerical tolerances and any claim of exact reproducibility |

## Records and replay

1. Inspect `config.json` in the run directory and `environment.json` in the selected attempt directory. The frozen config is also checked against the SQLite copy.
2. Recover the entrypoint and its imports from your own source history. Data, model weights, compiler flags, RNG states, system libraries and CUDA/cuDNN versions can matter. Register versioned manifests or explicit small artifacts when the experiment depends on them.
3. Rebuild a Python environment with the recorded versions, ideally from the project's own lock file or container recipe. The package inventory covers the launching interpreter. Research code may import different modules from its working directory, modify its environment at runtime or call executables independently.
4. Use `labkit reproduce RUN_ID` for a completed run. It creates a new run linked to the original and executes the original resolved config against the currently available source and environment. Compare the returned evidence or run `labkit compare OLD_ID NEW_ID`. A reported match applies to recorded fields. LabKit never checks out source, installs packages, or overrides scientific code during reproduction.
5. For a stopped run, `labkit retry RUN_ID` starts a fresh attempt of the same run with the recorded config and seed. `--resume CHECKPOINT` additionally supplies a checked checkpoint. Submitting the YAML again starts a separate batch with a fresh expansion and new identities.

Two runs can share a seed and environment manifest yet differ numerically because of concurrency, device kernels, framework implementations, external inputs or untracked state. Registered artifacts and selected metrics can be compared directly. A researcher decides whether any observed difference matters.

## Source and secret boundaries

Git collection is scoped to the explicit project root. A containing Git repository above the project is ignored. For a project-local worktree, the manifest records HEAD when available, a dirty flag and counts by porcelain status code. Status respects Git ignores, skips submodule contents, and excludes top-level LabKit storage and common local environment/cache directories. An unborn Git repository has a null commit. Git errors or an unavailable executable produce an explicit reason. Collection never records remote URLs or a full git diff.

The entrypoint is always hashed. To retain exact text for files you have reviewed, list UTF-8 Python files under `source_files` in the YAML. Paths are relative to the project root. The manifest contains those files' text and checksums, including uncommitted changes. Each selected file is limited to 1 MiB, with up to 64 names. Hidden components, symlinks and paths containing credential, secret, token or password are excluded. Review the content before opting in, since a filename cannot establish that its contents are public. Input files and unlisted source text remain under researcher control. A dirty flag alone cannot reconstruct uncommitted helpers. Source edits during an active run are outside the provenance guarantee.

Package inventory uses installed distribution metadata. It records versions without package index URLs, direct-install credentials or pip configuration. Selected inherited variables cover device visibility, JAX allocator settings and thread counts. LabKit does not dump the process environment. Values deliberately included in YAML, progress messages, metadata, logs, artifacts and selected source files become part of the stored record.

## Integrity and portability

The worker hashes registered output files and validates every measurement before marking a successful attempt. `verified.json` records the metric stream, ordered output inventory and JSON sidecar checksums. Historical reading can use `labkit.tracking.verify_outputs(attempt, config)` to check the complete attempt. `read_metrics(attempt, verified=True)` requires a valid receipt and checks the raw stream before yielding its first measurement, and `read_environment(attempt, verified=True)` checks the environment against its receipt. A failed or interrupted attempt may lack a receipt. It remains available for diagnosis and its registered checkpoints are checked individually before resumption.

Back up the complete project and its `.labkit` directory after draining workers and stopping dispatchers. Preserve `queue.sqlite3`, all run directories and any SQLite sidecars together. Live copies require a consistent database/filesystem snapshot. Retention and deletion are manual. If files are damaged, preserve a copy of the damaged store before restoring from a known-good backup. Digests detect accidental changes; a user with write access to the project can rewrite both data and receipts. Experimental code runs with your ordinary local permissions.

Use `labkit verify RUN_ID` for an explicit full recheck of a successful attempt. Select an earlier successful attempt with `--attempt NUMBER`. CSV and report commands also check the evidence they consume. Integrity verification is distinct from rerunning a scientific experiment.

From 0.1.1.dev0, successful receipts also cover stdout and stderr. Receipts and registered-output inventories identify the run, config, attempt number and corresponding SQLite launch record. Moving one attempt into another run or restoring it from an independently executed fork of the queue invalidates this binding. Keep the queue and attempt directories together. Hashing large completed logs takes time proportional to their size. Raw diagnostics from failed or interrupted runs can be incomplete.

Published 0.1.0 receipts lack this binding and log coverage. The corrected verifier reports that limitation. Inspect the old config, raw files and logs, keep the original store, and run `labkit reproduce RUN_ID` to obtain a separately identified execution. The command reports when comparison with the historical evidence is unavailable. A replay cannot retroactively authenticate the original findings. Historical checkpoint inventories also lack ownership evidence. The candidate refuses a managed resume from such a checkpoint.

Launch evidence includes the effective `JAX_ENABLE_X64` string. JSON null means the launcher observed this variable unset. Historical evidence without this key leaves launch precision unknown. For historical analyses involving JAX, establish precision independently before pooling. Changes made to JAX's configuration inside the entrypoint remain the researcher's responsibility to record.

The manifest also records `PYTHONHASHSEED`. An unset value permits Python to choose a new process hash salt. Specify a fixed integer in YAML if your algorithm depends on hash-based partitioning or iteration order.

## Remote evidence and archives

A remote batch has a client-selected identity, an ordered frozen design, deterministic child run IDs and a SHA-256 digest covering all selected files, seeds, LabKit version and protocol. The hidden remote catalog also records the backend, profile, pinned queue identity and provider linkage. The snapshot specifies input and dependency **bytes**. It cannot certify the contents of an external URL or that a preinstalled Python environment implements a dependency lock. Archive and inspect the actual captured runtime inventory. Explicit selection and credential screening reduce the transfer surface. Review the content of each selected file.

SSH attempts execute in independent working trees. Preserve scientific outputs with SDK artifact or checkpoint registration. Other scratch stays in the attempt's workspace on the execution host. A terminal import checks source snapshot, config, seed, original admission, attempt sequence and payload digests. Registered results and standard attempt evidence are preserved on the laptop. Selective checkpoint retrieval has a narrower scope and does not complete an import. A failed/interrupted attempt may contain useful registered data. Its transfer integrity and its scientific outcome are independent.

Back up the complete quiescent project, including the remote journal, queue, evidence and source blobs. Keep the financial authority at its original location for continued control of an owned rental. Restoring a subset can remove the evidence needed to establish the planned sample size. Batch-level statistics and export require the entire planned cohort. Remote re-execution and checkpoint restoration require a fresh authorized submission. The [remote tutorial](REMOTE_EXECUTION.md) covers the operator steps.
