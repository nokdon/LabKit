# Independent audit of reports, dashboard comparisons and benchmarks

A reviewer outside the reporting, dashboard and benchmark implementations exercised the CLI and Python interfaces on local temporary projects. The tests retain all failed attempts as source records, including attempts that recorded a numeric measurement before returning a nonzero exit code.

| Severity and component | Reproduction | Expected behavior | Observed behavior before correction | Correction and verification |
| --- | --- | --- | --- | --- |
| High · statistical report consistency | Queue one seed. Drain it after the first read of its state but before statistical aggregation. Export a JSON batch summary with a mean and explicit missing-value omission. | The source records, counts and selected statistic describe the same execution states, or export stops before publication. | The report counted one queued run, described its source record as queued, and simultaneously counted one successful run in its statistics and reported a measured mean. | Validate the inspected run and attempt records again after streaming, before publication. A changed record discards the staged report. The regression advances a real queue at this boundary. `test_statistical_export_and_rows_share_snapshot` |
| Medium · CLI figure evidence | Include a figure with a JSON sidecar containing only an empty object in a Markdown export. | A concise error identifies the malformed evidence and leaves the destination unused. | The exporter raised an uncaught `KeyError` on the missing source list. | Validate figure manifest structure before accessing its fields. `test_cli_malformed_figure_manifest_is_actionable` |

## Protection checks

The reviewer inspected two unsafe code paths during integration. The component owners updated both before the end-to-end regression run. These checks passed on the updated code.

- Historical destination protection. Request CSV export into the registered artifact tree of a successful run. A new unregistered file in that location would invalidate the sealed result. The request now fails before writing, and the original attempt passes integrity verification.
- Paired comparisons in the dashboard. Execute two conditions with the same seed, changing the entrypoint between conditions. Both the dashboard pairing route and the CLI's contrast computation reject differing source fingerprints. The dashboard shares the CLI's comparison implementation.

The review also exported four formats for a run that failed after recording a metric, retried successfully, and was subsequently reproduced. The failed value remains labeled as failed in raw exports. A statistical analysis before retry used zero independent observations under explicit omission. JSON for the new reproduction retained its link to the original. Invalid step syntax and unknown statistical methods returned errors with no report published.

```sh
python -m pytest -q tests/adversarial/test_reporting_review.py
```

## Interpretation of the benchmark

The startup interval begins immediately before queue draining and ends at the benchmark script's first recorded timestamp. It includes admission, worker launch and provenance collection. Submission time, measured separately in the eight-run workload, is outside that interval. Logging timings measure the SDK call loop; the subsequent context close, fsync and final integrity verification fall outside that timed section. The artifact lookup operation retrieves the manifest. The loopback HTTP benchmark parses an overview response for the recorded queue size. It does not measure browser layout or a large historical database. Each operation records raw trials and a median with explicit units. The hardware, interpreter and dependency metadata in the reference JSON identify this particular measurement environment. [Benchmark driver](../benchmarks/run.py) · [Measured samples](../benchmarks/reference.json)

## Second-pass CLI and export review

A second reviewer replayed the reporting author's format tests, the workflow tests, and the independent reviewer's state-transition, malformed-figure and source-mismatch probes. Fresh temporary projects exercised the published API and real Python child processes. A paired test started two JSON exports simultaneously against the same new report path. Exactly one succeeded, the other failed with `FileExistsError`, and the saved document decoded completely with the original successful attempt.

| Severity and component | Reproduction and expected behavior | Observed behavior before correction | Correction and verification |
| --- | --- | --- | --- |
| Medium · CLI work exit status | Leave a failed historical run in the database with no queued work. Call `work`. Its status should describe this invocation. | A previously failed attempt caused every later unscoped dispatch to return exit code 1. | The CLI restricts the result summary to the invocation's selected waiting and active runs. The recovery workflow test verifies success and an empty response for a drained queue with a previous failure. |
| High · concurrent enqueue and CLI work | Queue a successful script. Enqueue a failing script between the CLI's target selection and the start of draining. Either leave it queued for the next invocation or include its failure in the returned report and exit code. | A dispatcher ran both scripts, reported only the successful script, and returned 0 even though the newly submitted script failed. The database correctly retained the failure. | The dispatcher applies the invocation's fixed ID set to admission and completion checks. The independent replay confirms that the originally selected run succeeds, and the later submission stays queued. `test_work_reports_every_new_failure_it_dispatches` |

The review also checked a dashboard-specific representation limit. An integer such as 9,007,199,254,740,993 cannot pass unchanged through a JavaScript binary64 JSON parser. The HTTP handler rejects responses containing integers outside the safe browser range and directs the researcher to exact Python or file output. A real HTTP regression checks rejection of a nested large integer and verifies the unchanged config through the Python interface. The browser test exercises literal markup characters in experiment names, registered outputs, trajectories and selected paired/summary methods with an actual headless Chrome process.

```sh
python -m pytest -q tests/adversarial/test_cli_report_recheck.py tests/adversarial/test_reporting_review.py tests/test_reporting.py tests/test_workflow.py
python -m pytest -q tests/integration/test_dashboard.py tests/unit/test_tracking.py
```

These replays returned 13 and 23 passing tests respectively on the local Python 3.13 environment. The second command used a loopback-enabled test process. Reports for unfinished attempts can still describe a partial stream. For a final manuscript use terminal runs and retain their receipts.

## Compiled LaTeX layout review

The principal reviewer compiled the eight-run Monte Carlo walkthrough table inside a plain LaTeX article. The report compiled but placed substantial content outside the text area. A second reviewer reproduced overfull lines of 473.84, 304.69 and 368.01 TeX points, among others. This high-severity publication defect affected the visibility of source information and numerical results.

The exporter now maps readable row references such as R1/1 to the full run identifier and attempt number. Source identifiers, Git commits, parameters and failure details appear in separate paragraphs. The observations and statistics tables use wrapping columns sized to the surrounding text width and repeat their headers every twelve rows. Long values can break across lines while retaining every character. The report stays at the document's normal type size and needs no additional LaTeX packages.

The regression executes the published Monte Carlo configuration, generates its figure and statistical report, includes the exported fragment in a standard article, and runs an actual local `pdflatex` process. It checks all eight full run IDs and fails if a line exceeds the text area by more than 0.5 points. The corrected sample produced a three-page PDF with zero overfull boxes. The test skips explicitly when `pdflatex` is unavailable.

```sh
python -m pytest -q tests/integration/test_latex_layout.py tests/test_reporting.py tests/adversarial/test_reporting_review.py
```

All nine tests passed in the clean Python 3.13 environment.

## Storage fault injection

Two additional local tests deliberately raised `OSError(ENOSPC)` at specific write boundaries. A partial write of the second frozen config in a two-run submission published zero queue rows. A subsequent drain launched nothing, and a fresh submission completed both runs. A script that successfully registered an artifact and then encountered ENOSPC during its second manifest update exited nonzero. Its attempt remained FAILED, with the original registered bytes and stderr intact and no success receipt. A fresh attempt after removing the fault succeeded and retained the failed attempt. A failed submission or output write can leave unpublished files for manual inspection.

The CLI returned 0 for `labkit verify RUN_ID` on the successful retry. Changing five registered artifact bytes to different bytes of the same length made the same command return 2 with a checksum-mismatch diagnostic. The failed historical attempt's artifact still matched its initial bytes. Both tests passed on Python 3.13 (`python -m pytest -q tests/adversarial/test_storage_failures.py`). These are simulated write failures; they do not measure durability during physical device exhaustion or abrupt power loss.
