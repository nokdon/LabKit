"""Compile a report built from the published tutorial in an unmodified article."""

import re
import shutil
import subprocess
from pathlib import Path

import pytest

from labkit import config, execution
from labkit.reporting import export
from labkit.visualization import plot_runs


@pytest.mark.skipif(
    shutil.which("pdflatex") is None, reason="requires the local pdflatex executable"
)
def test_tutorial_report_fits_standard_article(tmp_path):
    examples = Path(__file__).resolve().parents[2] / "examples"
    (tmp_path / "examples").mkdir()
    for name in ("monte_carlo.yaml", "monte_carlo.py"):
        shutil.copyfile(examples / name, tmp_path / "examples" / name)
    design = config.load(tmp_path / "examples" / "monte_carlo.yaml", tmp_path)
    batch = execution.submit(tmp_path, design.runs())
    execution.drain(tmp_path, batch_id=batch, jobs=2)
    ids = [r["id"] for r in execution.list_runs(tmp_path, batch)]
    figure = tmp_path / "area.svg"
    plot_runs(tmp_path, ids, kind="box", metric="area", output=figure)
    out = tmp_path / "study.tex"
    export(
        tmp_path,
        batch,
        output=out,
        format="latex",
        metric="area",
        step="last",
        methods=["mean", "t_ci"],
        figures=[figure],
    )
    tex = out.read_text()
    assert all(ident in tex for ident in ids)
    assert "R8/1" in tex
    (tmp_path / "article.tex").write_text(
        r"\documentclass{article}\begin{document}\input{study}\end{document}"
    )
    proc = subprocess.run(
        [
            "pdflatex",
            "-no-shell-escape",
            "-halt-on-error",
            "-interaction=nonstopmode",
            "article.tex",
        ],
        cwd=tmp_path,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        timeout=40,
    )
    assert proc.returncode == 0, proc.stdout[-2000:]
    log = (tmp_path / "article.log").read_text()
    overfull = [float(pt) for pt in re.findall(r"Overfull \\hbox \(([\d.]+)pt", log)]
    assert max(overfull, default=0) <= 0.5, overfull
    assert (tmp_path / "article.pdf").read_bytes().startswith(b"%PDF-")
