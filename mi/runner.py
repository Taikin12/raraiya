"""Execution with provenance.

One *execution* runs a stage's command once. It may yield many *records*; that
split is the whole point (loading a 6 GB MLP model once and screening 40
surfaces is one execution but 40 records).

Every execution writes ``exec.json`` next to its log. That file is the evidence
that a number was produced by a particular command, in a particular environment,
on a particular day. Records reference it by id.
"""

from __future__ import annotations

import json
import os
import shlex
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from .execution import (
    DONE, FAILED, RUNNING, STOPPED,
    DetachedExecution, Execution, ExecutionRecord, ExecutionState, LocalExecution,
)
from .manifest import Project, Stage, Target
from .record import digest


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def git_rev(path: Path) -> str:
    try:
        out = subprocess.run(
            ["git", "-C", str(path), "rev-parse", "--short", "HEAD"],
            capture_output=True, text=True, timeout=10,
        )
        rev = out.stdout.strip()
        dirty = subprocess.run(
            ["git", "-C", str(path), "status", "--porcelain"],
            capture_output=True, text=True, timeout=20,
        ).stdout.strip()
        return f"{rev}{'+dirty' if dirty else ''}" if rev else ""
    except (OSError, subprocess.SubprocessError):
        return ""


@dataclass
class ExecResult:
    exec_id: str
    stage: str
    target: str
    argv: list[str]
    exit_code: int
    log_path: Path
    dir: Path
    skipped: bool = False
    status: str = DONE
    reason: str = ""

    @property
    def ok(self) -> bool:
        return self.exit_code == 0 and self.status == DONE


def exec_dir(project: Project, exec_id: str) -> Path:
    return project.root / "execs" / exec_id


def make_exec_id(stage: str, fingerprint: str) -> str:
    stamp = datetime.now().strftime("%Y%m%dT%H%M%S")
    return f"{stamp}-{stage}-{fingerprint}"


def fill_params(project: Project, stage: Stage, params: dict) -> dict:
    """Merge manifest defaults, CLI overrides, and project-derived defaults.

    Unknown placeholders must not crash a dry-run: use what we can discover
    (surface names, facets) and leave the rest as an empty string that the
    caller can see in the printed argv.
    """
    merged = {**stage.params, **params}
    surfaces_dir = project.root / "data" / "surfaces"
    names = sorted(p.stem for p in surfaces_dir.glob("*.extxyz")) if surfaces_dir.is_dir() else []
    merged.setdefault("targets", names)
    merged.setdefault("facets", "111")
    return merged


def build_argv(project: Project, stage: Stage, target: Target, params: dict) -> list[str]:
    """Build the argv for one execution.

    The command string is kept intact for remote targets: it is passed as a
    single quoted argument to the remote shell, so the user's own quoting (and
    nested quotes for ``bash -lc``) survives. Local targets are split with
    shlex because there is no shell in between.
    """
    values = {k: _fmt(v) for k, v in fill_params(project, stage, params).items()}
    try:
        cmd = stage.cmd.format(**values)
    except KeyError as exc:
        raise KeyError(f"stage {stage.name!r}: cmd uses unknown placeholder {exc.args[0]!r}") from exc

    if target.kind in ("ssh", "docker-remote"):
        remote = " ".join((*target.prefix, shlex.quote(cmd))) if target.prefix else cmd
        if target.workdir:
            remote = f"cd {shlex.quote(target.workdir)} && {remote}"
        return ["ssh", target.host, remote] if target.host else ["bash", "-lc", remote]
    if target.kind == "docker":
        image = target.host or "python:3.12"
        workdir = target.workdir or "/work"
        return ["docker", "run", "--rm", "-v", f"{project.root}:{workdir}", "-w", workdir, image,
                "bash", "-lc", cmd]
    return shlex.split(cmd)


def _fmt(value) -> str:
    if isinstance(value, (list, tuple)):
        return " ".join(_fmt(v) for v in value)
    return str(value)


def fingerprint(project: Project, stage: Stage, params: dict, inputs: list[Path]) -> str:
    """Deterministic id for 'the same computation'. Inputs' hashes are included."""
    material = [project.name, stage.name, json.dumps(params, sort_keys=True, default=str), git_rev(project.root)]
    for path in inputs:
        try:
            st = path.stat()
            material.append(f"{path.relative_to(project.root)}:{st.st_size}:{int(st.st_mtime)}")
        except (OSError, ValueError):
            material.append(str(path))
    return digest(*material, length=10)


def make_execution(kind: str, argv: list[str], cwd: Path, log_path: Path, *,
                   env: dict[str, str] | None = None, node_name: str = "",
                   exec_id: str = "",
                   exit_code_path: Path | None = None) -> Execution:
    """Choose an execution backend.

    ``kind`` comes from the manifest target; ``node_name`` names an entry in
    ``~/.mi-harness/compute_nodes.json``. A node wins over the kind, because the
    node registry is where real addresses live.
    """
    if node_name:
        from . import nodes as nodes_mod
        node = nodes_mod.get(node_name)
        if node.is_remote:
            from .remote import SshExecution
            return SshExecution(node, argv, cwd, exec_id, env=env)
        return LocalExecution(argv, cwd, log_path, env=env, exit_code_path=exit_code_path)
    if kind in ("local", "", "docker", "docker-remote"):
        return LocalExecution(argv, cwd, log_path, env=env, exit_code_path=exit_code_path)
    if kind == "ssh":
        # An ssh target without a registered node is not runnable: there is no
        # address to connect to. Fail loudly rather than silently running here.
        raise ValueError(
            f"target kind 'ssh' needs a registered node; add {kind!r} to "
            f"~/.mi-harness/compute_nodes.json and set node = \"...\" in mi.toml"
        )
    raise ValueError(f"no execution backend for kind {kind!r}")


def start(project: Project, stage: Stage, params: dict, *,
          inputs: list[Path] | None = None,
          actor: str = "") -> tuple[Execution, ExecutionRecord] | ExecResult:
    """Begin an execution and return it *unfinished*.

    This is the new seam: `run` is `start` plus waiting. The server uses `start`
    so it can publish progress while the job is still running.
    """
    target = project.targets[stage.target]
    fp = fingerprint(project, stage, params, inputs or [])
    exec_id = make_exec_id(stage.name, fp)
    directory = exec_dir(project, exec_id)
    argv = build_argv(project, stage, target, params)
    directory.mkdir(parents=True, exist_ok=True)
    log_path = directory / "stdout.log"

    node_name = getattr(stage, "node", "") or getattr(target, "node", "")
    env = {**target.env, "MI_EXEC_ID": exec_id, "MI_PROJECT": project.name,
           "MI_PROJECT_ROOT": str(project.root)}

    gpu_index, allocator, node = _allocate_gpu(node_name, exec_id)
    if gpu_index is not None:
        # The one thing a project must not have to remember: tell CUDA which
        # card it owns. Without this, two jobs on a 2-GPU box both use GPU 0.
        env["CUDA_VISIBLE_DEVICES"] = str(gpu_index)

    # Build the record first: if the launch fails, the failure must still land
    # somewhere a human (and the viewer) can read it.
    record = ExecutionRecord(
        exec_id=exec_id,
        project=project.name,
        stage=stage.name,
        target=target.name,
        target_kind=target.kind,
        node=node_name or "local",
        fingerprint=fp,
        params=params,
        argv=argv,
        cwd=str(project.root),
        status=RUNNING,
        started_at=_now(),
        git=git_rev(project.root),
        actor=actor or _default_actor(),
        log=_rel(log_path, project.root),
        python=sys.version.split()[0],
        host=os.uname().nodename,
    )

    try:
        execution = make_execution(target.kind, argv, project.root, log_path,
                                   env=env, node_name=node_name, exec_id=exec_id,
                                   exit_code_path=directory / "exit_code.txt")
        execution.start()
    except Exception as exc:  # noqa: BLE001 - a failed launch is a failed run
        _release_gpu(allocator, node, gpu_index)
        record.status = FAILED
        record.reason = f"launch_failed: {exc}"
        record.finished_at = _now()
        record.write(directory)
        return ExecResult(record.exec_id, record.stage, record.target, record.argv,
                          -1, log_path, directory, skipped=False,
                          status=FAILED, reason=record.reason)

    execution._gpu = (allocator, node, gpu_index)  # released by wait()
    record.node = getattr(execution, "node", "local")
    record.pid = getattr(execution, "pid", 0)
    record.write(directory)
    return execution, record


def wait(execution: Execution, record: ExecutionRecord, directory: Path,
         *, poll_interval: float = 0.2) -> ExecResult:
    """Block until an execution finishes, updating its record."""
    while True:
        state = execution.poll()
        if state.finished:
            break
        time.sleep(poll_interval)
    record.status = DONE if state.state == DONE else (
        STOPPED if state.state == STOPPED else FAILED)
    record.exit_code = state.exit_code
    record.reason = state.reason
    record.finished_at = _now()
    record.write(directory)

    holder = getattr(execution, "_gpu", None)
    if holder:
        allocator, node, index = holder
        _release_gpu(allocator, node, index)
        execution._gpu = None
    return ExecResult(record.exec_id, record.stage, record.target, record.argv,
                      record.exit_code if record.exit_code is not None else -1,
                      directory / "stdout.log", directory,
                      skipped=False, status=record.status, reason=record.reason)


def run(project: Project, stage: Stage, params: dict, *, dry_run: bool = False,
        inputs: list[Path] | None = None, skip_existing: bool = True,
        actor: str = "") -> ExecResult:
    """Run a stage to completion. Unchanged in behaviour from the old blocking call."""
    target = project.targets[stage.target]
    fp = fingerprint(project, stage, params, inputs or [])
    exec_id = make_exec_id(stage.name, fp)
    directory = exec_dir(project, exec_id)
    argv = build_argv(project, stage, target, params)

    if dry_run:
        return ExecResult(exec_id, stage.name, target.name, argv, 0, directory / "stdout.log",
                          directory, skipped=True)

    if skip_existing:
        existing = _find_success(project, stage.name, fp)
        if existing is not None:
            return ExecResult(existing.name, stage.name, target.name, argv, 0,
                              existing / "stdout.log", existing, skipped=True)

    started = start(project, stage, params, inputs=inputs, actor=actor)
    if isinstance(started, ExecResult):
        return started
    execution, record = started
    return wait(execution, record, exec_dir(project, record.exec_id))


def _allocate_gpu(node_name: str, owner: str):
    """Reserve a GPU slot on the named node, if it has any."""
    if not node_name:
        return None, None, None
    from . import nodes as nodes_mod
    try:
        node = nodes_mod.get(node_name)
    except nodes_mod.NodeError:
        return None, None, None
    if not node.gpus:
        return None, None, None
    allocator = nodes_mod.GpuAllocator()
    return allocator.acquire(node, owner=owner), allocator, node


def _release_gpu(allocator, node, index) -> None:
    if allocator is not None and node is not None and index is not None:
        allocator.release(node, index)


def reattach(project: Project, record: ExecutionRecord) -> tuple[Execution, Path]:
    """Rebuild an Execution for a run that was started by an earlier process."""
    directory = exec_dir(project, record.exec_id)
    log_path = project.root / record.log if record.log else directory / "stdout.log"
    execution = DetachedExecution(
        record.pid, log_path, directory / "exit_code.txt", node=record.node or "local")
    return execution, directory


def _rel(path: Path, root: Path) -> str:
    try:
        return str(path.relative_to(root))
    except ValueError:
        return str(path)


def _find_success(project: Project, stage: str, fp: str) -> Path | None:
    base = project.root / "execs"
    if not base.is_dir():
        return None
    for candidate in sorted(base.iterdir(), reverse=True):
        meta = candidate / "exec.json"
        if not meta.is_file():
            continue
        try:
            data = json.loads(meta.read_text())
        except json.JSONDecodeError:
            continue
        if data.get("stage") == stage and data.get("fingerprint") == fp and data.get("exit_code") == 0:
            return candidate
    return None


def _default_actor() -> str:
    from .identity import resolve
    return resolve().name


def tail(path: Path, lines: int = 20) -> str:
    if not path.is_file():
        return ""
    try:
        content = path.read_text(errors="replace").splitlines()
    except OSError:
        return ""
    return "\n".join(content[-lines:])
