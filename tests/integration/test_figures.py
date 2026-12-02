import hashlib
import json
from pathlib import Path

import pytest

from labkit import execution, visualization
from labkit.config import plan


@pytest.fixture(scope="module")
def observed(tmp_path_factory):
    root = tmp_path_factory.mktemp("observed")
    script = root / "experiment.py"
    script.write_text(
        "from labkit import Experiment\n"
        "with Experiment.from_environment() as exp:\n"
        "    for step in (1, 2):\n"
        "        exp.log(step=step, metrics={'yield': exp.config['a'] + exp.config['b'] + exp.seed + step})\n"
    )
    spec = {
        "name": "fixture",
        "entrypoint": script.name,
        "metrics": ["yield"],
        "seeds": [2, 4, 8],
        "sweep": {"a": [10, 20], "b": [1, 2]},
        "resources": {"max_parallel": 4},
    }
    batch = execution.submit(root, plan(spec, root).runs())
    execution.drain(root, batch_id=batch, jobs=4)
    runs = execution.list_runs(root, batch)
    assert all(r["state"] == "SUCCEEDED" for r in runs)
    return root, [r["id"] for r in runs]


@pytest.mark.parametrize(
    "kind,ext",
    [
        ("line", "png"),
        ("scatter", "svg"),
        ("convergence", "pdf"),
        ("histogram", "svg"),
        ("box", "png"),
        ("violin", "pdf"),
        ("ecdf", "png"),
        ("band", "svg"),
        ("sensitivity", "png"),
        ("heatmap", "svg"),
    ],
)
def test_export_provenance_and_selected_outputs(observed, tmp_path, kind, ext):
    root, ids = observed
    kwargs = {}
    selected = ids[:3]
    if kind == "band":
        kwargs = {"interval": "t_ci"}
    if kind == "heatmap":
        selected = ids
        kwargs = {"aggregate": "mean", "parameter": "a", "parameter_y": "b"}
    if kind == "sensitivity":
        selected = ids[:6]
        kwargs = {"aggregate": "mean", "parameter": "b"}
    out = tmp_path / f"result.{ext}"
    summary = visualization.plot_runs(
        root,
        selected,
        metric="yield",
        kind=kind,
        output=out,
        ylabel="Output (units)",
        width=5,
        dpi=80,
        **kwargs,
    )
    assert summary["runs"] == selected
    raw = out.read_bytes()
    if ext == "png":
        assert raw.startswith(b"\x89PNG\r\n")
    elif ext == "pdf":
        assert raw.startswith(b"%PDF-")
    else:
        assert b"<svg" in raw
    info = json.loads(Path(summary["manifest"]).read_text())
    assert info["axis_labels"][1] == "Output (units)"
    assert info["image_sha256"] == hashlib.sha256(raw).hexdigest() == summary["sha256"]
    assert {r["run_id"] for r in info["runs"]} == set(selected)
    assert info["runs"][0]["points"][-1] == [2, 15]
    if kind == "band":
        assert info["derived"][0]["mean"] == pytest.approx([16 + 2 / 3, 17 + 2 / 3])
    if kind == "heatmap":
        assert all(cell["n"] == 3 for cell in info["derived"])


@pytest.mark.parametrize(
    "kind,opts,match",
    [
        ("band", {}, "select"),
        ("band", {"interval": "t_ci"}, "two independent"),
        ("histogram", {"yscale": "log"}, "linear"),
        ("line", {"step": 1}, "all recorded"),
        ("violin", {}, "two distinct"),
        ("heatmap", {"aggregate": "mean", "parameter": "a"}, "distinct"),
        ("sensitivity", {"parameter": "a"}, "explicit aggregate"),
    ],
)
def test_error_before_publication(observed, tmp_path, kind, opts, match):
    root, ids = observed
    out = tmp_path / "plot.pdf"
    with pytest.raises(ValueError, match=match):
        visualization.plot_runs(
            root, ids[:1], metric="yield", kind=kind, output=out, **opts
        )
    assert list(tmp_path.iterdir()) == []


def test_prevent_overwrite_and_empty_grid(observed, tmp_path):
    root, ids = observed
    out = tmp_path / "result.pdf"
    out.write_bytes(b"keep")
    with pytest.raises(FileExistsError):
        visualization.plot_runs(root, ids, metric="yield", kind="line", output=out)
    assert out.read_bytes() == b"keep"
    with pytest.raises(ValueError, match="complete grid"):
        visualization.plot_runs(
            root,
            ids[3:],
            metric="yield",
            kind="heatmap",
            output=tmp_path / "other.pdf",
            parameter="a",
            parameter_y="b",
            aggregate="mean",
        )


def test_explicit_step_and_storage_guard(observed, tmp_path):
    root, ids = observed
    with pytest.raises(ValueError, match="no requested observation"):
        visualization.plot_runs(
            root,
            ids,
            metric="yield",
            kind="histogram",
            step=999,
            output=tmp_path / "x.pdf",
        )
    with pytest.raises(ValueError, match="outside tracking"):
        visualization.plot_runs(
            root, ids, metric="yield", kind="line", output=root / ".labkit" / "x.pdf"
        )


@pytest.mark.parametrize("kind", ["ecdf", "box", "violin", "histogram", "band"])
def test_group_labels_identify_parameters_and_counts(observed, tmp_path, kind):
    root, ids = observed
    opts = {"interval": "t_ci"} if kind == "band" else {}
    out = tmp_path / "groups.svg"
    summary = visualization.plot_runs(
        root, ids[:6], metric="yield", kind=kind, output=out, **opts
    )
    manifest = json.loads(Path(summary["manifest"]).read_text())
    for i, group in enumerate(manifest["derived"], 1):
        assert f"b={i}" in group["label"] and "n=3" in group["label"]
        assert group["label"] in out.read_text()


def test_numeric_factor_levels_that_render_identically():
    rows = [
        {
            "batch_id": "b",
            "run_id": str(i),
            "profile_sha256": "p",
            "seed": 1,
            "points": [[0, 1]],
            "config": {"parameters": {"a": 2**54 + i}, "seed": 1},
        }
        for i in [0, 1]
    ]
    with pytest.raises(ValueError, match="same numeric plot coordinate"):
        visualization._factors(None, rows, {"kind": "sensitivity", "parameter": "a"})
