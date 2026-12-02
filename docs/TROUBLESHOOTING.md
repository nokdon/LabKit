# Troubleshooting

| Symptom | Inspect and recover |
|---|---|
| Configuration validates but submission exceeds the limit | Inspect the product and seed count with validate. Pass a deliberate limit with --max-runs. Use combinations to express a constrained design. |
| Uninitialized project or an unknown ID | Check the current directory, --project and the batch/run ID. Use init to create storage or status to locate existing runs. Avoid initializing a different project to recover old records. |
| Run failed with a Python import error | Read logs RUN_ID --stream stderr. Install the research dependency into the Python environment that invokes LabKit. Compare environment.json and working_dir. |
| Exit code zero yet run failed | Inspect the error and attempt files. Required metrics/artifacts, parseability, checksums and completion of child processes are part of success. |
| Terminal interrupted | Use status and queue. In-flight supervisors may continue. Run recover to reconcile lost supervisors and work to admit remaining runs. Retry an interrupted run explicitly. |
| GPU discovery/visibility error | Run gpu status and nvidia-smi on the same host/PID namespace. Check the inherited device mask. Inspect the admission error and any recorded fallback reason. |
| GPU out of memory | Inspect stderr.log, the framework allocator and resource reservation. Repeated retries reproduce the same configuration. A changed scientific or memory configuration belongs in a new submission. |
| Missing/corrupt checkpoint | Inspect the specific attempt. Resume requires a registered name with matching size and digest. Restarting from scratch is a separate explicit retry. |
| Full disk or an unwritable directory | Free space outside historical data or move a complete quiescent project to another local volume. Inspect existing attempts and recover afterward. An incomplete staged file or uncommitted run folder is never proof of success. |
| Integrity or schema error | Preserve the complete storage directory. Compare the immutable resolved file, database and verification receipt with a trusted backup. Restore a quiescent copy in a new project directory. Keep original evidence for diagnosis. |
| CI or sandbox prohibits localhost sockets | Run the HTTP integration suite in a local environment permitting loopback. Server-side tests alone do not establish browser or socket behavior. |
| Statistics rejects a group | Inspect missing states, selected steps, duplicated seeds, differences in code, dependencies and GPU assignments. Select compatible data. Only an explicit --missing omit may exclude missing observations. |
| Export destination already exists | Choose another filename. Figures own a paired JSON manifest. Keep both when moving an export. |
