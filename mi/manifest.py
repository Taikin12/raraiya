"""Project discovery and ``mi.toml`` parsing.

A project is any directory containing ``mi.toml``. The harness never assumes a
fixed layout: the manifest says where results go, how to compute, and which
plugin understands the output. That is what makes the same code usable for alpha,
gas beta, gamma, or anything else.
"""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path


class ManifestError(RuntimeError):
    pass


@dataclass(frozen=True)
class Target:
    name: str
    kind: str = "local"  # local | ssh | docker
    host: str = ""
    workdir: str = ""
    prefix: tuple[str, ...] = ()
    env: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class Stage:
    name: str
    cmd: str
    target: str = "local"
    deps: tuple[str, ...] = ()
    plugin: str = ""
    est_min_per_item: float = 0.0
    heavy: bool = False
    gpu: int = 0
    outputs: tuple[str, ...] = ()
    params: dict = field(default_factory=dict)
    #: name in ~/.mi-harness/compute_nodes.json; overrides the target's kind
    node: str = ""
    #: retry ceiling and cumulative cost ceiling for this stage (0 = default)
    max_attempts: int = 0
    max_total_min: float = 0.0


@dataclass(frozen=True)
class Project:
    name: str
    root: Path
    result_dir: str
    native_dir: str
    targets: dict[str, Target]
    stages: dict[str, Stage]
    plugin: str = "generic"
    #: refuse to run unless result_dir/native_dir are mount points
    require_mount: bool = False
    raw: dict = field(default_factory=dict)

    @property
    def result_path(self) -> Path:
        return self.root / self.result_dir

    def stage(self, name: str) -> Stage:
        if name not in self.stages:
            raise ManifestError(f"{self.name}: unknown stage {name!r}")
        return self.stages[name]


def _as_tuple(value) -> tuple[str, ...]:
    if value is None:
        return ()
    if isinstance(value, str):
        return (value,)
    return tuple(str(v) for v in value)


def find_project(start: Path | str | None = None) -> Path:
    """Walk up from *start* until a directory with mi.toml is found."""
    env = os.getenv("MI_PROJECT")
    if env:
        p = Path(env).expanduser().resolve()
        if (p / "mi.toml").is_file():
            return p
        raise ManifestError(f"MI_PROJECT={env} has no mi.toml")
    cur = Path(start or os.getcwd()).expanduser().resolve()
    for path in (cur, *cur.parents):
        if (path / "mi.toml").is_file():
            return path
    raise ManifestError("no mi.toml found in this directory or any parent")


def load(path: Path | str | None = None) -> Project:
    root = Path(path).resolve() if path else find_project()
    manifest = root / "mi.toml"
    if not manifest.is_file():
        raise ManifestError(f"{manifest} not found")
    with manifest.open("rb") as fh:
        data = tomllib.load(fh)

    project = data.get("project") or {}
    if not project.get("name"):
        raise ManifestError("mi.toml needs [project] name")

    targets = {"local": Target(name="local", kind="local")}
    for name, spec in (data.get("targets") or {}).items():
        targets[name] = Target(
            name=name,
            kind=spec.get("kind", "ssh"),
            host=spec.get("host", ""),
            workdir=spec.get("workdir", ""),
            prefix=_as_tuple(spec.get("prefix")),
            env={str(k): str(v) for k, v in (spec.get("env") or {}).items()},
        )

    stages = {}
    for name, spec in (data.get("stages") or {}).items():
        if not spec.get("cmd"):
            raise ManifestError(f"stage {name!r} has no cmd")
        target = spec.get("target", "local")
        if target not in targets:
            raise ManifestError(f"stage {name!r} uses unknown target {target!r}")
        stages[name] = Stage(
            name=name,
            cmd=spec["cmd"],
            target=target,
            deps=_as_tuple(spec.get("deps")),
            plugin=spec.get("plugin", ""),
            est_min_per_item=float(spec.get("est_min_per_item", 0) or 0),
            heavy=bool(spec.get("heavy", False)),
            gpu=int(spec.get("gpu", 0) or 0),
            outputs=_as_tuple(spec.get("outputs")),
            params=dict(spec.get("params") or {}),
            node=str(spec.get("node", "")),
            max_attempts=int(spec.get("max_attempts", 0) or 0),
            max_total_min=float(spec.get("max_total_min", 0) or 0),
        )

    return Project(
        name=project["name"],
        root=root,
        result_dir=project.get("result_dir", "runs"),
        native_dir=project.get("native_dir", "native"),
        targets=targets,
        stages=stages,
        plugin=project.get("plugin", "generic"),
        require_mount=bool(project.get("require_mount", False)),
        raw=data,
    )


def order(project: Project, names: list[str]) -> list[str]:
    """Topologically sort the requested stages by their declared deps."""
    selected: list[str] = []

    def visit(name: str, stack: tuple[str, ...]) -> None:
        if name in selected:
            return
        if name in stack:
            raise ManifestError(f"dependency cycle: {' -> '.join((*stack, name))}")
        for dep in project.stage(name).deps:
            visit(dep, (*stack, name))
        selected.append(name)

    for n in names:
        visit(n, ())
    return selected
