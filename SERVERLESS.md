# Serverless batch execution

The experimental Modal backend prepares a single-use financial plan, launches one independently running Sandbox for the batch, and retrieves its completed attempts from an existing Modal Volume v2. The researcher controls the image, device model, run parameters, seeds and scientific code. RunPod Serverless and Vast.ai Serverless remain evaluated alternatives. No provider account, deployment, paid resource or billing API was used during development.

## Provider evaluation

| Provider | Execution model | Implication for research batches |
| --- | --- | --- |
| Modal Sandbox | Arbitrary command in an image, with an explicit GPU request and a provider-side lifetime. A Sandbox may outlive its creating client. | Closest fit for existing Python scripts. The same process can supervise a sweep and allocate devices to individual attempts. The published maximum lifetime is 24 hours. An image built in advance can be referenced by immutable ID. [Sandbox guide](https://modal.com/docs/guide/sandboxes), [Python SDK](https://modal.com/docs/sdk/py/latest/Sandbox), [images](https://modal.com/docs/sdk/py/latest/Image) |
| Modal Function | A deployed function can be invoked asynchronously and retrieved by its function-call handle. Deployment, scaling, retries and function results have provider-specific semantics. | Useful for an existing Modal application. Durable results still need independent publication. A second function submission after a lost response could duplicate experimental work and charges. [Asynchronous batch processing](https://modal.com/docs/guide/job-queue), [failure handling](https://modal.com/docs/guide/retries) |
| RunPod Serverless | A queue endpoint routes requests to workers that implement a handler. The API supports asynchronous submission, status and cancellation. | An experiment would need a worker image, admitted job ID, and a durable result store. RunPod documents 30 minutes of result availability after a completed asynchronous request, so retrieving a job result after the researcher reconnects cannot be the preservation mechanism. [Request and result lifecycle](https://docs.runpod.io/serverless/endpoints/send-requests) |
| Vast.ai Serverless | Endpoints route requests to PyWorkers in workergroups. A PyWorker forwards a request to an application on its instance and reports load. | An arbitrary Python batch needs an application-level job/receipt store, durably attributed attempts and handling for worker removal. The instance workflow can already run scripts using an explicitly selected SSH host. [Vast.ai PyWorker model](https://docs.vast.ai/guides/serverless/overview), [Vast instance integration](VAST_AI.md) |

## Prepare a Sandbox batch

Install the optional SDK with `python -m pip install '.[modal]'` in the laptop environment. The adapter targets Modal SDK 1.7.0. Local execution, previews and inspecting the local cost ledger work without Modal. Set up authentication independently through Modal. Keep credentials outside LabKit projects, images, environment settings and input files.

Before the first paid test, prepare a deployed App, a dedicated Volume v2 and an existing image in the intended environment. Build and verify the image yourself with the exact installed LabKit wheel, the researcher's pinned dependencies, the `python` executable on PATH and Linux `sync`. The Sandbox runs with external networking blocked. Include all libraries in the image and declare required data files as inputs before submission. GPU workloads also need the appropriate framework CUDA build. LabKit checks App and Volume names against their immutable IDs and resolves the image by immutable ID. It creates none of these objects. GPU Sandboxes use the gVisor runtime. [Sandbox resources](https://modal.com/docs/guide/sandbox-resources), [runtime and timeout](https://modal.com/docs/guide/sandboxes), [Volume v2](https://modal.com/docs/guide/volumes)

Add a profile in the project's `labkit.profiles.json`. This example contains synthetic prices and placeholder object IDs. Substitute your own object's IDs and names. Obtain the current account-specific tariffs, choose an upper estimate for retained bytes and total downloaded bytes, and enter the Unix time in seconds when you checked the quote. Paid authorization rejects a quote older than 24 hours or in the future. For a first CPU smoke test set `gpu` to `null`, `gpu_hour_usd` to zero, and request zero GPUs in the study. For two explicitly requested GPUs choose a supported model such as `"A100:2"` with its corresponding per-GPU hourly rate. The profile controls the Sandbox allocation. The study's ordinary resource settings independently allocate its devices among runs. [Current Modal pricing](https://modal.com/pricing)

```json
{
  "modal-research": {
    "backend": "modal",
    "environment": "science",
    "app_name": "research",
    "app_id": "ap-ReplaceMe",
    "image_id": "im-ReplaceMe",
    "volume_name": "research-evidence",
    "volume_id": "vo-ReplaceMe",
    "gpu": null,
    "cpu": 1,
    "memory_mib": 1024,
    "timeout": 300,
    "dependencies": [],
    "inputs": [],
    "files": [],
    "budget": {
      "gpu_hour_usd": "0",
      "cpu_core_hour_usd": "0.10",
      "memory_gib_hour_usd": "0.01",
      "storage_gib_month_usd": "0.02",
      "egress_gib_usd": "0.05",
      "estimated_retained_gib": 1,
      "estimated_egress_gib": 1,
      "retention_days": 7,
      "reserve_usd": "0.50",
      "max_hourly_usd": "0.20",
      "max_total_usd": "1.00",
      "max_concurrent": 1,
      "quoted_at": 1
    }
  }
}
```

List your dependency lock under `dependencies` and your dataset files under `inputs`. Source and input selection follows [remote snapshot rules](REMOTE_EXECUTION.md). The remote image must already contain those dependencies.

For the analytical smoke test, create `moment.py` in the project root.

```python
from labkit import Experiment

with Experiment.from_environment() as exp:
    n = exp.seed
    exp.log(metrics={"moment": sum(range(n + 1))})
    exp.save_checkpoint("seed.txt", str(n))
```

Save this as `study.yaml` alongside the Python file.

```yaml
name: modal_smoke
entrypoint: moment.py
seeds: [3, 11]
metrics: [moment]
resources:
  gpus: 0
  max_parallel: 2
```

```bash
labkit run study.yaml --backend modal --profile modal-research --jobs 2 --dry-run
labkit run study.yaml --backend modal --profile modal-research --jobs 2
labkit cloud modal leases
labkit cloud modal authorize BATCH_ID
```

The first command previews offline. The second records the immutable plan locally. The remaining two commands inspect the estimate without spending money. Save the batch ID and run IDs from the second command. A plan includes a maximum lifetime, fixed CPU and memory limits, GPU type/count, expected egress, storage and an allowance for other charges. The estimator includes four additional storage days after the chosen retention period because Modal documents possible billing after deletion. Actual download traffic, retained data and operator delays may exceed the estimate. The provider bills continuing Volume storage separately. Confirm actual charges through the provider's report. [Volume billing](https://modal.com/docs/guide/volumes), [workspace billing report](https://modal.com/docs/sdk/py/latest/billing)

## Opt-in real-provider smoke test

This procedure spends money. Only the researcher should run it, after checking the exact immutable plan, account tariffs, destination, credentials, storage budget and applicable provider charges. The CPU example above yields 6 for seed 3 and 66 for seed 11. For GPU qualification, use an image with CUDA-enabled PyTorch, select one compatible GPU in the profile, and stage [the same GPU probe used over SSH](examples/acceptance_gpu.yaml). It yields 2456 for seed 3 and 6424 for seed 11. Use `checkpoints/seed.txt` for the CPU example and the checkpoint declared in the GPU probe for GPU qualification.

```bash
labkit cloud modal authorize BATCH_ID --authorize-charge BATCH_ID --authorize-retained-storage
labkit cloud modal reconcile BATCH_ID
labkit remote status RUN_ID
labkit remote sync RUN_ID --file checkpoints/seed.txt
labkit remote sync RUN_ID
labkit verify RUN_ID
labkit logs RUN_ID
```

Submission consumes the plan once before any Volume write or Sandbox creation. The authorized duration starts before upload. The Sandbox receives a provider timeout limited to the remaining whole seconds, with a maximum of 24 hours. Count limits include unresolved leases from both Modal and Vast in the same project. Keep the current project and financial database on the original machine. Network loss after a create leaves an uncertain intent. Reconcile with the original provider ID, plan tags and object identities using `labkit cloud modal reconcile BATCH_ID --provider-id sb-OBSERVED`. Sandbox names are reusable after exit. A missing provider ID, absent result or changed identity leaves the outcome unconfirmed. Keep the original plan and inspect Modal's own inventory. [Sandbox names and lifecycle](https://modal.com/docs/guide/sandboxes)

Once a provider ID is obtained, the running Sandbox continues while the laptop is closed. Source bytes and the canonical plan use the Volume prefix `labkit/BATCH_ID/`. The Sandbox validates them and runs the normal scheduler with an ephemeral local SQLite database. Each terminal run publishes its original admissions and checksummed outputs. The publisher commits payloads, then publishes and commits the descriptor using Volume v2 mountpoint sync. The archive verifies the batch, provider Sandbox ID, image ID, seed, snapshot, attempt ownership and original success receipt. Repeating retrieval reuses already verified bytes. Confirm the analytical metric for each run and repeat the retrieval after reconnecting. [Volume commit behavior](https://modal.com/docs/guide/volumes), [provider runtime identity](https://modal.com/docs/guide/environment_variables)

Completed attempt logs, registered artifacts and checkpoints are available once their **run** publishes. The exposed status covers completed publications and Sandbox lifecycle. A live run without a terminal publication has no remotely certified outcome, live metric stream or durable checkpoint retrieval. Unregistered working files disappear with the Sandbox. Automatic retry inside a live Sandbox follows the study's configured retry policy. Loss of the Sandbox before publication may lose in-flight work. LabKit never silently creates another Sandbox or resumes a checkpoint. A missing or expired Sandbox handle can prevent confirmation of termination. An existing, attributable Volume publication can still be synchronized with a previously recorded Sandbox ID.

Cancellation targets the entire Sandbox and may interrupt all experiments in that batch. Use `labkit cloud modal cancel BATCH_ID --confirm-batch BATCH_ID`, then reconcile. When the original termination acknowledgement is uncertain and the very same Sandbox is still observed running, adding `--retry-unconfirmed` explicitly requests another termination. An unconfirmed request can continue to incur charges until the provider stops the Sandbox.

After the Sandbox terminates, sync and verify every run. Compare the local observations against their expected values. `labkit cloud modal release BATCH_ID --retain-storage BATCH_ID` releases the local paid-resource slot and records the researcher's responsibility for retained Volume charges. The release preserves all Volume files. If a timeout or cancellation permanently interrupted publication, `--accept-incomplete BATCH_ID` additionally records the outstanding run IDs with an operator acknowledgment. Their scientific status stays incomplete. Once all intended data has been preserved, the researcher controls any later deletion and confirms costs through Modal independently.

## Verification boundary

The acceptance suite runs an ordinary CPU study in real child processes, publishes evidence on a temporary filesystem acting as a Volume, reconnects through a provider double, selectively retrieves checkpoints, verifies the full imports and checks exact numerical results. Other regressions inject lost creation acknowledgements, partial publication, wrong runtime attribution, concurrent paid plans, missing object identities and corrupted payloads. Offline SDK inspection covers the pinned public interface. Real Modal Volume v2 link/commit behavior, gVisor process supervision, GPU placement, provider billing and operations on an actual account require the opt-in test above. The provider backend remains experimental.

## Inspect provider-reported compute usage

With billing access, query up to seven completed days for an admitted batch. Both bounds must be UTC hours. The start is inclusive and the end is exclusive. The command filters the pinned App's Sandbox statistics by the complete execution tags, preserves the observation locally and displays it alongside the original estimate. A missing group yields an unknown amount. Volume retention, egress, adjustments and final invoicing are accounted for separately by the provider. [Sandbox usage statistics](https://modal.com/docs/guide/sandbox-resources)

```sh
labkit cloud modal usage BATCH_ID --since 2026-12-01T10:00:00Z --until 2026-12-01T12:00:00Z
labkit cloud modal leases
```
