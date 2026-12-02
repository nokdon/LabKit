# Python installation and compatibility checks

Independent local verification used two newly created virtual environments on Fedora Linux x86-64, kernel 6.16.7-100.fc41, glibc 2.40 and SQLite 3.46.1. Both interpreters used the system default SQLite JSON functions. The fixed-set queue worker uses `json_each` to keep its admission and exit-status scope consistent during concurrent enqueues.

| Interpreter | PyYAML | NumPy | SciPy | Matplotlib | pytest | Full suite |
| --- | --- | --- | --- | --- | --- | --- |
| CPython 3.11.14 | 6.0.4 | 2.4.6 | 1.17.1 | 3.11.2 | 9.2.0 | 152 passed in 25.62 s |
| CPython 3.12.12 | 6.0.4 | 2.5.5 | 1.18.1 | 3.11.2 | 9.2.0 | 152 passed in 28.36 s |

Both environments installed the package and its analysis/test extras in editable mode, without system site packages. Dependency wheels were installed first. The editable build then ran locally with `--no-index --no-build-isolation`. Both installed dependency sets passed `python -m pip check`.

Full local tests included the loopback dashboard endpoint, subprocess execution and crashes, scientific comparisons, plots, native LaTeX report compilation and mocked GPUs. Both full suites also exercised contradictory batch concurrency limits and simulated disk exhaustion during frozen configuration and artifact manifest publication. CPU-only CLI smoke runs independently copied the Monte Carlo tutorial into two fresh directories outside the source tree. The installed `labkit` executable validated and completed all eight runs on each interpreter. Both `stats --metric area --step last --method mean` invocations returned groups of four observations with means 3.14 and 3.1374.

## Repeat from a checkout

Set `PYTHON` to the desired Linux interpreter, for example `python3.11`.

```bash
PYTHON=python3.11
"$PYTHON" -m venv .venv-compat
.venv-compat/bin/python -m pip install -e '.[test,analysis]'
.venv-compat/bin/python -m pip check
OPENBLAS_NUM_THREADS=1 .venv-compat/bin/python -m pytest -q
.venv-compat/bin/labkit validate examples/monte_carlo.yaml --preview
.venv-compat/bin/labkit run examples/monte_carlo.yaml
```

The suite needs localhost binding for HTTP checks. The LaTeX compilation test uses a local pdflatex executable when available. Hardware CUDA verification is reported separately in the final report. These compatibility runs exercise the enumerated Linux interpreters and package versions.
