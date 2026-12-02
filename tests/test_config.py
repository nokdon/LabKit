import pytest

from labkit.config import ConfigError, load, plan


@pytest.fixture
def spec(tmp_path):
    (tmp_path / "main.py").touch()
    return dict(name="power", entrypoint="main.py")


def test_grid(spec, tmp_path):
    grid = plan(
        dict(spec, seeds=20, sweep={"n": [1, 2, 3, 4], "x": [1, 2, 3, 4], "a": [1, 2]}),
        tmp_path,
    )
    assert grid.count == 640
    runs = list(grid.runs())
    assert [r["seed"] for r in runs[:21]] == list(range(20)) + [0]
    assert len({(tuple(r["parameters"].items()), r["seed"]) for r in runs}) == 640
    with pytest.raises(ConfigError, match="limit"):
        list(grid.runs(max_runs=639))


@pytest.mark.parametrize(
    "extra",
    [
        {"seeds": True},
        {"seeds": [2, 2]},
        {"seeds": []},
        {"seeds": 0},
        {"entrypoint": "../main.py"},
        {"resources": {"gpuz": 1}},
        {"resources": {"gpus": 0.1}},
        {"resources": {"allow_cpu_fallback": 1}},
        {"params": {}},
        {"timeout": float("nan")},
        {"parameters": {"x": float("inf")}},
        {"sweep": {"x": [1, 1]}},
        {"sweep": {"x": []}},
        {"combinations": [{}, {}]},
        {"sweep": {}, "combinations": [{}]},
        {"env": {"LABKIT_CONFIG": "x"}},
        {"env": {"ACCESS_TOKEN": "test"}},
        {"artifacts": ["../foo"]},
    ],
)
def test_invalid(spec, tmp_path, extra):
    with pytest.raises(ConfigError):
        plan({**spec, **extra}, tmp_path)


@pytest.mark.parametrize(
    "bad", ["x: a\nx: b", "a: &x [1]\nb: *x", "1: a", "!!python/tuple [1]"]
)
def test_strict_yaml(tmp_path, bad):
    path = tmp_path / "test.yml"
    path.write_text(bad)
    with pytest.raises(ConfigError):
        load(path, tmp_path)


def test_combinations(spec, tmp_path):
    design = plan(
        dict(
            spec,
            parameters={"baseline": 1},
            combinations=[{"x": 0}, {"x": 2}],
            seeds=[7, 8],
        ),
        tmp_path,
    )
    runs = list(design.runs())
    assert [(r["parameters"]["x"], r["seed"]) for r in runs] == [
        (0, 7),
        (0, 8),
        (2, 7),
        (2, 8),
    ]
    runs[0]["parameters"].clear()
    assert runs[1]["parameters"] == {"baseline": 1, "x": 0}


def test_unrepresentable_nonzero_yaml_float_is_rejected(tmp_path, spec):
    path = tmp_path / "small.yml"
    path.write_text(
        "name: tiny\nentrypoint: main.py\nparameters: {tolerance: 1e-500}\n"
    )
    with pytest.raises(ConfigError, match="below binary64"):
        load(path, tmp_path)
