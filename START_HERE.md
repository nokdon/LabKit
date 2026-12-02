# Start here

LabKit runs Python experiments on Linux with Python 3.11–3.13. Local execution is ready in the tested environment. SSH is ready after qualifying your host. Vast.ai and Modal are experimental for paid execution. See the [release decisions](RELEASE_FINAL.md).

## Run locally

From the extracted LabKit source, create an environment and run the CPU example.

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install '.[analysis]'
labkit validate examples/monte_carlo.yaml --preview
labkit run examples/monte_carlo.yaml
```

In an existing project, install LabKit into the environment you already use. Keep the algorithm in an ordinary Python file. Use `Experiment.from_environment()` to read `exp.seed` and `exp.config`, then record observations with `exp.log`. The YAML names the entrypoint, parameters, seeds and expected outputs. The [integration example](QUICKSTART.md#use-an-existing-project) shows both files.

## Use an existing Linux GPU server over SSH

Install the same LabKit wheel and your scientific dependencies on the server. The GPU probe needs CUDA-enabled PyTorch in that interpreter. Verify the host key independently and configure an OpenSSH alias. Add the interpreter and a private queue directory to the project profile. Omit the example's `files`, `dependencies` and `inputs` lists for this self-contained probe. Consult the [SSH profile example](REMOTE_EXECUTION.md#prepare-a-host).

Run the two-seed PyTorch probe to qualify device placement. Each process requires one GPU and checks the device of the calculated tensor. Expect 2456 for seed 3 and 6424 for seed 11. Run these commands from the LabKit source directory or copy the example and its YAML into your project with the same relative paths.

```sh
labkit remote doctor gpu-server
labkit run examples/acceptance_gpu.yaml --backend ssh --profile gpu-server --dry-run
labkit run examples/acceptance_gpu.yaml --backend ssh --profile gpu-server
```

Save the returned batch and run IDs. You can disconnect after admission. Later, recover using the original project and batch ID. If staging completed before any submission, use `labkit remote dispatch BATCH_ID`.

```sh
labkit remote recover BATCH_ID
labkit remote status RUN_ID
labkit logs RUN_ID
labkit remote sync RUN_ID
labkit verify RUN_ID
```

Repeat full sync and verification for every run. Synced outputs include registered artifacts and checkpoints. For this probe, retrieve just the checkpoint from a completed attempt with `labkit remote sync RUN_ID --file checkpoints/state.json --attempt 1`. Repeating full sync preserves the original attempts. If the host is unreachable, keep the same batch and check the connection and pinned host identity. See [recovery and retention](REMOTE_EXECUTION.md#retention-and-recovery-limits).

## Preview cloud execution

- **Vast.ai.** With authorized account access, `labkit cloud vast instances` lists existing instances and `labkit cloud vast offers --count 1` previews single-GPU offers. Configure a `vast` profile for a running instance you are authorized to use. Then use the SSH workflow above with `--backend vast --profile PROFILE`. Review the rental quote separately from the study. Sync and verify every run before requesting destruction of a dedicated LabKit rental. Check the provider inventory and billing for compute, storage and transfer charges. An existing shared rental stays under its owner's control. [Vast.ai tutorial](VAST_AI.md)
- **Modal Sandbox.** Configure an existing App, immutable Image and Volume v2. The image must already contain the matching LabKit build and CUDA-enabled PyTorch for this probe. Run `labkit run examples/acceptance_gpu.yaml --backend modal --profile PROFILE` to stage the batch locally. `labkit cloud modal authorize BATCH_ID` without charge flags previews the limits. For a separately approved workload, reconcile the original Sandbox ID and collect results after compute ends. Release the local slot only after reviewing the archive and accepting any retained Volume charges. Check Modal's own inventory and billing. [Modal tutorial](SERVERLESS.md)

The default budget is zero. Before either paid workflow, review the exact resource, rates, maximum runtime, startup, storage, network and cleanup costs. Obtain explicit authority for the named operation. Use the provider console to confirm cleanup after a dropped acknowledgement. Local estimates do not cap provider billing. [Financial controls](COST_CONTROLS.md)

## Inspect and export

```sh
labkit status --batch BATCH_ID
labkit inspect RUN_ID
labkit verify RUN_ID
labkit compare RUN_ID OTHER_RUN_ID
labkit stats BATCH_ID --metric sum_squares --step last --method mean
labkit export BATCH_ID --format csv --output results.csv
labkit dashboard
```

Use the metric `area` for the CPU walkthrough. Batch statistics and exports require the full remote cohort. The dashboard prints a read-only loopback URL and shows the latest recorded connection and sync status. For checkpoint restoration and older evidence, see [reproducibility](REPRODUCIBILITY.md).
