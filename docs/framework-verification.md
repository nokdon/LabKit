# CPU framework verification

Four real Python experiment processes completed successfully through the installed LabKit 0.1.0 CLI on Linux x86-64, CPython 3.13.7. Each process loaded its selected library, computed a six-element vector dot product, checked it against Python integer arithmetic, and recorded a scalar with the SDK. No accelerator was allocated. [Experiment entrypoint](../examples/framework_cpu.py) · [Experiment configuration](../examples/framework_cpu.yaml)

| Library | Installed version | Operation executed | Run ID |
| --- | --- | --- | --- |
| NumPy | 2.5.5 | `numpy.dot` over a binary64 CPU array | `4bd96326b9b74c39b0bf929e11e5a19e` |
| SciPy | 1.18.1 | Double-precision BLAS `scipy.linalg.blas.ddot` | `30ec8eba3ce3456ba7559c08c5070071` |
| JAX / jaxlib | 0.12.1 / 0.12.1 | `jax.jit(jnp.vdot)` on CPU, followed by `block_until_ready()` and actual output-device inspection | `37c908395638465c9b673412b70603e1` |
| PyTorch | 2.15.0+cpu | `torch.dot` on CPU tensors, followed by output-device inspection | `d007da9f4be84bc9a9180f4042bde804` |

The seed was 17. The script generated `[17, 14, 26, 10, 12, 28]` with a local Python random generator so every library received the same values. All runs returned 2189.0. In each process, the SDK reported zero allocated GPUs, the environment contained `CUDA_VISIBLE_DEVICES=""`, and a one-byte read from standard input returned EOF. The spec explicitly set `JAX_PLATFORMS=cpu`. PyTorch's `torch.version.cuda` was null. The batch ID was `571f93df29ee4c8ebe0224369f90ee88`. All exit codes were zero and every captured stderr file was empty.

The recorded SDK metric line was identical in all four attempts.

```json
{"step":0,"metrics":{"dot":2189.0}}
```

The stdout record for each process matched the attempt's saved SDK metadata. The JAX and PyTorch records are reproduced below.

```jsonl
{"CUDA_VISIBLE_DEVICES": "", "device": "cpu", "dot": 2189.0, "framework": "jax", "input": [17, 14, 26, 10, 12, 28], "jaxlib": "0.12.1", "python": "3.13.7", "seed": 17, "stdin": "EOF", "version": "0.12.1"}
{"CUDA_VISIBLE_DEVICES": "", "cuda_build": null, "device": "cpu", "dot": 2189.0, "framework": "torch", "input": [17, 14, 26, 10, 12, 28], "python": "3.13.7", "seed": 17, "stdin": "EOF", "version": "2.15.0+cpu"}
```

Running `labkit reproduce` against the JAX and PyTorch runs created new runs `6933e90607b24d5394605145df17ef8c` and `015444511e6b4c0abc9bfc64aa3632c6`, respectively. Both reproduced the step-zero observation and returned empty configuration and environment differences. This check covers the stated CPU package versions and the tested operations. GPU kernels, device collectives, distributed training and broader floating-point reproducibility require separate tests.

## Repeat from the repository root

Use an isolated Python 3.13 environment. The Torch command below restricts wheel resolution to the official CPU index. JAX and jaxlib use the ordinary CPU installation from PyPI. The tested environment passed `pip check`. [JAX installation](https://docs.jax.dev/en/latest/installation.html) · [Official PyTorch CPU wheels](https://download.pytorch.org/whl/cpu/torch/)

```sh
python3.13 -m venv .venv-framework
source .venv-framework/bin/activate
python -m pip --isolated install --index-url https://pypi.org/simple . \
  'jax==0.12.1' 'jaxlib==0.12.1' 'numpy==2.5.5' 'scipy==1.18.1'
python -m pip --isolated install --index-url https://download.pytorch.org/whl/cpu \
  'torch==2.15.0+cpu'
python -m pip check
labkit init
labkit validate examples/framework_cpu.yaml
labkit run examples/framework_cpu.yaml
```

Use the newly printed run IDs with `labkit logs RUN_ID`, `labkit inspect RUN_ID`, and `labkit reproduce RUN_ID`. A device mismatch, nonempty GPU mask, unexpected input stream, or incorrect scalar causes the experiment to fail. The four CPU packages are only needed for this particular example.
