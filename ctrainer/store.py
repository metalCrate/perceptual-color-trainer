"""SQLite persistence.

Design rules:

* Trials are inserted as ``pending`` when generated (so an interrupted session
  can be recovered and audited) and committed exactly once. Triggers make a
  committed trial immutable and forbid deleting trials.
* The event table is append-only.
* Controller state is never stored as the source of truth: it is rebuilt by
  replaying committed valid non-anchor trials. Snapshots are stored per trial
  only for audit.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

SCHEMA_VERSION = 1

_SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sessions (
    id TEXT PRIMARY KEY,
    mode TEXT NOT NULL CHECK (mode IN ('practice', 'baseline', 'training', 'checkpoint')),
    protocol_version TEXT NOT NULL,
    protocol_sha256 TEXT NOT NULL,
    rng_seed TEXT NOT NULL,
    local_date TEXT NOT NULL,
    started_at TEXT NOT NULL,
    ended_at TEXT,
    status TEXT NOT NULL CHECK (status IN ('active', 'completed', 'ended_early', 'expired', 'abandoned')),
    client_info TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS blocks (
    id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL REFERENCES sessions(id),
    seq INTEGER NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('staircase')),
    region_id TEXT NOT NULL,
    axis TEXT NOT NULL CHECK (axis IN ('hue', 'lightness', 'chroma')),
    direction INTEGER NOT NULL CHECK (direction IN (1, -1)),
    feedback INTEGER NOT NULL CHECK (feedback IN (0, 1)),
    status TEXT NOT NULL CHECK (status IN ('active', 'finished', 'stopped')),
    result TEXT,
    UNIQUE (session_id, seq)
);

CREATE TABLE IF NOT EXISTS trials (
    id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL REFERENCES sessions(id),
    block_id TEXT NOT NULL REFERENCES blocks(id),
    seq INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    is_anchor INTEGER NOT NULL CHECK (is_anchor IN (0, 1)),
    region_id TEXT NOT NULL,
    axis TEXT NOT NULL CHECK (axis IN ('hue', 'lightness', 'chroma')),
    direction INTEGER NOT NULL CHECK (direction IN (1, -1)),
    requested_de00 REAL NOT NULL,
    reference_lab TEXT NOT NULL,
    deviant_target_lab TEXT NOT NULL,
    reference_achieved_lab TEXT NOT NULL,
    deviant_achieved_lab TEXT NOT NULL,
    achieved_de00 REAL NOT NULL,
    quantization_gap REAL NOT NULL,
    reference_patch_sha256 TEXT NOT NULL,
    deviant_patch_sha256 TEXT NOT NULL,
    deviant_interval INTEGER NOT NULL CHECK (deviant_interval IN (1, 2)),
    controller_before TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('pending', 'valid', 'invalid')),
    invalid_reason TEXT,
    response INTEGER CHECK (response IS NULL OR response IN (1, 2)),
    correct INTEGER CHECK (correct IS NULL OR correct IN (0, 1)),
    rt_ms REAL,
    client_report TEXT,
    controller_after TEXT,
    committed_at TEXT,
    UNIQUE (block_id, seq)
);

CREATE INDEX IF NOT EXISTS trials_block ON trials(block_id, seq);

CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    session_id TEXT,
    kind TEXT NOT NULL,
    payload TEXT NOT NULL DEFAULT '{}'
);

CREATE TRIGGER IF NOT EXISTS trials_no_delete BEFORE DELETE ON trials
BEGIN SELECT RAISE(ABORT, 'trials are append-only'); END;

CREATE TRIGGER IF NOT EXISTS trials_commit_once BEFORE UPDATE ON trials
WHEN OLD.status != 'pending'
BEGIN SELECT RAISE(ABORT, 'committed trials are immutable'); END;

CREATE TRIGGER IF NOT EXISTS trials_stimulus_fixed BEFORE UPDATE ON trials
WHEN NEW.requested_de00 IS NOT OLD.requested_de00
  OR NEW.deviant_interval IS NOT OLD.deviant_interval
  OR NEW.reference_patch_sha256 IS NOT OLD.reference_patch_sha256
  OR NEW.deviant_patch_sha256 IS NOT OLD.deviant_patch_sha256
  OR NEW.is_anchor IS NOT OLD.is_anchor
BEGIN SELECT RAISE(ABORT, 'stimulus fields are fixed at generation'); END;

CREATE TRIGGER IF NOT EXISTS events_no_update BEFORE UPDATE ON events
BEGIN SELECT RAISE(ABORT, 'events are append-only'); END;

CREATE TRIGGER IF NOT EXISTS events_no_delete BEFORE DELETE ON events
BEGIN SELECT RAISE(ABORT, 'events are append-only'); END;
"""


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")


def connect(path: str | Path, *, create: bool = False) -> sqlite3.Connection:
    """Open a database. ``create=False`` refuses to invent a missing file."""
    p = Path(path)
    if not create and not p.exists():
        raise FileNotFoundError(f"database not found: {p}")
    conn = sqlite3.connect(str(p), isolation_level=None, check_same_thread=False, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=5000")
    conn.executescript(_SCHEMA)
    conn.execute(
        "INSERT OR IGNORE INTO meta(key, value) VALUES ('schema_version', ?)", (str(SCHEMA_VERSION),)
    )
    return conn


def log_event(conn: sqlite3.Connection, kind: str, session_id: str | None = None, **payload) -> None:
    conn.execute(
        "INSERT INTO events(ts, session_id, kind, payload) VALUES (?, ?, ?, ?)",
        (utc_now(), session_id, kind, json.dumps(payload, sort_keys=True)),
    )


def dumps(obj) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"))
