"""Gradient descent on the tutorial objective f(x) = x²/2."""

import json

from labkit import Experiment

with Experiment.from_environment() as exp:
    x = float(exp.config["initial_x"])
    for step in range(31):
        exp.log(step=step, metrics={"objective": x * x / 2})
        if step < 30:
            x -= exp.config["learning_rate"] * x
    exp.save_artifact("point.json", json.dumps({"x": x}))
