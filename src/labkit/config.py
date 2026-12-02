"""Validate literal, local experiment designs and enumerate resolved runs."""

from __future__ import annotations

import copy
import itertools
import json
import math
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterator

import yaml


class ConfigError(ValueError):
    """A researcher-correctable error in the experiment definition."""


class _Loader(yaml.SafeLoader):
    def compose_node(self, parent, index):
        event = self.peek_event()
        if getattr(event, "tag", None):
            raise ConfigError(
                f"line {event.start_mark.line + 1}: explicit YAML type tags are unsupported"
            )
        if isinstance(event, yaml.AliasEvent) or getattr(event, "anchor", None):
            raise ConfigError(
                f"line {event.start_mark.line + 1}: YAML anchors and aliases are unsupported"
            )
        return super().compose_node(parent, index)

    def construct_mapping(self, node, deep=False):
        result = {}
        for key_node, value_node in node.value:
            key = self.construct_object(key_node, deep=True)
            if type(key) is not str or not key or key in result:
                raise ConfigError(
                    f"line {key_node.start_mark.line + 1}: expected a unique nonempty text key, got {key!r}"
                )
            result[key] = self.construct_object(value_node, deep=deep)
        return result


# PyYAML's legacy implicit types turn 1e-4 into text and 012 into octal.
# Use the YAML 1.2 core numeric and boolean spellings for untagged scalars.
_REPLACED = {"bool", "int", "float", "timestamp"}
_Loader.yaml_implicit_resolvers = {
    key: [
        (tag, pattern)
        for tag, pattern in entries
        if tag.split(":")[-1] not in _REPLACED
    ]
    for key, entries in yaml.SafeLoader.yaml_implicit_resolvers.items()
}
_Loader.add_implicit_resolver(
    "tag:yaml.org,2002:bool",
    re.compile(r"^(?:true|True|TRUE|false|False|FALSE)$"),
    list("tTfF"),
)
_Loader.add_implicit_resolver(
    "tag:yaml.org,2002:int",
    re.compile(r"^(?:[+-]?[0-9]+|0o[0-7]+|0x[0-9a-fA-F]+)$"),
    list("-+0123456789"),
)
_Loader.add_implicit_resolver(
    "tag:yaml.org,2002:float",
    re.compile(
        r"^(?:[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?|[+-]?\.(?:inf|Inf|INF)|\.(?:nan|NaN|NAN))$"
    ),
    list("-+0123456789."),
)


def _int_scalar(loader, node):
    value = loader.construct_scalar(node)
    return int(value, 0 if value.startswith(("0x", "0o")) else 10)


_Loader.add_constructor("tag:yaml.org,2002:int", _int_scalar)


def _float_scalar(loader, node):
    value = loader.construct_yaml_float(node)
    if value == 0:
        from decimal import Decimal

        if not Decimal(loader.construct_scalar(node)).is_zero():
            raise ConfigError(
                f"line {node.start_mark.line + 1}: number is below binary64 range; use a quoted decimal literal"
            )
    return value


_Loader.add_constructor("tag:yaml.org,2002:float", _float_scalar)


def _integer(value: Any, label: str, minimum: int, maximum: int = 2**32 - 1) -> int:
    if type(value) is not int or not minimum <= value <= maximum:
        raise ConfigError(f"{label} must be an integer from {minimum} to {maximum}")
    return value


def _object(value: Any, label: str, allowed=None) -> dict:
    if type(value) is not dict or any(type(k) is not str or not k for k in value):
        raise ConfigError(f"{label} must be a mapping with nonempty text keys")
    if allowed is not None and (unknown := sorted(set(value) - set(allowed))):
        raise ConfigError(f"{label} contains unknown fields: {', '.join(unknown)}")
    return value


def _text(value: Any, label: str, *, empty=False) -> str:
    if type(value) is not str or "\0" in value or (not empty and not value.strip()):
        raise ConfigError(f"{label} must be text" + ("" if empty else " and nonempty"))
    return value


def _strings(value: Any, label: str) -> list[str]:
    if not isinstance(value, list):
        raise ConfigError(f"{label} must be a list of strings")
    items = [_text(item, label) for item in value]
    if len(set(items)) != len(items):
        raise ConfigError(f"{label} contains duplicates")
    return items


def _json_value(value: Any, label: str) -> None:
    if type(value) is dict:
        for key, item in _object(value, label).items():
            _json_value(item, f"{label}.{key}")
    elif type(value) is list:
        for i, item in enumerate(value):
            _json_value(item, f"{label}[{i}]")
    elif value is not None and (
        type(value) not in (str, bool, int, float)
        or type(value) is float
        and not math.isfinite(value)
    ):
        raise ConfigError(
            f"{label} must contain finite JSON values (quote dates and text)"
        )


def _identity(value: Any) -> str:
    return json.dumps(
        value, sort_keys=True, ensure_ascii=True, separators=(",", ":"), allow_nan=False
    )


def _local_path(base: Path, value: Any, label: str, *, directory=False) -> str:
    raw = Path(_text(value, label))
    if raw.is_absolute() or any(part.startswith(".") for part in raw.parts):
        raise ConfigError(f"{label} must be a relative path inside {base}")
    path = base
    for part in raw.parts:
        path = path / part
        if path.is_symlink():
            raise ConfigError(f"{label} must not contain symbolic links: {raw}")
    target = path.resolve()
    if not target.is_relative_to(base.resolve()) or ".labkit" in raw.parts:
        raise ConfigError(f"{label} must stay inside the project, outside .labkit")
    if not (target.is_dir() if directory else target.is_file()):
        raise ConfigError(f"{label} does not exist: {raw}")
    return raw.as_posix()


RESOURCE_DEFAULTS = {
    "gpus": 0,
    "max_parallel": 1,
    "allow_cpu_fallback": False,
    "slots_per_gpu": 1,
    "gpu_memory_mb": 0,
}
FIELDS = {
    "execution",
    "name",
    "description",
    "working_dir",
    "entrypoint",
    "parameters",
    "seeds",
    "sweep",
    "combinations",
    "resources",
    "metrics",
    "artifacts",
    "checkpoints",
    "timeout",
    "retries",
    "env",
    "tags",
    "notes",
    "source_files",
}
DEFAULT_LIMIT = 1000


@dataclass(frozen=True)
class Plan:
    base: dict
    seeds: range | tuple[int, ...]
    sweep: dict
    combinations: tuple[dict, ...]
    execution: dict = field(default_factory=dict)

    @property
    def count(self) -> int:
        return len(self.seeds) * (
            len(self.combinations) or math.prod(map(len, self.sweep.values()))
        )

    def runs(self, *, max_runs: int = DEFAULT_LIMIT) -> Iterator[dict]:
        if max_runs < self.count:
            raise ConfigError(
                f"planned {self.count} runs exceeds limit {max_runs}; set --max-runs explicitly"
            )
        keys = sorted(self.sweep)
        overrides = self.combinations or (
            dict(zip(keys, row))
            for row in itertools.product(*(self.sweep[k] for k in keys))
        )
        for override in overrides:
            params = {**self.base["parameters"], **override}
            for seed in self.seeds:
                yield copy.deepcopy({**self.base, "parameters": params, "seed": seed})


def resource_request(data: dict) -> dict:
    """Resolve and validate one scheduler request for local or remote admission."""
    resources = {
        **RESOURCE_DEFAULTS,
        **_object(data, "resources", RESOURCE_DEFAULTS),
    }
    for key, default in RESOURCE_DEFAULTS.items():
        if key == "allow_cpu_fallback":
            if type(resources[key]) is not bool:
                raise ConfigError("allow_cpu_fallback must be a boolean")
        else:
            _integer(resources[key], "resources." + key, default)
    if not resources["gpus"] and resources["gpu_memory_mb"]:
        raise ConfigError("gpu_memory_mb requires gpus > 0")
    return resources


def plan(data: dict, project: Path) -> Plan:
    """Build a validated design from a Python mapping using project-relative paths."""
    project = Path(project).resolve()
    data = _object(data, "experiment", FIELDS)
    name = _text(data.get("name"), "name")
    working = _local_path(
        project, data.get("working_dir", "."), "working_dir", directory=True
    )
    entry = _local_path(project / working, data.get("entrypoint"), "entrypoint")
    if Path(entry).suffix != ".py":
        raise ConfigError("entrypoint must be a Python .py file")
    params = _object(data.get("parameters", {}), "parameters")
    sweep = _object(data.get("sweep", {}), "sweep")
    _json_value(params, "parameters")
    for key, choices in sweep.items():
        if type(choices) is not list or not choices:
            raise ConfigError(f"sweep.{key} needs a nonempty list")
        _json_value(choices, f"sweep.{key}")
        if len(set(map(_identity, choices))) != len(choices):
            raise ConfigError(f"sweep.{key} has duplicate choices")
    combinations = data.get("combinations", [])
    if type(combinations) is not list or "combinations" in data and not combinations:
        raise ConfigError("combinations requires a nonempty list of mappings")
    if combinations and "sweep" in data:
        raise ConfigError("select either sweep or combinations")
    designs = set()
    for i, row in enumerate(combinations):
        _object(row, f"combinations[{i}]")
        _json_value(row, f"combinations[{i}]")
        key = _identity({**params, **row})
        if key in designs:
            raise ConfigError(
                f"combinations[{i}] duplicates another resolved combination"
            )
        designs.add(key)

    seeds = data.get("seeds", 1)
    if isinstance(seeds, list) and seeds:
        seeds = tuple(_integer(s, "seed", 0) for s in seeds)
        if len(set(seeds)) != len(seeds):
            raise ConfigError("seeds must be unique within a design")
    else:
        seeds = range(_integer(seeds, "seeds count", 1))
    resources = resource_request(data.get("resources", {}))
    timeout = data.get("timeout")
    if timeout is not None and (
        type(timeout) not in (float, int) or not 0 < timeout <= 10**12
    ):
        raise ConfigError("timeout must be positive finite seconds (maximum 10^12)")

    env = _object(data.get("env", {}), "env")
    for key, val in env.items():
        if (
            not re.fullmatch(r"[a-zA-Z_][a-zA-Z0-9_]*", key)
            or key.upper().startswith("LABKIT_")
            or key
            in {
                "CUDA_VISIBLE_DEVICES",
                "HIP_VISIBLE_DEVICES",
                "NVIDIA_VISIBLE_DEVICES",
                "ROCR_VISIBLE_DEVICES",
                "JAX_CUDA_VISIBLE_DEVICES",
            }
        ):
            raise ConfigError(f"env.{key} is reserved or invalid")
        _text(val, "env." + key, empty=True)
        if re.search(
            r"TOKEN|PASSWORD|PASSPHRASE|SECRET|API_KEY|PRIVATE_KEY|CREDENTIAL",
            key,
            re.I,
        ):
            raise ConfigError(
                f"env.{key} resembles a secret; inherit credentials outside the recorded config"
            )
    base = dict(
        name=name,
        working_dir=working,
        entrypoint=entry,
        parameters=params,
        resources=resources,
        env=env,
        timeout=timeout,
        retries=_integer(data.get("retries", 0), "retries", 0),
    )
    for key in ("description", "notes"):
        base[key] = _text(data.get(key, ""), key, empty=True)
    for key in ("metrics", "artifacts", "checkpoints", "tags", "source_files"):
        base[key] = _strings(data.get(key, []), key)
    if any(not name.isprintable() for name in base["metrics"]):
        raise ConfigError("metric names must be printable")
    for key in ("artifacts", "checkpoints"):
        for filename in base[key]:
            if (
                Path(filename).name != filename
                or filename.startswith(".")
                or "\\" in filename
                or not filename.isprintable()
            ):
                raise ConfigError(
                    f"{key} names must be ordinary basenames: {filename!r}"
                )
    if base["source_files"] and "PYTHONPYCACHEPREFIX" in env:
        raise ConfigError(
            "source_files uses an attempt-local Python cache; remove env.PYTHONPYCACHEPREFIX"
        )
    if len(base["source_files"]) > 64:
        raise ConfigError("source_files accepts up to 64 paths")
    for source in base["source_files"]:
        _local_path(project, source, "source_files")
        path = project / source
        if path.suffix != ".py" or re.search(
            r"credential|secret|token|password", source, re.I
        ):
            raise ConfigError(f"source_files excludes {source!r}")
        if path.stat().st_size > 1024 * 1024:
            raise ConfigError(f"source file exceeds 1 MiB: {source}")
        try:
            path.read_text(encoding="utf-8")
        except UnicodeDecodeError as exc:
            raise ConfigError(f"source_files requires UTF-8: {source}") from exc
    route = _object(data.get("execution", {}), "execution", {"backend", "profile"})
    backend = route.get("backend", "local")
    if backend not in ("local", "ssh", "vast", "modal"):
        raise ConfigError(f"unsupported execution backend: {backend!r}")
    if backend != "local":
        if not isinstance(route.get("profile"), str) or not re.fullmatch(
            r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", route["profile"]
        ):
            raise ConfigError("SSH and Vast execution require a named profile")
    elif "profile" in route:
        raise ConfigError("local execution takes no remote profile")
    return Plan(
        copy.deepcopy(base),
        seeds,
        copy.deepcopy(sweep),
        tuple(copy.deepcopy(combinations)),
        dict(route),
    )


def load(path: Path, project: Path) -> Plan:
    with Path(path).open("rb") as stream:
        raw = stream.read(1024 * 1024 + 1)
    if len(raw) > 1024 * 1024:
        raise ConfigError("experiment YAML exceeds 1 MiB")
    try:
        return plan(yaml.load(raw, Loader=_Loader), project)
    except (yaml.YAMLError, RecursionError, UnicodeError) as error:
        raise ConfigError(f"invalid YAML: {error}") from error
