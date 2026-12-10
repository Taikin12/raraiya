"""The SQLite index.

Records on disk are the source of truth; this index exists so queries are fast
and so the UI does not walk the tree. ``mi collect`` rebuilds it from scratch,
which is also the recovery path if the index is corrupted.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime
from pathlib import Path

from .record import Record, discover

SCHEMA = """
CREATE TABLE IF NOT EXISTS records (
  id TEXT PRIMARY KEY,
  project TEXT NOT NULL,
  stage TEXT,
  status TEXT,
  value_hash TEXT,
  exec_id TEXT,
  params TEXT,
  env TEXT,
  path TEXT,
  collected_at TEXT DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_records_project ON records(project);
CREATE INDEX IF NOT EXISTS idx_records_stage ON records(stage);

CREATE TABLE IF NOT EXISTS metrics (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  record_id TEXT NOT NULL REFERENCES records(id) ON DELETE CASCADE,
  name TEXT NOT NULL,
  value REAL NOT NULL,
  unit TEXT,
  sd REAL,
  n INTEGER,
  method TEXT,
  site TEXT
);
CREATE INDEX IF NOT EXISTS idx_metrics_name ON metrics(name);
CREATE INDEX IF NOT EXISTS idx_metrics_record ON metrics(record_id);

CREATE TABLE IF NOT EXISTS executions (
  id TEXT PRIMARY KEY,
  project TEXT NOT NULL,
  stage TEXT,
  target TEXT,
  status TEXT,
  argv TEXT,
  exit_code INTEGER,
  started_at TEXT,
  finished_at TEXT,
  log_path TEXT,
  env TEXT
);
CREATE INDEX IF NOT EXISTS idx_exec_project ON executions(project);
"""


def connect(path: Path) -> sqlite3.Connection:
    """Open (or create) the index.

    The index is a cache, so it must never be the reason a read fails. If the
    project is mounted read-only — a container or a shared volume, which is the
    normal deployment — fall back to an in-memory database and read the records
    from disk directly. The query API is identical; only rebuild-on-write is lost,
    and that is exactly what a read-only mount gives up anyway.
    """
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(path)
        db.execute("PRAGMA journal_mode=WAL")
    except (sqlite3.OperationalError, OSError):
        db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    db.executescript(SCHEMA)
    return db


def upsert(db: sqlite3.Connection, record: Record, path: Path) -> None:
    db.execute(
        """INSERT INTO records (id, project, stage, status, value_hash, exec_id, params, env, path)
           VALUES (?,?,?,?,?,?,?,?,?)
           ON CONFLICT(id) DO UPDATE SET
             project=excluded.project, stage=excluded.stage, status=excluded.status,
             value_hash=excluded.value_hash, exec_id=excluded.exec_id,
             params=excluded.params, env=excluded.env, path=excluded.path""",
        (
            record.record,
            record.project,
            record.stage,
            record.status,
            record.value_hash,
            record.exec_id,
            json.dumps(record.params, ensure_ascii=False, sort_keys=True),
            json.dumps(record.env, ensure_ascii=False, sort_keys=True),
            str(path),
        ),
    )
    db.execute("DELETE FROM metrics WHERE record_id = ?", (record.record,))
    db.executemany(
        """INSERT INTO metrics (record_id, name, value, unit, sd, n, method, site)
           VALUES (?,?,?,?,?,?,?,?)""",
        [
            (record.record, m.name, m.value, m.unit, m.sd, m.n, m.method, m.site)
            for m in record.metrics
        ],
    )


def collect(project_root: Path, result_dir: str, db: sqlite3.Connection) -> dict:
    """Rebuild the records for one project from disk."""
    found = discover(project_root, result_dir)
    seen = set()
    for path, record in found:
        upsert(db, record, path)
        seen.add(record.record)
    if seen:
        placeholders = ",".join("?" * len(seen))
        db.execute(
            f"DELETE FROM records WHERE path LIKE ? AND id NOT IN ({placeholders})",
            (f"{project_root / result_dir}%", *seen),
        )
    elif (project_root / result_dir).is_dir():
        db.execute("DELETE FROM records WHERE path LIKE ?", (f"{project_root / result_dir}%",))
    db.commit()
    return {"records": len(found), "new": len(seen)}


def when(path: str | None, exec_started: str | None, collected_at: str | None) -> str:
    """When this record came into existence.

    The run's start time is the honest answer. Imported records have no
    execution, so the file's mtime is used (it is the moment the record was
    written). ``collected_at`` is the last resort: it only says when the index
    was rebuilt.
    """
    if exec_started:
        return exec_started
    if path:
        try:
            return datetime.fromtimestamp(Path(path).stat().st_mtime).astimezone().isoformat(timespec="seconds")
        except OSError:
            pass
    return collected_at or ""


def series(db: sqlite3.Connection, name: str, project: str | None = None,
           method: str | None = None) -> list[dict]:
    q = """SELECT r.id, r.project, r.stage, r.params, r.path, r.collected_at,
                  m.value, m.unit, m.sd, m.n, m.method, m.site,
                  e.started_at AS exec_started
           FROM metrics m
           JOIN records r ON r.id = m.record_id
           LEFT JOIN executions e ON e.id = r.exec_id
           WHERE m.name = ?"""
    args: list = [name]
    if project:
        q += " AND r.project = ?"
        args.append(project)
    if method:
        q += " AND m.method = ?"
        args.append(method)
    q += " ORDER BY r.id"
    out = []
    for row in db.execute(q, args):
        out.append(
            {
                "record": row["id"],
                "project": row["project"],
                "stage": row["stage"],
                "params": json.loads(row["params"] or "{}"),
                "value": row["value"],
                "unit": row["unit"],
                "sd": row["sd"],
                "n": row["n"],
                "method": row["method"],
                "site": row["site"],
                "when": when(row["path"], row["exec_started"], row["collected_at"]),
            }
        )
    return out


def record_detail(db: sqlite3.Connection, record_id: str) -> dict | None:
    row = db.execute(
        "SELECT r.*, e.started_at AS exec_started, e.finished_at AS exec_finished "
        "FROM records r LEFT JOIN executions e ON e.id = r.exec_id WHERE r.id = ?",
        (record_id,),
    ).fetchone()
    if row is None:
        return None
    metrics = [
        dict(m)
        for m in db.execute("SELECT name,value,unit,sd,n,method,site FROM metrics WHERE record_id=?", (record_id,))
    ]
    return {
        "record": row["id"],
        "project": row["project"],
        "stage": row["stage"],
        "status": row["status"],
        "params": json.loads(row["params"] or "{}"),
        "env": json.loads(row["env"] or "{}"),
        "exec": row["exec_id"],
        "path": row["path"],
        "when": when(row["path"], row["exec_started"], row["collected_at"]),
        "executed_at": row["exec_started"] or "",
        "finished_at": row["exec_finished"] or "",
        "metrics": metrics,
    }
