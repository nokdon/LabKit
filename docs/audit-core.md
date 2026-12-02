# Independent audit of configuration, admission and process recovery

The statistical implementation author reviewed the separately authored configuration parser, execution engine and resource allocator. All fault injection used disposable project directories, a synthetic GPU inventory, and local child processes owned by the tests. The original component authors applied corrections. The reviewer reran the regression tests against the corrected components.

## Findings and corrections

| Severity and component | Reproduction | Expected behavior | Observed before correction | Correction and independent verification |
| --- | --- | --- | --- | --- |
| High · GPU reservation arithmetic | Simulate one 100 MiB GPU with 70 MiB free, an outstanding 50 MiB reservation whose process has allocated nothing, two sharing slots, and a new 45 MiB request. | Wait until enough unreserved memory is available. | The allocator granted a second reservation. The external process's 30 MiB and the two reservations could demand 125 MiB. | Subtract outstanding reservations from currently free memory. This can temporarily underutilize a GPU after earlier allocations materialize. The regression checks both the contended and the released case. `test_lazy_reservations_cannot_overbook_free_memory` |
| High · configuration integrity | Submit coefficient 0.42. In the temporary test DB, change the resolved JSON value to 0.43 while preserving its recorded digest and frozen file. Inspect the run. | Reject metadata divergence before display, comparison or reproduction. | Inspection returned 0.43 while the file read by the SDK still contained 0.42. | Validate the stored config digest and compare the file with the DB at detail reads. Admission and the worker also check integrity. `test_inspect_detects_divergent_resolved_configuration` |
| High · scientific YAML scalar typing | Load `parameters: {step: 1e-4, mask: 012, method: on, enabled: true}`. | Pass a binary64 number, decimal integer, literal method name and boolean to the researcher. | The default loader produced the text `"1e-4"`, integer 10 and boolean true for the first three parameters. | Replace legacy implicit resolvers with explicit scalar rules. The regression checks the resolved values and boolean type. `test_yaml_scientific_notation_and_literal_names` |
| Medium · preflight source validation | Supply an existing YAML file in `source_files`. | Reject a snapshot excluded by the source capture policy at design validation. | Configuration validated, although the worker only snapshots explicit Python source files. | Align preflight source constraints with capture and reject symlinked paths before enqueue. `test_excluded_snapshot_rejected_before_enqueue` |

## Independent crash and contention probes

- Two schedulers drain the same batch concurrently with four available worker slots and a per-batch limit of one. A nonblocking lock in the researcher script checks the concurrency limit. The persisted attempt counts and append-only execution IDs show one invocation per run in the temporary project.
- A fixture exits the scheduler after spawning a worker and before committing its identity to SQLite. The queue retains the pending submission in QUEUED state, and draining it subsequently produces exactly one execution.
- A live researcher script touches a marker and sleeps. The fixture kills its supervisor, recovers twice, and verifies that the child stops, the run and attempt both become INTERRUPTED, and the second recovery performs no changes.

```sh
python -m pytest -q tests/adversarial/test_scheduler_review.py
```

These injections cover specific fork/transaction boundaries and live local process groups. Power loss, physical media corruption and scheduling across independent project databases were outside this test run. The GPU arithmetic probe used mocked telemetry.
