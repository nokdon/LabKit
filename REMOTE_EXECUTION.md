# Running LabKit over SSH

LabKit runs the ordinary experiment entrypoint in an existing Python environment on the Linux host. The remote host owns the queue, process supervision, GPU admission and attempt receipts. The laptop holds a durable submission record and imports evidence into its normal research store. Draining a single queue root coordinates GPU claims across studies on that host.

## Prepare a host

Install the **same LabKit build** into the chosen remote virtual environment and the local environment. On a server you already operate, prepare its environment explicitly, for example by copying a reviewed wheel and installing it with the environment's Python and your pinned dependency lock. Install your intended JAX or PyTorch build, then run `python -m pip check`. The interpreter must be able to import LabKit in isolated Python mode. The queue root for this execution account needs a local filesystem with working SQLite and file locks, a single host/PID namespace, and space for snapshots, experiment scratch and outputs. Choose an initially empty directory outside your research project and distinct from your home directory. It must be owned by the SSH user, with mode `0700` and an absolute path without symlinks. Use the same root for this user’s studies on the host. A separate account or queue has independent GPU reservations. Leave remote environment setup and dependency installation outside the experiment entrypoint.

Use an OpenSSH alias with a host key verified using an independent fingerprint from the server administrator or console. Point the alias at the existing host, port and your authentication method. Include the verified key in your known-hosts file. A key scan alone cannot establish the host's identity. LabKit uses noninteractive OpenSSH with strict key checking. Profiles and SSH configuration are trusted local configuration.

In the local research directory create `labkit.profiles.json`. All files in the upload lists are relative to that research directory. Here the experiment reads a versioned input and imports one helper.

```json
{
  "gpu-server": {
    "backend": "ssh",
    "host": "research-gpu",
    "python": "/srv/research/venv/bin/python",
    "root": "/srv/research/labkit-queue",
    "files": ["experiments/helper.py"],
    "dependencies": ["requirements.lock"],
    "inputs": ["data/weights.csv"]
  }
}
```

You can specify a local `ssh_config`, `known_hosts` and an integer `port`. The declared data files are copied and hashed. The dependency specification is archived as evidence. Verify that the remote environment actually satisfies it when preparing the host. A path in the experiment that points outside the snapshot requires separate researcher-managed versioning. Review each file in the dry-run manifest. LabKit rejects common sensitive paths and recognizable credential assignments in settings files. The researcher remains responsible for the contents of every selected file.

```sh
labkit backend list
labkit remote doctor gpu-server
```

Verify the wheel's SHA-256 on both machines before installing it. In particular, two different development builds can have the same version string. Doctor compares protocol and package version and reports the interpreter, hostname and visible GPU inventory. The first call enrolls the empty remote root with a persistent queue identity. Subsequent execution checks bind the local submission to that identity. Hardware visibility and an authenticated SSH endpoint are separate from the placement of a numerical array.

## Submit, disconnect and return

Add the following to the normal experiment YAML, preserving its parameters and seeds.

```yaml
execution:
  backend: ssh
  profile: gpu-server
```

```sh
labkit run study.yaml --dry-run
labkit run study.yaml --enqueue
labkit remote dispatch BATCH_ID
labkit remote status --batch BATCH_ID
labkit remote status RUN_ID
labkit logs RUN_ID --follow
```

Dry-run hashes the reviewed snapshot without contacting the host or submitting work. Enqueue persists the exact files and frozen configurations on the laptop. Dispatch uploads missing content, durably admits the design and starts the independent remote drainer. A plain `labkit run study.yaml` does both and returns after host acknowledgement. Local execution retains its synchronous behavior. Unsent batches can be cancelled as a whole with `labkit remote abort-staged BATCH_ID`.

Save the batch and run IDs. For automated retries, choose one 32-character lowercase hexadecimal `--submission-id` for one intended design and reuse it across retries. A new ID requests a new experiment. Reusing an ID with changed bytes, settings or destination is rejected. After submission the laptop and SSH session may close. The host, remote disk and rental must remain available. Consult any provider deadline before disconnecting.

After reopening the laptop, `labkit remote status` and `labkit remote status --batch BATCH_ID` read the cached journal offline. For a dispatched run, `labkit remote status RUN_ID` contacts the host. Locally staged or aborted batches can be inspected without connecting. After a lost submission reply or a dead remote dispatcher, use `labkit remote recover BATCH_ID`. If upload stopped before any submission was attempted, use `labkit remote dispatch BATCH_ID`. A dropped connection yields an uncertain observation. The last observed remote state and synchronization state are separate fields. Check the original queue, host key and stored submission before considering any new experiment.

Use `labkit cancel RUN_ID` to request cancellation on the assigned host. If acknowledgement is lost, reconnect and reconcile. An already committed remote success appears as `AWAITING_SYNC` on the laptop until import verification finishes. Consult `remote_attempts` for assignment, retry history, exit code and timestamps.

## Retrieve and analyze

```sh
labkit remote sync RUN_ID --file checkpoints/state.bin --attempt 1
labkit remote sync RUN_ID
labkit verify RUN_ID
labkit inspect RUN_ID
labkit stats BATCH_ID --metric loss --step last --method mean
```

A selective request returns checked local paths for registered artifacts or checkpoints from a completed attempt. It leaves the run unimported. Full sync reconstructs the original terminal record and all attempts, checks their identity and file bytes, then publishes them to the main project. A retry reuses completed verified files. If a transfer stops inside a file, that file starts again. No live SQLite database travels between hosts. Sync every run in the batch before exporting or computing batch statistics. Reports, plots and verified logs then remain available offline.

A local retry or reproduce command cannot implicitly launch an imported remote experiment on the laptop. To perform a new study, use the retained source and input versions and submit an explicit remote design. For checkpoint-based continuation, retrieve the owned checkpoint, declare it as an input in a new study, and explicitly restore it in the experiment code. Preserve the parent run, attempt and checkpoint digest in that new study's notes or input manifest. The ordinary local checkpoint API is unchanged.

## Use two GPUs

For two independent repetitions at a time set `resources: {gpus: 1, slots_per_gpu: 1, max_parallel: 2, allow_cpu_fallback: false}` and run with `--jobs 2`. For one process needing two physical devices use `gpus: 2` and allocate the tensors explicitly in that process. Use full device UUIDs in inherited multi-device visibility masks. The [GPU example](examples/remote_gpu_probe.py) checks logical placement, numerical values, physical process assignment and both-device visibility when sufficient devices are available. The [GPU guide](GPU_EXECUTION.md) describes memory and concurrency accounting.

For a paid server selected and rented independently, an SSH profile also works. A Vast profile adds validation of the running provider instance and its SSH endpoint. Read the [Vast tutorial](VAST_AI.md) and [financial controls](COST_CONTROLS.md) before using any rented host. Local or remote experiment completion does not terminate billing.

## Retention and recovery limits

Before upgrading an SSH client or host from the 0.2 development build, finish and fully sync its outstanding batches using the original matching builds. Upgrade the laptop and host together for new work. Keep the original wheel and quiescent project backup for unfinished development batches. A development manifest continues to identify its original runtime. Apply the same rule to outstanding Modal plans and use an image with the stable build for new batches.

Retain the remote root until you have synced, verified and backed up all intended records, including failed attempts. LabKit never purges its remote run files or checkpoints automatically. Keep the laptop's complete quiescent project together, including its hidden queue, remote catalog, financial records and content stores. A missing queue identity, divergent admission history, failed file verification or an unreachable server requires investigation. LabKit leaves the evidence visible and refuses to certify an incomplete transfer. Host loss can destroy scientific work that has never been synchronized.

Each remote attempt has a private copy of the selected files in its working directory. Relative scratch filenames can be reused by independent runs. Register every output that needs to survive a host or instance deletion. Unregistered workspaces stay on the host. A full synchronization covers the original attempt metadata, console logs, SDK evidence and registered outputs. The paid destruction workflow also requires the operator to confirm they have preserved out-of-band files.
