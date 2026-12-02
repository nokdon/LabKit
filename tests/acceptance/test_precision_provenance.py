"""Public execution/analysis regression, including installations without JAX."""

import pytest

from labkit import config, execution, results, tracking


def test_inherited_jax_precision_is_visible_and_incompatible_groups_are_rejected(
    tmp_path, monkeypatch
):
    (tmp_path / "gap.py").write_text(
        "import os, struct\n"
        "from labkit import Experiment\n"
        "with Experiment.from_environment() as e:\n"
        "    typ = 'd' if os.environ['JAX_ENABLE_X64'] == 'true' else 'f'\n"
        "    x = struct.unpack(typ, struct.pack(typ, 2**24+1))[0]\n"
        "    e.log(metrics={'gap': x-2**24})\n"
    )
    plan = config.plan(
        {"name": "precision", "entrypoint": "gap.py", "seeds": [1, 2]}, tmp_path
    )
    batch = execution.submit(tmp_path, plan.runs())
    runs = execution.list_runs(tmp_path, batch)
    for row, mode in zip(runs, ["true", "false"], strict=True):
        monkeypatch.setenv("JAX_ENABLE_X64", mode)
        execution.drain(tmp_path, run_id=row["id"])
    comparison = results.compare_runs(tmp_path, runs[0]["id"], runs[1]["id"])
    assert comparison["left"]["latest_observed"]["gap"]["value"] == 1
    assert comparison["right"]["latest_observed"]["gap"]["value"] == 0
    assert comparison["environment_diff"]["/execution_variables/JAX_ENABLE_X64"] == {
        "left": "true",
        "right": "false",
    }
    with pytest.raises(ValueError, match="environment|software"):
        results.batch_analysis(tmp_path, batch, metric="gap", step=0, methods=["mean"])


def test_absent_precision_setting_is_distinct_from_unrecorded_legacy_setting(
    tmp_path, monkeypatch
):
    monkeypatch.delenv("JAX_ENABLE_X64", raising=False)
    (tmp_path / "entry.py").write_text("pass\n")
    record = tracking.capture_environment(tmp_path, {"entrypoint": "entry.py"}, {})
    variables = record["execution_variables"]
    assert variables["JAX_ENABLE_X64"] is None
    legacy = {key: value for key, value in variables.items() if key != "JAX_ENABLE_X64"}
    assert tracking.environment_diff(legacy, variables) == {
        "/JAX_ENABLE_X64": {"right": None}
    }
