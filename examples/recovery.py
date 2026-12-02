"""A deterministic failure on a fresh start and completion after explicit resume."""

from labkit import Experiment

with Experiment.from_environment() as exp:
    if exp.resume_path is None:
        exp.save_checkpoint("progress.txt", "8")
        raise RuntimeError("Tutorial failure after registering progress.txt")
    completed = int(exp.resume_path.read_text())
    exp.log(step=completed + 1, metrics={"finished": 1})
