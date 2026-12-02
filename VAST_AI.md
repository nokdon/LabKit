# Using Vast.ai with LabKit

**Experimental for paid execution.** See the [provider acceptance decision](RELEASE_FINAL.md).

The `vast` execution backend runs experiments on an existing, running instance using the same snapshot, OpenSSH transport, remote queue and verified import as the SSH backend. Instance rental is a separate operation. You can use an instance that you rent manually. The implementation was exercised against documented request/response fixtures. A separate routing test paired an offline provider with a real, temporary loopback OpenSSH server. It rejected a mismatched provider endpoint, ran a CPU experiment, verified its seed-bound checkpoint and result, and checked cleanup eligibility after repeated synchronization. Paid marketplace and hosted GPU acceptance remain outstanding.

## Existing rented server

1. Configure your own scoped Vast API credential in the invoking process as `VAST_API_KEY`. LabKit reads this variable for the requested discovery or lease operations. Keep its value out of experiment YAML, profile files and the snapshot. Configure your SSH public key on the provider separately. [Vast API authentication](https://docs.vast.ai/api-reference/authentication) · [Vast SSH](https://docs.vast.ai/guides/instances/connect/ssh)
2. Run `labkit cloud vast instances` to see the instance ID, actual status, SSH proxy hostname/port, GPU and observed hourly price. The adapter lists all inventory pages and selects only connection, ownership and hardware fields. Locate the intended running instance. An existing rental remains under the researcher's billing and cleanup policy.
3. Independently verify the instance's SSH host key, populate a trusted known-hosts file, and configure a local OpenSSH alias for the provider's SSH proxy address and port. Set the appropriate remote username, commonly `root` for a Vast container. Prepare a remote Python virtual environment with the matching LabKit release and scientific dependencies. See the [remote installation and host-key instructions](REMOTE_EXECUTION.md).
4. Add a profile like this to `labkit.profiles.json` in the research project. Replace sample values with your actual authorized instance, alias and filesystem paths. Both numeric fields identify the same rental. This explicit selection permits reuse, including traffic charges. It does not purchase, start or destroy an instance.

```json
{
  "rented-pair": {
    "backend": "vast",
    "instance_id": 1544,
    "authorize_existing_instance": 1544,
    "host": "research-vast",
    "ssh_config": "ssh-config",
    "known_hosts": "verified-hosts",
    "root": "/workspace/labkit-queue",
    "python": "/workspace/venv/bin/python",
    "dependencies": ["requirements.txt"],
    "files": ["experiments/helper.py"]
  }
}
```

5. Run the study after checking the preview. The running contract's reported proxy address and port must match the effective OpenSSH alias. SSH must also verify the host key. The remote queue identity is recorded on first contact.

```sh
labkit remote doctor rented-pair
labkit run study.yaml --backend vast --profile rented-pair --dry-run
labkit run study.yaml --backend vast --profile rented-pair --jobs 2
labkit remote status RUN_ID
labkit remote sync RUN_ID
labkit verify RUN_ID
```

For two concurrent experiments on a two-GPU instance, request one GPU per run, set `slots_per_gpu: 1` and `max_parallel: 2` under `resources`, and launch with `--jobs 2`. For one process using both devices request `gpus: 2`. Assert actual array or tensor placement in GPU-only code. Closing the submitting session leaves admitted remote work on the host. Resume from the same project with `labkit remote recover BATCH_ID`, then sync each completed run and verify. See [GPU execution](GPU_EXECUTION.md) and [remote recovery](REMOTE_EXECUTION.md).

## Check a single-GPU quote without renting

Use an existing, appropriately scoped provider credential for discovery. The installed CLI reads `VAST_API_KEY` from its invoking environment. The following search leaves the GPU model open. Its example qualification criteria are one GPU with at least 8192 MB VRAM, provider reliability of at least 0.99 and a 32 GB disk allocation.

```sh
labkit cloud vast offers --count 1 --vram-mb 8192 --reliability 0.99 --disk-gb 32
```

Among returned offers that meet your framework and driver requirements, compare the USD hourly `dph_total` numerically. Check bandwidth prices and image compatibility before selecting the lowest suitable quote. If no qualifying offer has complete prices, leave the plan unsubmitted. To inspect costs for a selected offer, replace `OFFER_ID` and `IMAGE_REFERENCE` below with its numeric ID and your prepared image.

```sh
labkit cloud vast plan --offer OFFER_ID --image IMAGE_REFERENCE --disk-gb 32 \
  --seconds 900 --max-hourly-usd 0.40 --max-total-usd 0.75 --max-concurrent 1 \
  --download-gb 10 --upload-gb 1 --reserve-usd 0.10
labkit cloud vast provision PLAN_ID
```

These example limits request a 15-minute estimate, at most USD 0.40 per running hour, USD 0.75 estimated total and one concurrent paid resource. Adjust the traffic assumptions for the actual image, inputs and outputs. No authorization flag is present. The last command prints the local preview. Record the quote time, offer ID, GPU model/count, VRAM, reliability, quoted rates, estimated total and `PLANNED` state. At this point no instance exists from this plan and no cleanup is due. A quote verifies neither real GPU execution nor provider cleanup; the [financial guide](COST_CONTROLS.md) covers separately authorized rentals.

## Find or plan an instance

```sh
labkit cloud vast offers --gpu RTX_4090 --count 2 --vram-mb 24000 --reliability 0.99 --disk-gb 64
labkit cloud vast offers --gpu RTX_5090 --count 1 --disk-gb 32
labkit cloud vast plan --offer 789 --image registry.example/research:1 --disk-gb 64 \
  --seconds 3600 --max-hourly-usd 1.50 --max-total-usd 2.00 --max-concurrent 1 \
  --download-gb 3 --upload-gb 1 --reserve-usd 0.10
labkit cloud vast leases
```

The offer IDs, rates, GPU models and image names above illustrate the command syntax. Search requests filter rentable, unrented on-demand offers. The adapter checks the returned model, count, per-device VRAM and reliability. Both GPU names with spaces and underscore spellings are accepted. Offers are re-queried for the requested allocation size and rate changes require a fresh plan. Users choose their own image, ideally a registry digest, and their own explicitly prepared software environment. [Vast offer search](https://docs.vast.ai/api-reference/search/search-offers)

`plan` persists a five-minute, single-use preview and does not create an instance. `provision PLAN_ID` without authorization displays the local terms without contacting the provider. To deliberately incur charges for a reviewed dedicated rental, use `labkit cloud vast provision PLAN_ID --authorize-charge PLAN_ID --authorize-deadline-stop`. This authorizes a best-effort stop at the specified wall-clock deadline, including startup time. Make the ordinary existing-instance profile above after the provider reports the new ID and a running state. [Cost controls and cleanup](COST_CONTROLS.md)

## API and implementation scope

The adapter uses the fixed HTTPS origin `console.vast.ai`, a bearer credential and bounded JSON responses. It uses POST offer search, PUT on one selected ask, v1 filtered instance inventory with cursor pagination, and v0 instance inspection, stop and destruction. The creation response identifies the contract with `new_contract`. The current REST interface was chosen to keep the minimal installation independent of the provider SDK and its CLI configuration and retry behavior. The API client issues one HTTPS request per mutation. The project's local journal owns authorization and recovery. No provider-side idempotency or hard budget cap is assumed. [Create instance](https://docs.vast.ai/api-reference/instances/create-instance) · [Paginated inventory](https://docs.vast.ai/api-reference/instances/show-instances) · [Instance management](https://docs.vast.ai/api-reference/instances/manage-instance) · [Instance destruction](https://docs.vast.ai/api-reference/instances/destroy-instance)

A researcher with an independently rented instance can run an opt-in provider smoke check using `labkit cloud vast instances` and `labkit remote doctor rented-pair`, then the verified synthetic experiment in [remote execution](REMOTE_EXECUTION.md). Running workloads and transfers can use billable resources. The acceptance suite uses synthetic provider fixtures exclusively.

To inspect the provider's recorded usage for a managed rental over completed UTC days, run `labkit cloud vast usage PLAN_ID --since 2026-01-01 --until 2026-02-01`. The end date is exclusive. `labkit cloud vast leases` shows the last stored charge observation offline. [Financial authorization and cleanup](COST_CONTROLS.md)
