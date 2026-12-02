# Local monitoring

Run `labkit dashboard` in the project directory and open the local address it prints. The default is `http://127.0.0.1:8765/`. Use `labkit --project /path/to/project dashboard --port 8770` for another project or port. Stop the listener with Ctrl+C. A running dispatcher or worker continues independently.

## Explore and monitor

The overview shows the project-wide state counts. Search the explorer by experiment name, ID, batch, tag or description. Use the state filter to include interrupted or cancelled runs, and sort by name, seed or submission time. Select a row to inspect the script's progress, duration, exit code, error reason, subprocess ID, logged trajectory, configuration and environment. The attempt menu exposes retries individually. The latest view follows new attempts. A specific attempt stays selected until you change it.

The page polls every four seconds while visible. Clear **Live updates** to inspect a stable view. The logs show the last 16 KiB per stream with truncation marked. Each trajectory displays up to the latest 1,500 metric events in write order on labeled linear axes. Distinct sampling steps retain their original spacing. For complete histories use the run files, CLI export, or plotting tools.

**Resources** shows current NVIDIA memory and utilization where discovery succeeds. CPU utilization uses differences in aggregate Linux CPU counters between samples. The 1-, 5-, and 15-minute load averages and active attempts are displayed separately. Open an active attempt to see its PID and assigned devices. Assignment evidence lives in the attempt even after GPU telemetry changes.

**Outputs** lists the artifact or checkpoint name, project-relative file path, recorded size and SHA-256. Missing files and changed sizes are labeled. The UI checks the completed inventory receipt. A full historical byte check uses `labkit.tracking.verify_outputs(attempt, config)`. Open files through the local filesystem. The HTTP listener exposes dashboard assets and selected research records only.

## Remote runs and rentals

Run history merges local runs and remote submissions by run ID and shows each backend and profile. A staged batch appears as **PREPARED** before connecting. For an admitted run, use `labkit remote status RUN_ID` to refresh the local observation. The dashboard reads that evidence from disk, including the host observation timestamp, connection status, queue identity, snapshot, cancellation request and synchronization state. You can close the SSH session or view this screen offline. If a status request for one admitted, unsynced run loses contact, that run displays **UNKNOWN** beside its last host state and successful observation time. Each sibling keeps its own last connection result and observation time. For example, a sibling observed as successful can still display **AWAITING_SYNC** while the first run displays **UNKNOWN**. Remote success awaits a verified full import before it contributes results.

The remote detail panel shows assigned GPU models and device identifiers from the observed attempt. Before synchronization the latest host observation supplies up to 4 KiB per log stream and up to 64 registered checkpoint names, together with the total number observed. Progress and log tails describe the selected observation. A previous attempt's logs require synchronization or `labkit logs RUN_ID --attempt N`. Full `labkit remote sync RUN_ID` provides local results and all registered evidence. Opening an imported run or pressing **Refresh** rechecks its full evidence, including earlier failed attempts. Large files can take time to verify. Automatic polling reads the overview and keeps an already verified historical detail open. Unregistered workspace files remain on the host. For local integrity verification use `labkit verify RUN_ID`. [Remote execution](REMOTE_EXECUTION.md)

**Resources** shows the local machine's current telemetry. Its **Vast.ai rentals** table reads the original spending journal. It shows the last observed cleanup state, authorized deadline, estimated hourly and total USD, and warnings for unresolved resources. The **Reported USD and window** column displays a scoped provider observation recorded by the usage command. A missing provider amount appears as unknown. Confirmed invoice totals remain separate. Refresh provider state explicitly using `labkit cloud vast reconcile PLAN_ID`. The separate **Modal Sandboxes** table shows recorded batch and Sandbox IDs, retained Volume, estimate and unresolved cleanup. Stopping a workload can leave persistent data and charges. A shared external rental has no LabKit provisioning plan or local billing estimate. [Financial authorization and cleanup](COST_CONTROLS.md)

## Analyze and compare

Choose **Seed analysis**, a batch, metric, step (a nonnegative integer or `last`), and method, then click **Calculate**. Bootstrap intervals require an explicit RNG seed. Select an omission policy only if it matches the intended design. The analyst sees every planned repetition, state, observed step and value, counts used/missing, and a per-group empirical cumulative distribution. A step of `last` can select different steps in different runs. Source, software and execution differences that invalidate the shared analysis profile produce an error. Recalculate to refresh analysis results. Statistical definitions and assumptions are in [STATISTICS.md](STATISTICS.md).

For a paired comparison, select two distinct parameter groups from a computed batch summary and choose a method. The results use matching seed identifiers, retain excluded seeds and identify the subtraction direction. Equal seed IDs do not by themselves establish a justified scientific pairing.

Use **Compare runs** for side-by-side states, seeds, endpoints, recorded convergence curves, and exact differences in the resolved configuration and environment. Incomplete runs may have partial trajectories. Only successful runs supply numeric observations to the seed summaries.

## Access and performance

The server binds exclusively to IPv4 loopback and accepts the corresponding `localhost` and `127.0.0.1` Host values. It has a fixed read-only route table, no query evaluation, and no submit/cancel/delete operations. Other local processes with access to the listener can read its displayed data. Keep the listener off public forwarding endpoints. Scripts, styles and fonts work offline. Browser text insertion escapes user-controlled research content.

The overview reads the project index, and verified detail reads scan a metric stream to detect corruption. Long histories, large snapshots and thousands of runs can increase latency. Statistical computations run on explicit form submission. Browser JSON uses binary64 numbers. Records containing integers beyond the safe browser range (±9,007,199,254,740,991) show an actionable error. Read those exact values through the CLI, Python API or exported files. Publication graphics and full tabular exports are available through the CLI and Python interfaces. The optional browser check runs seven CPU experiments in a throwaway project with a temporary Chrome profile. It checks the largest safe integer and separately exercises an oversized step and metric.

```bash
python -m pytest -q tests/integration/test_dashboard.py
LABKIT_PYTHON=.venv/bin/python node tests/browser/dashboard_smoke.mjs
```

The HTTP integration tests require permission to bind a local socket. The optional UI test additionally requires Linux, Node.js 22+ and Chrome or Chromium (`CHROME` may point to the browser binary).

![Run explorer showing the 14 runs from the verified CPU and GPU walkthrough](docs/dashboard.png)
