# GPU assignment and framework placement

Use `labkit gpu status` to see physical device UUIDs, names, GPU utilization and total/free memory in MiB. The driver utility runs a read-only CSV query. CPU runs require only the normal LabKit installation and set `CUDA_VISIBLE_DEVICES` to the empty string. See the final report for the measured hardware coverage of this release. [NVIDIA SMI](https://docs.nvidia.com/deploy/nvidia-smi/index.html)

## Reserve devices

```yaml
resources:
  gpus: 1
  max_parallel: 2
  slots_per_gpu: 1
  gpu_memory_mb: 3072
  allow_cpu_fallback: false
```

With two eligible GPUs, two repetitions can occupy separate GPUs. Set the CLI worker count to at least two. Set `gpus: 2` to assign two distinct UUIDs to one process. `slots_per_gpu: 2` permits two processes on a device **only when both requests permit that sharing**. Each new claim obeys the smallest concurrent slot limit on that device. A queued request waits for existing reservations that could satisfy it after release.

`gpu_memory_mb` is a requested reservation **per device**. Zero means no memory estimate was specified. For each new claim LabKit subtracts all outstanding declared reservations from the current free memory. This conservative check can count a running allocation twice. Reservations and admission checks coordinate LabKit processes within **one project database**. Driver memory samples can change immediately after an assignment. The researcher controls framework allocations, batch sizes and model placement. Other projects, users and external processes can use the same devices; coordinate those workloads separately.

A GPU request that cannot be met records a failed attempt with a reason. Set `allow_cpu_fallback: true` only for code that can run its selected workload on the CPU. The attempt records the fallback reason. Eligible requests delayed by other active claims remain queued. CUDA out-of-memory exits, signals, invalid outputs, timeouts and uncaught exceptions are recorded as failures. See `stderr.log` and the exit code for framework details.

## Configure a framework

The scheduler sets `CUDA_VISIBLE_DEVICES` before the experiment interpreter starts. Within that process PyTorch uses logical ordinals such as `torch.device("cuda:0")`. A script requiring an operational CUDA runtime can assert `torch.cuda.is_available()` or check JAX's discovered devices. The assignment is also available in `Experiment.resources["devices"]`. For multiple devices, the researcher controls distributed-process launch, data partitioning and synchronization. Wait for all child tasks before the entrypoint returns. [CUDA visibility and device order](https://docs.nvidia.com/cuda/cuda-programming-guide/05-appendices/environment-variables.html) · [PyTorch CUDA environment](https://docs.pytorch.org/docs/stable/cuda_environment_variables.html)

In a JAX job, opt in to memory settings suited to that workload. For example, a small shared-GPU experiment can specify:

```yaml
env:
  XLA_PYTHON_CLIENT_PREALLOCATE: "false"
```

JAX also supports an explicit preallocation fraction via `XLA_PYTHON_CLIENT_MEM_FRACTION`. Record the selected environment in YAML, including any required CPU thread limits such as `OMP_NUM_THREADS`. For GPU-only JAX research set `JAX_PLATFORMS: cuda` and fail the entrypoint if a computed JIT result is on the wrong device. A CPU-only JAX installation can execute on CPU after the scheduler has legitimately reserved an NVIDIA UUID. Set `JAX_ENABLE_X64: "true"` when the experiment requires double precision. [JAX GPU memory allocation](https://docs.jax.dev/en/latest/gpu_memory_allocation.html)

Full physical GPU UUIDs in an inherited visibility mask restrict eligible devices. An empty mask or `-1` hides every GPU. On a single-device machine ordinal `0` is supported. For a multi-device host supply UUIDs to avoid ambiguity across driver enumeration contexts. MIG partitions, MPS isolation, GPU reset, hardware-level memory enforcement, multi-host and cluster scheduling are outside the implementation. Unsupported telemetry or device status produces an explicit diagnostic.

## Scheduler lifetime and recovery

A SQLite write transaction checks the worker and device budgets and publishes an attempt together with its supervisor identity. The detached supervisor registers its child's POSIX session before releasing script execution through a pipe. The launch gate starts in isolated Python mode with site initialization disabled; researcher startup hooks run once in the experiment interpreter. Closing the launching terminal normally leaves in-flight supervisors running. A replacement drainer can continue the remaining queue. `labkit recover` reconciles disappeared supervisors, marks uncertain outcomes interrupted, and preserves their files. Cancellation and timeouts send SIGTERM to living members of the experiment's session, followed by SIGKILL after a one-second grace period. Linux PID file descriptors identify signal recipients (kernel 5.3 or later). A script that returns with live helpers in the session fails, including helpers using a separate process group. A descendant that starts a new session escapes this boundary.

Each local queue belongs to one active Linux host and PID namespace on a local disk with functioning SQLite locking. Run cleanup and monitoring through the same namespace. The supervisor/child identity includes kernel boot ID, PID namespace and process start ticks. If ownership of a surviving session cannot be established, recovery stops with a diagnostic and retains the reservation. Inspect that process session on the launching host before attempting recovery again. A supervisor killed after the script exits but before its result transaction commits yields an interrupted result. A registered checkpoint can be selected explicitly for retry.

Each invocation's `--jobs` limit is an admission ceiling against the current total of active project jobs. The per-batch `max_parallel` applies across concurrent drainers. Use consistent `--jobs` values across concurrently invoked drainers for a shared project-wide ceiling. Queue storage remains intact until the researcher explicitly archives or removes it. Copy a project only after all drainers and supervisors have stopped.

A batch has one `max_parallel` policy. Python callers assembling resolved runs manually must provide the same value throughout the batch. Conflicting limits fail at submission before any run is published.

## Remote placement verification

Choose an existing SSH profile whose interpreter already has the desired CUDA-enabled framework. The remote queue makes the assignment. Its launch record includes the driver's visible inventory, the requested device count, reservation details and the actual environment passed to the interpreter. The example computes an exact integer-valued sum of squares in float64 on each logical device and checks the physical NVIDIA device UUID against the process using the driver. A failure to establish required placement fails the example.

```sh
labkit remote doctor gpu-server
labkit run examples/remote_gpu_probe.yaml --backend ssh --profile gpu-server --jobs 2
labkit remote status RUN_ID
labkit remote sync RUN_ID
labkit verify RUN_ID
```

The example requests an exclusive GPU per independent seed. On a two-device host this admits up to two concurrent runs. For one process using both devices, set `resources.gpus: 2` and `slots_per_gpu: 1`. Select `parameters.framework: torch` to run the PyTorch probe. It checks each result tensor's device and its value. Record precision, framework build, and the CUDA driver along with the registered `placements.json`. The [0.2 acceptance report](RELEASE_ACCEPTANCE_0.2.md) describes the actual hardware and how to repeat this check.
