"""Run the published examples through the installed CLI and generate attributable outputs."""

import argparse
import json
import subprocess
import sys
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--gpu",
        action="store_true",
        help="also require and exercise one local NVIDIA GPU",
    )
    parser.add_argument(
        "--project", type=Path, default=Path(__file__).resolve().parents[1]
    )
    project = (args := parser.parse_args()).project.resolve()

    def cli(*command, code=0):
        proc = subprocess.run(
            [
                sys.executable,
                "-m",
                "labkit",
                "--project",
                str(project),
                *map(str, command),
            ],
            text=True,
            stdout=subprocess.PIPE,
        )
        if proc.returncode != code:
            raise RuntimeError(
                f"labkit {command} exited {proc.returncode}: {proc.stdout}"
            )
        return json.loads(proc.stdout)

    cli("init")
    study = cli("run", "examples/monte_carlo.yaml")
    batch = study["batch_id"]
    ids = [r["id"] for r in study["runs"]]
    report = project / ".labkit" / "reports" / batch
    report.mkdir(parents=True)
    stats = cli(
        "stats",
        batch,
        "--metric",
        "area",
        "--step",
        "last",
        "--method",
        "mean",
        "--method",
        "t_ci",
    )
    figure = report / "area.svg"
    cli("plot", *ids, "--metric", "area", "--kind", "box", "--output", figure)
    selected = [
        "--metric",
        "area",
        "--step",
        "last",
        "--method",
        "mean",
        "--method",
        "t_ci",
    ]
    for fmt, suffix in (("latex", "tex"), ("markdown", "md"), ("json", "json")):
        cli(
            "export",
            batch,
            "--output",
            report / f"study.{suffix}",
            "--format",
            fmt,
            *selected,
            "--figure",
            figure,
        )
    cli("export", batch, "--output", report / "observations.csv", "--format", "csv")
    reproduction = cli("reproduce", ids[0])
    contrast = cli(
        "contrast",
        "--left",
        *ids[:4],
        "--right",
        *ids[4:],
        "--metric",
        "area",
        "--step",
        "last",
        "--design",
        "paired",
        "--method",
        "mean_difference",
    )
    optimization = cli("run", "examples/optimization.yaml")
    cli(
        "plot",
        *[r["id"] for r in optimization["runs"]],
        "--metric",
        "objective",
        "--kind",
        "convergence",
        "--yscale",
        "log",
        "--output",
        report / "optimization.pdf",
    )
    failure = cli("run", "examples/recovery.yaml", code=1)["runs"][0]
    resumed = cli("retry", failure["id"], "--resume", "progress.txt")
    outcome = dict(
        batch_id=batch,
        run_ids=ids,
        statistics=stats,
        paired=contrast,
        reproduced=reproduction,
        optimization=optimization,
        recovery=dict(
            id=failure["id"], attempts=[a["state"] for a in resumed["attempts"]]
        ),
    )
    if args.gpu:
        outcome["gpu"] = cli("run", "examples/gpu.yaml")
    (report / "walkthrough.json").write_text(json.dumps(outcome, indent=2) + "\n")
    print(report)


if __name__ == "__main__":
    main()
