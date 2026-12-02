# Configuration reference

The YAML path supplied to the CLI is relative to `--project` unless absolute. The default project is the current directory. Paths *inside* the YAML are project-local. Safe YAML parsing rejects duplicate keys, aliases, anchors and explicit tags. Documents are limited to 1 MiB. Parameters use literal finite JSON-compatible values. Decimal and exponential numbers are supported. For example, `1e-4` is numeric, `012` is decimal 12, `true` is boolean and `on` is text. Quote numeric-looking identifiers. Interpolation and executable expressions are unsupported.

| Field | Type and semantics |
|---|---|
| name | Required nonempty text. IDs are generated independently of the name. |
| entrypoint | Required existing Python file relative to working_dir. No shell command parsing. |
| working_dir | Existing directory relative to the project. Default is the project itself. Entry and working paths cannot traverse symlinks or hidden components. |
| description, notes | Freeform recorded strings, empty by default. |
| tags | List of distinct strings. |
| parameters | Base mapping passed to the SDK. Nested JSON values are supported. |
| sweep | Top-level parameter names mapped to distinct, nonempty lists of candidate values. The Cartesian product overrides the corresponding base values. |
| combinations | An alternative list of explicit override mappings. Each overlays the base parameters. Duplicate fully resolved rows are rejected. Use this form when only specified parameter combinations are valid for your algorithm. |
| seeds | Positive integer count generates the recorded list 0 through count−1. An explicit list preserves its order and must contain distinct integers in [0, 2³²−1]. Default count is one. |
| metrics | Distinct metric names. Every declared metric must appear at least once on success. A nonempty declaration also restricts accepted names. An empty list permits dynamic metric names. |
| artifacts | Distinct required output basenames registered by successful attempts. Payloads live under the owning attempt. |
| checkpoints | Declared checkpoint names for scripts that checkpoint. Checkpoints may be absent on successful or abruptly terminated paths. |
| timeout | Positive seconds allowed for the child process after the launch gate. Default is no timeout. |
| retries | Number of additional automatic attempts on failure. Default zero. Automatic retries on a normal launch start from the beginning. |
| env | Text-to-text map for recorded environment overrides. Quote numbers and booleans. LabKit identity and visibility variables are reserved. Keep credentials outside YAML. |
| source_files | Up to 64 explicitly selected, project-relative UTF-8 Python files to snapshot, each at most 1 MiB. Hidden components, symlinks and sensitive filenames are excluded. Review contents before selecting a file. |
| resources | Resource policy described below. Defaults request a single sequential CPU job. |

With `source_files`, each attempt uses a new Python bytecode cache prefix. A stale timestamp cache from an earlier edit cannot silently replace the recorded source. LabKit defaults these attempts to no bytecode writes and preserves any explicit `PYTHONDONTWRITEBYTECODE` setting. An explicit `env.PYTHONPYCACHEPREFIX` conflicts with this source-capture mode and fails validation. Fresh compilation can add launch overhead for large Python dependencies. Scripts without selected source snapshots use ordinary Python cache behavior.

## Resource settings

| Key | Default | Meaning |
|---|---:|---|
| gpus | 0 | Whole physical devices requested simultaneously per attempt |
| max_parallel | 1 | Upper bound on active attempts in this batch |
| slots_per_gpu | 1 | Maximum jobs sharing any assigned device. Co-resident reservations must also permit sharing. |
| gpu_memory_mb | 0 | Requested reservation per GPU in MiB. A zero value requests no explicit memory budget. |
| allow_cpu_fallback | false | Authorizes a CPU allocation when an eligible GPU allocation is unavailable under the documented policy. The reason is recorded. |

`labkit run` uses max_parallel as its default dispatcher ceiling. `work` defaults to one. Supply `--jobs` to bound the number of active project jobs conservatively. Device scheduling details are in [GPU execution](GPU_EXECUTION.md).

## Expansion and safety

Sorted sweep keys establish axis order. Each axis uses the supplied candidate order, followed by the seeds in their declared order. An explicit combinations list keeps its input order. For four sample sizes, four signal strengths, two alpha levels and twenty seeds, the count is 4 × 4 × 2 × 20 = 640. Each expanded item stores the entire resolved design with one seed. The validator checks structural consistency. Model-specific mathematical domain constraints belong in the researcher's entrypoint or in the explicit design list.

`validate` and `run --dry-run` show the count without creating project storage. `--preview` prints all resolved records. The default expansion/launch limit is 1,000. Raise it explicitly with `--max-runs N`. Programmatic use shares the validation path.

```python
from pathlib import Path
from labkit.config import load, plan
from labkit.execution import submit, drain

project = Path.cwd()
design = load(project / "study.yaml", project)  # or plan(mapping, project)
print(design.count)
batch_id = submit(project, design.runs(max_runs=1000))
drain(project, batch_id=batch_id, jobs=2)
```

Untagged fractional numbers are represented as binary64. A nonzero YAML float too small to represent is rejected. For exact decimal or rational parameters, pass a quoted literal and parse it with the researcher's numerical type in the entrypoint.

## Execution route

The optional `execution` mapping carries a backend and, for remote work, a profile name. The default is `local`. Put connection, file allowlist and provider settings in the project's `labkit.profiles.json`. A CLI `--backend` or `--profile` overrides the route for this invocation. Resolved algorithm parameters and seed expansion retain the same meaning. The low-level `execution.submit` example above explicitly uses the local queue. For routing in Python, use the backend interface.

```python
from labkit.backends import executor

backend = executor(project, "ssh", "gpu-server")
staged = backend.submit(design.runs(), jobs=2, enqueue=True)
print(staged["batch_id"], staged["run_ids"])
```

A plain SSH submission returns after host acknowledgement. Enqueue stages an inert local design. To send it, use `labkit remote dispatch BATCH_ID`. Each backend lists its available operations in `labkit backend list`. [Remote execution](REMOTE_EXECUTION.md)
