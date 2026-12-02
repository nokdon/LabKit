# Connecting a Python experiment

Keep the algorithm callable as usual. Put the following adapter in the entrypoint named by the experiment YAML. This example can also run as written.

```python
import random

from labkit import Experiment

with Experiment.from_environment() as exp:
    rng = random.Random(exp.seed)
    n = exp.config.get("samples", 100)
    total = sum(rng.random() for _ in range(n))
    exp.log(step=n, metrics={"mean": total / n})
    exp.set_metadata({"unit": "dimensionless", "samples": n})
    exp.save_artifact("sum.txt", str(total))
```

The scheduler runs the configured Python file with the same interpreter as the worker. Install the research project's dependencies into that environment. Importing the SDK requires only the Python standard library. The researcher seeds every RNG used by the algorithm and selects deterministic framework settings when appropriate.

## Inputs and process ownership

| Attribute | Value |
|---|---|
| `config` | Resolved algorithm parameter dictionary for this run |
| `seed` | Assigned integer seed |
| `resources` | Reservation, device UUIDs, execution mask and admission evidence |
| `run_id` | Identifier shared by all attempts of the run |
| `attempt_dir` | Absolute local path of this attempt's output directory |
| `resume_path` | Verified file selected by an explicit checkpoint retry, or `None` |

Changes made to `exp.config` in the research process affect only its in-memory copy. Insert this adapter once in the main process. The context manager syncs and closes its metric stream at exit. An exception escapes normally and the supervisor records the exit code.

## Measurements and progress

- `exp.log(step=10, metrics={"loss": 0.3, "cost": 2})` appends one complete JSON line. Steps are nonnegative integers. Each named series advances strictly with its own samples. Different series can share steps or have different sampling schedules. An omitted step advances beyond the largest written step. The SDK neither interpolates nor smooths.
- Values must be finite real scalars. Convert framework tensors with the framework's scalar extraction method when needed. A missing measurement is represented by its absence. NaN, infinity, booleans and arrays cause an error. When the YAML declares metric names, all of them must appear before successful completion and undeclared names raise an error.
- The scheduler accepts one metric writer at a time per attempt. For distributed research code, nominate one reporting process and make any cross-rank reduction explicit in the algorithm. Each call writes through to the kernel and becomes visible to live readers. Periodic durable persistence is subject to the filesystem until `close()`.
- `exp.status("validation, epoch 4")` publishes a progress message in `progress.json`. Final execution state is determined by the supervisor.
- `exp.set_metadata({"units": {"time": "ms"}})` merges the given top-level fields into `metadata.json`. Values must serialize as finite JSON. These files, the experiment config, figures, and any text written to stdout/stderr are research outputs. Keep credentials out of them.

## Files and checkpoints

| Call | Output |
|---|---|
| `save_artifact(name, data)` | Store bytes, UTF-8 text or numeric array data under a `.npy` name |
| `register_artifact(name, path)` | Stream a copy of an existing regular file |
| `save_checkpoint(name, data)` | Store researcher-serialized state |
| `register_checkpoint(name, path)` | Stream a copy of a completed checkpoint file |

Each call returns the owned output path. Use NumPy to save arrays, or serialize explicitly and register a file for another format. Array storage disables pickle. Registration reads in bounded chunks and computes a SHA-256 digest. Close and finish writing source files before registration. Repeated names within the same namespace raise an error. Choose a distinct filename for each checkpoint. Attempt outputs are retained. The API accepts ordinary relative names and subdirectories without hidden path components, parent traversal or symlinks.

List mandatory artifacts under `artifacts` in the YAML. Additional registered artifacts are retained and verified. The optional `checkpoints` list names checkpoints your script may publish. Their absence alone does not determine success. A declared list restricts checkpoint names accepted by the SDK. Files created directly in the registered artifact and checkpoint directories require manifest records. Use a scratch location such as `exp.attempt_dir / "work"` for intermediate files.

```python
import json
from labkit import Experiment

with Experiment.from_environment() as exp:
    start = json.loads(exp.resume_path.read_text())["next"] if exp.resume_path else 0
    for step in range(start, 5):
        exp.log(step=step, metrics={"iteration": step})
        exp.save_checkpoint(f"after-{step}.json", json.dumps({"next": step + 1}))
```

Supply a checkpoint by logical name with `labkit retry RUN_ID --resume after-2.json`. LabKit selects the most recent attempt that registered that name, verifies its bytes, and passes its path. Restore RNG state, optimizer state and any scientific counters explicitly in the entrypoint. A new attempt has a new metric stream. Missing or corrupt checkpoints cause an error.

## Ordinary scripts

Scripts can ignore LabKit entirely if the config declares no required metrics or artifacts. Stdout, stderr, exit status, configuration and environment still get recorded. For integration without the SDK, read absolute paths `LABKIT_CONFIG` and `LABKIT_ATTEMPT_DIR`, JSON object `LABKIT_RESOURCES`, string `LABKIT_RUN_ID` and optional `LABKIT_RESUME`. The config JSON has top-level `parameters` and `seed` fields. Write newline-terminated UTF-8 objects of the form `{"step":0,"metrics":{"value":3.5}}` to the attempt's `metrics.jsonl`. Finish every line and close files before exit. A metric row is limited to 1 MiB. Use the registration API for durable output inventory and integrity checks.

Run state and acquisition, scheduling and reporting remain available separately from this process interface. Process exit zero triggers final output verification. Missing required data or invalid registered outputs make that attempt fail.
