"""Lab notes: prose that cites records, with numbers filled from them.

A note is a Markdown file under ``<project>/notes/`` with a small header:

```markdown
# NiMo の OH 吸着

> 2026-11-27 · 著者: ai

本文。数値は `{{dG_OH:NIMo25}}` のように参照を書くと、記録から差し込まれる。
```

Why references instead of literal numbers: numbers typed into prose go stale the
moment a calculation is redone, and they cannot be checked. A reference either
resolves to a recorded value or is reported as unresolved — the note cannot
silently contain a number that never existed.

The syntax is deliberately small:

* ``{{metric}}`` — the **best** record for that metric (per the plugin's
  ranking: |x|→0 for Sabatier descriptors, min, or max)
* ``{{metric:LABEL}}`` — a record whose condition matches LABEL (substring)
* ``{{record:ID}}`` — one metric of a specific record, as ``name=value unit``
* ``{{count:metric}}``, ``{{median:metric}}``, ``{{mean:metric}}``,
  ``{{min:metric}}``, ``{{max:metric}}`` — aggregates over the records

Unresolved references are left visible and reported, never guessed.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

from .plugin import Plugin
from .registry import series

#: A metric reference. ``(?!\s*cite:)`` keeps citations out: otherwise an
#: unresolved citation would be read as a metric named "cite".
REF = re.compile(r"\{\{\s*(?!cite:)(?P<body>[^{}]+?)\s*\}\}")
#: stripped out before REF runs, so a citation key is not mistaken for a metric
CITE = re.compile(r"\{\{\s*cite:(?P<key>[^}]+?)\s*\}\}")


class NoteError(RuntimeError):
    pass


@dataclass
class Note:
    path: Path
    title: str = ""
    body: str = ""
    author: str = "human"
    created: str = ""
    meta: dict = field(default_factory=dict)

    def as_dict(self) -> dict:
        return {
            "id": self.path.stem,
            "path": str(self.path),
            "title": self.title or self.path.stem,
            "author": self.author,
            "created": self.created,
            "body": self.body,
        }


def _parse(text: str, path: Path) -> Note:
    title, author, created = "", "human", ""
    body = text
    lines = text.splitlines()
    if lines and lines[0].startswith("# "):
        title = lines[0][2:].strip()
        body = "\n".join(lines[1:]).lstrip("\n")
    meta_lines = 0
    for index, line in enumerate(body.splitlines()):
        stripped = line.strip()
        if not stripped.startswith(">"):
            break
        meta_lines = index + 1
        for part in stripped.lstrip(">").split("·"):
            part = part.strip()
            if part.startswith("著者:") or part.startswith("author:"):
                author = part.split(":", 1)[1].strip()
            if re.match(r"^\d{4}-\d{2}-\d{2}", part):
                created = part[:10]
    if meta_lines:
        body = "\n".join(body.splitlines()[meta_lines:]).lstrip("\n")
    return Note(path=path, title=title, body=body.rstrip() + "\n", author=author, created=created)


def discover(project_root: Path) -> list[Note]:
    directory = project_root / "notes"
    if not directory.is_dir():
        return []
    notes = []
    for path in sorted(directory.glob("*.md"), reverse=True):
        try:
            notes.append(_parse(path.read_text(), path))
        except OSError:
            continue
    return notes


def load(project_root: Path, note_id: str) -> Note | None:
    path = project_root / "notes" / f"{note_id}.md"
    if not path.is_file():
        return None
    return _parse(path.read_text(), path)


def create(project_root: Path, title: str, *, body: str = "", author: str = "human",
           note_id: str | None = None) -> Note:
    directory = project_root / "notes"
    directory.mkdir(parents=True, exist_ok=True)
    slug = note_id or _slug(title)
    path = directory / f"{slug}.md"
    if path.exists():
        raise NoteError(f"{path.name} already exists")
    text = f"# {title}\n\n> {date.today().isoformat()} · 著者: {author}\n\n{body}".rstrip() + "\n"
    path.write_text(text)
    return _parse(path.read_text(), path)


def save(note: Note, *, title: str | None = None, body: str | None = None) -> Note:
    title = title if title is not None else note.title
    body = body if body is not None else note.body
    header = f"# {title}\n\n> {note.created or date.today().isoformat()} · 著者: {note.author}\n\n"
    note.path.write_text(header + body.lstrip("\n"))
    return _parse(note.path.read_text(), note.path)


def _slug(title: str) -> str:
    keep = re.sub(r"[^0-9A-Za-z\u3040-\u30ff\u4e00-\u9fff]+", "-", title).strip("-")
    return keep[:60] or f"note-{date.today().isoformat()}"


# ---------------------------------------------------------------- resolution

def resolve(body: str, db, project: str, plugin: Plugin,
            *, cites: dict[str, dict] | None = None) -> dict:
    """Fill references from the index and report what could not be resolved.

    ``{{cite:KEY}}`` is resolved against the literature cache only; a key that is
    not in it stays visible. A note must never contain a citation nobody can look
    up — the same rule as for numbers.
    """
    citations = {"resolved": {}, "unresolved": [], "bibliography": []}
    body = CITE.sub(_citation_label(citations, cites or {}), body)
    if not REF.search(body):
        return {
            "body": body,
            "unresolved": citations["unresolved"],
            "citations": citations,
            "refs": len(citations["resolved"]) + len(citations["unresolved"]),
        }


    unresolved: list[str] = []
    cache: dict[str, list[dict]] = {}

    def rows_for(metric: str) -> list[dict]:
        if metric not in cache:
            cache[metric] = [r for r in series(db, metric, project) if r.get("value") is not None]
        return cache[metric]

    def render(match: re.Match) -> str:
        body = match.group("body")
        kind, _, arg = body.partition(":")
        kind, arg = kind.strip(), arg.strip()

        if kind in ("count", "median", "mean", "min", "max"):
            metric = arg
            rows = [r for r in rows_for(metric)]
            values = [r["value"] for r in rows]
            if not values:
                unresolved.append(match.group(0))
                return match.group(0)
            unit = rows[0].get("unit") or ""
            if kind == "count":
                return str(len(values))
            if kind == "median":
                ordered = sorted(values)
                result = ordered[len(ordered) // 2]
            elif kind == "mean":
                result = sum(values) / len(values)
            elif kind == "min":
                result = min(values)
            else:
                result = max(values)
            return f"{result:.4g}"

        if kind == "record":
            for metric, rows in _all_series(db, project).items():
                for row in rows:
                    if row["record"] == arg:
                        return f"{metric}={row['value']:.4g} {row.get('unit') or ''}".strip()
            unresolved.append(match.group(0))
            return match.group(0)

        metric = kind
        rows = rows_for(metric)
        candidates = [r for r in rows if not arg or _matches(r, arg)]
        if not candidates:
            unresolved.append(match.group(0))
            return match.group(0)
        best = min(candidates, key=lambda r: plugin.rank_key(metric)(_Value(r)))
        unit = best.get("unit") or ""
        sd = f" ± {best['sd']:.3g}" if best.get("sd") is not None else ""
        value = f"{best['value']:.4g}{sd}"
        label = best.get("label") or best.get("record") or ""
        # The template usually writes the unit itself ("... {{dG_OH}} eV"), so
        # the resolver returns the number plus the label that identifies which
        # record it came from. Never the unit: a duplicate "eV eV" is a typo,
        # and an omitted unit is a mistake the reader can see.
        return f"{value} ({label})" if label else value

    rendered = REF.sub(render, body)
    return {
        "body": rendered,
        "unresolved": unresolved + citations["unresolved"],
        "citations": citations,
        "refs": len(REF.findall(body)) + len(CITE.findall(body)),
    }


class _Value:
    __slots__ = ("value",)

    def __init__(self, row: dict):
        self.value = row["value"]


def _citation_label(citations: dict, cites: dict):
    """A substitution function that only labels keys the cache actually has."""
    def render(match: re.Match) -> str:
        key = match.group("key").strip()
        data = cites.get(key)
        if not data:
            citations["unresolved"].append(key)
            return match.group(0)
        citations["resolved"][key] = data
        authors = data.get("authors") or []
        who = authors[0].split()[-1] if authors else key
        label = " ".join(p for p in (who, data.get("year", "")) if p) or key
        citations["bibliography"].append(
            f"{label} — {data.get('title', '')}"
            + (f" doi:{data['doi']}" if data.get("doi") else ""))
        return label
    return render


def _matches(row: dict, needle: str) -> bool:
    haystack = " ".join(str(v) for v in [
        row.get("record", ""),
        row.get("label", ""),
        (row.get("params") or {}).get("surface", ""),
        (row.get("params") or {}).get("composition", ""),
    ])
    return needle.lower() in haystack.lower()


def _all_series(db, project: str) -> dict[str, list[dict]]:
    names = [r[0] for r in db.execute(
        "SELECT DISTINCT m.name FROM metrics m JOIN records r ON r.id=m.record_id WHERE r.project=?",
        (project,))]
    return {name: series(db, name, project) for name in names}


def _sole_metric(cache) -> str:
    return next(iter(cache), "")
