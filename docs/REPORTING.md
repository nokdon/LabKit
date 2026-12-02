# Results, comparisons and reports

CLI commands emit JSON unless they display logs or serve the browser. The comparison command produces a technical report including the latest observed measurement and its recorded step in both runs, configuration changes and environment differences. Incomplete runs retain their status. The reproduction command creates a new run and emits the same comparison against its parent.

```bash
labkit compare RUN_A RUN_B > comparison.json
labkit reproduce RUN_A > reproduction.json
labkit verify RUN_A
```

## Observe repetitions

Choose one observation per run. Use a fixed integer step when trajectories must be compared at the same point. With `--step last`, each observation retains its actual step and endpoints may differ across runs. Repeated measurements from one trajectory do not count as additional seeds.

```bash
labkit stats BATCH --metric loss --step 100 --method mean --method sem
labkit stats BATCH --metric reward --step last --method bootstrap_ci --bootstrap-seed 1234
labkit contrast --left A0 A1 A2 --right B0 B1 B2 --metric loss --step 100 --design paired --method mean_difference --method t_ci
```

Batch summaries retain every parameter group, seed and run ID. Missing endpoints, failures, cancellations and pending runs are reported. The default analysis rejects a group containing missing values. Use `--missing omit` to accept omission and inspect the resulting counts. Explicitly selected contrasts use matched execution profiles. Use a side-by-side technical comparison to examine source or environment differences.

## Export

```bash
labkit export RUN_ID --format csv --output observations.csv
labkit export BATCH --format json --output design.json
labkit export BATCH --format latex --output table.tex --metric loss --step 100 --method mean
labkit export BATCH --format markdown --output study.md --metric loss --step 100 --method t_ci --figure loss.svg
```

| Format | Contents |
|---|---|
| CSV | Long-form observed metrics with identifiers, parameters, seed, attempt and state. A run or attempt with no observation has an empty value. Failed values stay labeled. |
| JSON | Technical manifest, resolved settings, environment, registered file inventory, attempt history and observations. Optional statistical results include selection and denominators. Large payload bytes remain in their registered files. |
| LaTeX | A document fragment with experiment description, state counts, source attribution, attempt endpoints and any requested estimates. Include with `\input{table.tex}` in a paper. |
| Markdown | A readable technical summary with source runs, settings, states, environment details and selected numerical methods. |

Reports stage data in the destination directory and publish a new file only after validation. Run-state changes during capture abort the export so a retry can read a consistent history. The CSV and technical tables preserve observations from failed attempts. Seed-level statistical summaries use each successful run's final attempt. Repeat `--figure` to include multiple exported figures. Figure references require the image, its matching LabKit JSON manifest, and source runs included in the report selection. Keep the report, figures, manifests and underlying project together.
