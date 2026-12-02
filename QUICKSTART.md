# Five-minute CPU experiment

Use Linux and Python 3.11–3.13. Start in the extracted LabKit source directory. The base install uses PyYAML. The analysis extra installs scientific wheels for intervals, bootstrap and figures.

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install '.[analysis]'
labkit init
labkit doctor
labkit validate examples/monte_carlo.yaml --preview
labkit run examples/monte_carlo.yaml
```

The example draws independent uniform point sets from four explicit seeds for each of two sample sizes. Its metric estimates the area of the unit disk, whose area is π. Each output row includes an ID and a final state. The batch ID groups all eight runs. Select the IDs from the JSON, or use the walkthrough below to capture them automatically.

```bash
labkit status
labkit stats BATCH_ID --metric area --step last --method mean --method t_ci
labkit inspect RUN_ID
labkit logs RUN_ID
labkit reproduce RUN_ID
labkit compare RUN_ID OTHER_RUN_ID
labkit export BATCH_ID --format latex --output area.tex --metric area --step last --method mean
labkit plot RUN_ID OTHER_RUN_ID --metric area --kind scatter --output area.svg
labkit dashboard
```

Open the loopback address printed by the dashboard. Use another terminal to inspect a busy queue. The dispatcher writes admission progress to standard error. Structured CLI results go to standard output. Report and figure destinations must be new filenames.

## Run the whole example without editing IDs

```bash
python examples/walkthrough.py
```

This submits the disk-area and optimization exercises, records an intentional failure, resumes from its checkpoint, reproduces one successful run, and writes figures and reports beneath the printed directory. Each invocation gets fresh run IDs. Add `--gpu` to run the local CUDA memory demonstration on eligible NVIDIA hardware.

## Use an existing project

Install LabKit into the environment that already runs your algorithm, for example `python -m pip install /path/to/labkit`. In your research project add an experiment YAML and a small Python entrypoint. The script runs with your configured working directory, from the same Python environment as LabKit. The package does not seed a framework or choose numerical settings. Set the algorithm's RNGs explicitly.

```python
from labkit import Experiment
from my_algorithm import evaluate

with Experiment.from_environment() as exp:
    score = evaluate(seed=exp.seed, **exp.config)
    exp.log(step=0, metrics={"score": score})
```

```yaml
name: evaluation
entrypoint: evaluate_once.py
parameters: {iterations: 100}
seeds: [13, 61, 89]
metrics: [score]
```

Run `labkit validate study.yaml` and `labkit run study.yaml` from that project. Use `labkit --project /path/to/project ...` from elsewhere. An ordinary script can use only its stdout, exit code, and environment variables for integration. Declaring a required metric or artifact makes publication of that output part of success.

## Queue and recovery

```bash
labkit run study.yaml --enqueue
labkit queue
labkit work --batch BATCH_ID --jobs 2
labkit cancel RUN_ID
labkit recover
labkit retry RUN_ID
labkit retry RUN_ID --resume REGISTERED_NAME
```

Stopping a dispatcher leaves admitted supervisors to finish. Running `work` later dispatches pending work. A lost supervisor is reconciled as INTERRUPTED. Explicit retry keeps the original attempts. An explicit resume passes a checked file to the script. The script must know how to consume it.

The optional [framework example](examples/framework_cpu.yaml) runs the same finite vector calculation through NumPy, SciPy, JAX and PyTorch. Install the selected frameworks in a separate research environment before running this example. The [framework compatibility record](docs/framework-verification.md) lists the versions exercised.

## Move that study to a server

Install this candidate and the study dependencies in a dedicated Python environment on an existing Linux server. Verify its SSH host key, configure a local OpenSSH alias and create the project profile shown in the [remote tutorial](REMOTE_EXECUTION.md). Retain the local YAML and seeds.

```bash
labkit remote doctor gpu-server
labkit run study.yaml --backend ssh --profile gpu-server --dry-run
labkit run study.yaml --backend ssh --profile gpu-server --jobs 2
labkit remote status RUN_ID
labkit remote sync RUN_ID
labkit verify RUN_ID
```

Record the batch ID and the individual run IDs from submission. The client can exit after admission. After a connection failure, reopen the same project and run `labkit remote recover BATCH_ID`. Sync every run before requesting batch statistics. Source, input and dependency selections, data retention and an example two-device sweep are in the [remote tutorial](REMOTE_EXECUTION.md). Existing Vast rentals use the [Vast.ai guide](VAST_AI.md). For an asynchronous batch on pre-existing Modal infrastructure, see the [Sandbox tutorial and acceptance limits](SERVERLESS.md).
