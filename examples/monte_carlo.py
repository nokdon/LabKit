"""Estimate the unit disk area from independent uniform points in a quadrant."""

import random

from labkit import Experiment

with Experiment.from_environment() as exp:
    rng = random.Random(exp.seed)
    n = exp.config["sample_size"]
    inside = sum(rng.random() ** 2 + rng.random() ** 2 <= 1 for _ in range(n))
    exp.log(step=n, metrics={"area": 4 * inside / n})
