"""Editing ``mi.toml`` without destroying it.

Python can read TOML (``tomllib``) but not write it, and a naive
read-modify-write loses every comment. Since a manifest is documentation as much
as configuration ("why is screen marked heavy?"), the structured editor does
**text surgery**: it replaces only the table being edited and leaves the rest of
the file byte-for-byte alone.

Two levels, deliberately:

* :func:`set_stage` / :func:`set_target` / :func:`set_project` — field-level
  edits from the UI, comments outside the touched table survive.
* :func:`write_raw` — the whole file, validated by parsing it back. The escape
  hatch for anything the forms do not cover.

Every write is all-or-nothing: the new text must parse as TOML and produce the
expected values, or nothing is written.
"""

from __future__ import annotations

import hashlib
import re
import tomllib
from pathlib import Path

MANIFEST = "mi.toml"

HEADER = re.compile(r"^\[(?P<table>[^\[\]]+)\]\s*$")

#: fields we edit, in the order they are emitted, with their types
STAGE_FIELDS = [
    ("cmd", str),
    ("target", str),
    ("deps", list),
    ("plugin", str),
    ("est_min_per_item", float),
    ("heavy", bool),
    ("gpu", int),
    ("outputs", list),
]
TARGET_FIELDS = [("kind", str), ("host", str), ("workdir", str), ("prefix", list)]
PROJECT_FIELDS = [("name", str), ("plugin", str), ("result_dir", str), ("native_dir", str),
                  ("require_mount", bool)]


class ConfigError(RuntimeError):
    pass


# ---------------------------------------------------------------- reading

def path_for(root: Path) -> Path:
    return root / MANIFEST


def read(root: Path) -> dict:
    path = path_for(root)
    if not path.is_file():
        raise ConfigError(f"{path} not found")
    text = path.read_text()
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"{MANIFEST} does not parse: {exc}") from exc
    return {
        "raw": text,
        "sha256": hashlib.sha256(text.encode()).hexdigest(),
        "data": data,
        "project": data.get("project", {}),
        "targets": data.get("targets", {}),
        "stages": data.get("stages", {}),
    }


# ---------------------------------------------------------------- emitting values

def _emit_value(value) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        if isinstance(value, float) and value == int(value):
            return f"{value:g}"
        return repr(value) if isinstance(value, float) else str(value)
    if isinstance(value, (list, tuple)):
        return "[" + ", ".join(_emit_value(v) for v in value) + "]"
    if isinstance(value, dict):
        inner = ", ".join(f"{k} = {_emit_value(v)}" for k, v in value.items())
        return "{ " + inner + " }"
    text = str(value)
    escaped = text.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")
    return f'"{escaped}"'


def _emit_table(table: str, fields: list[tuple[str, type]], values: dict) -> list[str]:
    lines = [f"[{table}]"]
    for name, _kind in fields:
        if name in values and values[name] not in (None, "", [], {}, ()):
            lines.append(f"{name} = {_emit_value(values[name])}")
    # keep any extra keys the caller passed but the form does not know about
    known = {name for name, _ in fields}
    for name, value in values.items():
        if name in known or name in ("params",):
            continue
        if value not in (None, "", [], {}, ()):
            lines.append(f"{name} = {_emit_value(value)}")
    if "params" in values and values["params"]:
        for name, value in values["params"].items():
            lines.append(f"{name} = {_emit_value(value)}")
    return lines


# ---------------------------------------------------------------- text surgery

def _blocks(text: str) -> list[tuple[int, int, str]]:
    """(start, end, table) for each table block, in file order.

    A block runs from its header to the line before the next header, so editing a
    block touches only that block and its own keys.
    """
    lines = text.splitlines()
    starts: list[tuple[int, str]] = []
    for index, line in enumerate(lines):
        match = HEADER.match(line.strip())
        if match:
            starts.append((index, match.group("table").strip()))
    blocks = []
    for position, (start, table) in enumerate(starts):
        end = starts[position + 1][0] if position + 1 < len(starts) else len(lines)
        blocks.append((start, end, table))
    return blocks


def _leading_comments(lines: list[str], start: int, end: int) -> list[str]:
    """Comment lines directly after a table header, before its first key.

    These are table-level notes ("13 minutes per surface is measured, not
    guessed"); dropping them would make the editor quietly delete the reasoning
    behind a setting. Comments *between* keys are not preserved: the block is
    re-emitted in canonical order, and pretending otherwise would need a full
    TOML round-trip library.
    """
    out: list[str] = []
    for line in lines[start + 1 : end]:
        stripped = line.strip()
        if stripped.startswith("#"):
            out.append(line)
        elif stripped == "":
            if out:
                out.append(line)
        else:
            break
    while out and out[-1].strip() == "":
        out.pop()
    return out


def _replace_block(text: str, table: str, new_lines: list[str]) -> str:
    lines = text.splitlines()
    blocks = _blocks(text)
    for start, end, name in blocks:
        if name == table:
            header, *rest = new_lines
            kept = _leading_comments(lines, start, end)
            replacement = [header, *kept, *rest]
            if end < len(lines) and lines[end - 1].strip() == "":
                replacement.append("")
            return "\n".join([*lines[:start], *replacement, *lines[end:]]) + _trailing(text)
    # append a new block at the end
    body = text.rstrip("\n")
    joiner = "\n\n" if body else ""
    return f"{body}{joiner}" + "\n".join(new_lines) + "\n"


def _trailing(text: str) -> str:
    return "\n" if text.endswith("\n") else ""


def _remove_block(text: str, table: str) -> str:
    lines = text.splitlines()
    for start, end, name in _blocks(text):
        if name == table:
            rest = lines[:start] + lines[end:]
            # collapse a doubled blank line left behind
            collapsed: list[str] = []
            for line in rest:
                if line.strip() == "" and collapsed and collapsed[-1].strip() == "":
                    continue
                collapsed.append(line)
            return "\n".join(collapsed).rstrip("\n") + "\n"
    return text


# ---------------------------------------------------------------- writing

def _commit(root: Path, old_text: str, new_text: str, checks: dict) -> dict:
    if new_text == old_text:
        return {"changed": False, "raw": new_text, "sha256": _sha(new_text)}
    try:
        parsed = tomllib.loads(new_text)
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"refusing to write invalid TOML: {exc}") from exc
    for key, expected in checks.items():
        actual = parsed
        for part in key.split("."):
            if isinstance(actual, dict) and part in actual:
                actual = actual[part]
            else:
                raise ConfigError(f"edit did not take effect at {key}")
        if isinstance(expected, str) and actual != expected:
            raise ConfigError(f"{key} is {actual!r}, expected {expected!r}")
    path_for(root).write_text(new_text)
    return {"changed": True, "raw": new_text, "sha256": _sha(new_text)}


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def write_raw(root: Path, text: str, *, expect_sha: str | None = None) -> dict:
    path = path_for(root)
    current = path.read_text() if path.is_file() else ""
    if expect_sha and _sha(current) != expect_sha:
        raise ConfigError("mi.toml changed since it was read; reload before saving")
    return _commit(root, current, text, {})


def _clean(fields: list[tuple[str, type]], values: dict) -> dict:
    out = {}
    for name, kind in fields:
        if name not in values:
            continue
        value = values[name]
        if value in (None, ""):
            continue
        try:
            if kind is list:
                if isinstance(value, str):
                    value = [v.strip() for v in value.replace(",", " ").split() if v.strip()]
                else:
                    value = [str(v) for v in value]
                if not value:
                    continue
            elif kind is bool:
                value = value if isinstance(value, bool) else str(value).lower() in ("1", "true", "yes", "on")
            elif kind is int:
                value = int(value)
            elif kind is float:
                value = float(value)
            elif kind is str:
                value = str(value)
        except (TypeError, ValueError) as exc:
            raise ConfigError(f"{name}: {exc}") from exc
        out[name] = value
    return out


def set_project(root: Path, values: dict, *, expect_sha: str | None = None) -> dict:
    current = read(root)
    if expect_sha and current["sha256"] != expect_sha:
        raise ConfigError("mi.toml changed since it was read; reload before saving")
    merged = {**current["project"], **_clean(PROJECT_FIELDS, values)}
    if not merged.get("name"):
        raise ConfigError("project name cannot be empty")
    lines = _emit_table("project", PROJECT_FIELDS, merged)
    text = _replace_block(current["raw"], "project", lines)
    return _commit(root, current["raw"], text, {"project.name": merged["name"]})


def set_target(root: Path, name: str, values: dict, *, expect_sha: str | None = None) -> dict:
    if not name:
        raise ConfigError("target name is required")
    current = read(root)
    if expect_sha and current["sha256"] != expect_sha:
        raise ConfigError("mi.toml changed since it was read; reload before saving")
    existing = current["targets"].get(name, {})
    merged = {**existing, **_clean(TARGET_FIELDS, values)}
    merged.setdefault("kind", "local")
    lines = _emit_table(f"targets.{name}", TARGET_FIELDS, merged)
    text = _replace_block(current["raw"], f"targets.{name}", lines)
    return _commit(root, current["raw"], text, {f"targets.{name}.kind": str(merged["kind"])})


def remove_target(root: Path, name: str) -> dict:
    current = read(root)
    if name in ("local",):
        raise ConfigError("the local target is built in and cannot be removed")
    for stage_name, stage in current["stages"].items():
        if stage.get("target") == name:
            raise ConfigError(f"stage {stage_name!r} still uses target {name!r}")
    text = _remove_block(current["raw"], f"targets.{name}")
    return _commit(root, current["raw"], text, {})


def set_stage(root: Path, name: str, values: dict, *, expect_sha: str | None = None) -> dict:
    if not name:
        raise ConfigError("stage name is required")
    current = read(root)
    if expect_sha and current["sha256"] != expect_sha:
        raise ConfigError("mi.toml changed since it was read; reload before saving")
    existing = current["stages"].get(name, {})
    merged = {**existing, **_clean(STAGE_FIELDS, values)}
    if "params" in values and isinstance(values["params"], dict):
        merged["params"] = {**existing.get("params", {}), **values["params"]}
    if not merged.get("cmd"):
        raise ConfigError("a stage needs a command")
    target = merged.get("target", "local")
    known = {*current["targets"], "local"}
    if target not in known:
        raise ConfigError(f"unknown target {target!r}; define it first")
    lines = _emit_table(f"stages.{name}", STAGE_FIELDS, merged)
    text = _replace_block(current["raw"], f"stages.{name}", lines)
    checks = {f"stages.{name}.cmd": str(merged["cmd"])}
    if "target" in merged:
        checks[f"stages.{name}.target"] = str(merged["target"])
    return _commit(root, current["raw"], text, checks)


def remove_stage(root: Path, name: str) -> dict:
    current = read(root)
    for other, stage in current["stages"].items():
        deps = stage.get("deps") or []
        if isinstance(deps, str):
            deps = [deps]
        if name in deps:
            raise ConfigError(f"stage {other!r} depends on {name!r}")
    text = _remove_block(current["raw"], f"stages.{name}")
    return _commit(root, current["raw"], text, {})


# ---------------------------------------------------------------- view model

def view(root: Path) -> dict:
    """What the settings screen needs: structured data plus the raw text."""
    current = read(root)
    stages = {}
    for name, spec in current["stages"].items():
        deps = spec.get("deps") or []
        stages[name] = {
            "name": name,
            "cmd": spec.get("cmd", ""),
            "target": spec.get("target", "local"),
            "deps": deps if isinstance(deps, list) else [deps],
            "plugin": spec.get("plugin", ""),
            "est_min_per_item": spec.get("est_min_per_item", 0),
            "heavy": bool(spec.get("heavy", False)),
            "gpu": spec.get("gpu", 0),
            "outputs": spec.get("outputs") or [],
            "params": spec.get("params") or {},
        }
    targets = {"local": {"name": "local", "kind": "local", "host": "", "workdir": "", "prefix": []}}
    for name, spec in current["targets"].items():
        prefix = spec.get("prefix") or []
        targets[name] = {
            "name": name,
            "kind": spec.get("kind", "ssh"),
            "host": spec.get("host", ""),
            "workdir": spec.get("workdir", ""),
            "prefix": prefix if isinstance(prefix, list) else [prefix],
        }
    return {
        "project": current["project"],
        "targets": targets,
        "stages": stages,
        "raw": current["raw"],
        "sha256": current["sha256"],
    }
