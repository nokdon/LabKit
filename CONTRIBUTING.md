# Contributing and verification

Develop on a local Linux filesystem with Python 3.11 or later. Use an isolated environment and install `python -m pip install -e '.[test,analysis]'`. Run `python -m pytest -q`. HTTP integration tests require permission to open a transient listener on 127.0.0.1. GPU policy tests use synthetic inventory. The hardware example is a separate opt-in command.

Use the documented configuration, SDK and storage contracts as compatibility surfaces. An execution-state change needs a regression that crosses the process or transaction boundary it affects. Statistical changes need a mathematical reference and tests for missing, insufficient and ill-conditioned data. Keep scientific methodology opt-in. Maintain separate original-author and reviewer verification for changes that affect evidence or execution.

To extend local execution, begin with the gated process contract in worker.py and the admission rules in execution.py. A different transport also needs a durable worker identity, remote reservation ownership, cancellation acknowledgements and verified artifact transfer. A transport that launches a command alone cannot implement recoverable remote jobs.

To add a metric export or visualization, resolve results through results.py and tracking.py. Preserve attempt state, seed, selection, observation step and source run ID. Update the matching user documentation and independent verification tests.
