# Architecture and upstream evaluation

LabKit targets a single trusted researcher. Each execution queue belongs to one Linux host and PID namespace on a local filesystem. Research code remains an ordinary Python entrypoint. Local data formats and a small set of explicit process contracts make these components independently replaceable.

## Technology decisions

The table records engineering judgments for this workload. Relative complexity includes runtime services, integration changes and dependencies. Licensing refers to the upstream library or SDK and does not confer rights to hosted services or vendor drivers. Performance observations here describe execution models. Measured LabKit timings are in FINAL_REPORT.md.

| Component | Workflow, dependencies, reproducibility and decision |
|---|---|
| [Hydra](https://hydra.cc/docs/intro/) (MIT) | Local multiruns and composable configuration fit larger applications. Decorators, launchers and runtime overrides add a second configuration/lifecycle contract. Keep existing Hydra code usable inside a script. |
| [OmegaConf](https://omegaconf.readthedocs.io/en/latest/usage.html) (BSD-3-Clause) | Useful typed composition and resolvers. Requiring resolution and interpolation adds complexity to replay. Store literal JSON-compatible parameters. |
| [PyYAML](https://pyyaml.org/wiki/PyYAMLDocumentation) (MIT) | Reuse its safe parser. Enforce unique keys, bounded input, literal values and project-specific structural checks at the boundary. |
| [SQLite](https://sqlite.org/transactional.html) (public domain) | Embedded, cross-process transactions and indexes suit a modest local queue. A writer serializes metadata updates. Large files and high-rate observations live outside transactions. |
| [MLflow](https://mlflow.org/docs/latest/self-hosting/) (Apache-2.0) | Local SQLite tracking, an established UI and extensive model integrations. Its tracking schema and dependencies would duplicate attempt ownership and recovery. |
| [Weights & Biases](https://github.com/wandb/wandb) (MIT SDK) | Logs offline, integrates accelerators and offers a hosted analysis workflow. Native run files and eventual sync increase conversion and service dependency for this use. |
| [Sacred](https://sacred.readthedocs.io/en/stable/observers.html) (MIT) | Filesystem observers suit a single machine. Adopting its experiment configuration and capture machinery changes existing scripts. |
| [DVC](https://doc.dvc.org/start) (Apache-2.0) | Git-oriented pipelines and cached, versioned data are useful independently for input data. Cache and remote policies are additional operational choices. Run outputs can already be consumed as files. |
| [Optuna](https://optuna.readthedocs.io/en/stable/) (MIT) | Local or distributed adaptive studies include sampling and pruning. Fixed researcher-selected designs need only deterministic expansion. |
| [Ray](https://docs.ray.io/en/latest/ray-core/scheduling/resources.html) (Apache-2.0) | A distributed runtime with logical GPU resources and concurrent tasks. Its cluster, serialization and recovery semantics would dominate a workstation queue. |
| [Submitit](https://github.com/facebookincubator/submitit) (MIT) | Local/Slurm executors and checkpoint hooks could serve a future Slurm backend. A pickled callable and cluster job lifecycle are unnecessary for a local script. |
| [DuckDB](https://duckdb.org/why_duckdb) (MIT), [Polars](https://docs.pola.rs/) (MIT) | Fast local column-oriented analytics. CSV/JSON exchange keeps them available to researchers. Neither is required to transact a run claim or compute small seed-level summaries. |
| [Streamlit](https://docs.streamlit.io/develop/concepts/architecture/architecture) (Apache-2.0) | A good fit for custom reactive analyses. Server sessions, reruns and dependencies cost more than a read-only local run browser needs. |
| [Plotly.py](https://plotly.com/python/static-image-export/) (MIT) | Interactive plots suit notebooks. Static export also requires Kaleido and a compatible browser. Prefer Matplotlib for portable publication files. |
| [NumPy](https://numpy.org/doc/stable/), [SciPy](https://docs.scipy.org/doc/scipy/reference/stats.html) (BSD-3-Clause), [Matplotlib](https://matplotlib.org/stable/users/explain/figure/backends.html) (PSF-derived) | Optional native wheels add install size but supply maintained numerical methods, reference implementations and headless vector/raster export. CPU analysis also works for GPU-generated logs. |
| [NVML](https://docs.nvidia.com/deploy/nvml-api/) and [nvidia-smi](https://docs.nvidia.com/deploy/nvidia-smi/) (NVIDIA driver distribution) | NVML is the stable management API. The installed driver's utility exposes telemetry without a Python GPU binding. Validate numeric fields and use UUID assignments. The vendor dependency is confined to device discovery. |
| [Python subprocess](https://docs.python.org/3/library/subprocess.html) and [argparse](https://docs.python.org/3/library/argparse.html) (PSF) | Reuse process groups, argv-based launching and CLI parsing. No external scheduler, execution server or framework runtime is needed. |

## Module boundaries

Configuration validates before enqueue. Execution owns queue transitions and supervisors. Resources discovers devices and calculates reservations. Tracking captures provenance and checks output integrity. The SDK writes attempt-local data and has no scheduler dependency. Statistics consumes observations. Reports and plots resolve selected run data. CLI and dashboard read the same records.

See [local storage](docs/decisions/001-local-storage.md) and [scientific contract](docs/decisions/002-scientific-contract.md).

## Transactions and failure boundaries

The queue uses SQLite's rollback journal and short write transactions. Each run begins QUEUED. Admission checks project and batch concurrency plus device reservations, starts a detached supervisor, and commits its identity and active attempt together. The supervisor must acquire the DB lock and confirm its own claim before proceeding. Its child blocks on a separate pipe until the child's PID, namespace and process-start identity are durable. A lost dispatcher can leave the supervisor running; a lost supervisor cannot certify success. Recovery checks identity before touching a process group. An exit-zero script must pass final output validation before the transaction records SUCCEEDED. Failure, cancellation and interruption are separate outcomes. Only an explicit retry or the configured failure budget requeues a run. A SQL trigger enforces the lifecycle edges.

The backend API exposes capabilities, environment inspection, admission previews, submissions, status, logs, result retrieval, cancellation and reconciliation. Resource cleanup has its own lifecycle. Local and SSH output retention is manual. A paid instance may still be running after all of its scientific jobs finish. The [remote execution decision](docs/decisions/003-remote-compute.md) gives the ownership and recovery contracts. See [process and GPU behavior](GPU_EXECUTION.md) and the [failure injection results](docs/audit-core.md).

Upstream license identifiers describe the evaluated components. A public distribution license for the researcher's own LabKit source tree was outside the requested design decisions.
