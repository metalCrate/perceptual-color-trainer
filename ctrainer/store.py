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
import platform
import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path

SCHEMA_VERSION = 4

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

CREATE TABLE IF NOT EXISTS assignment (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    created_at TEXT NOT NULL,
    algorithm TEXT NOT NULL,
    seed TEXT NOT NULL,
    seed_sha256 TEXT NOT NULL,
    assignment_json TEXT NOT NULL,
    assignment_sha256 TEXT NOT NULL,
    plan_seed TEXT NOT NULL,
    protocol_sha256 TEXT NOT NULL,
    start_local_date TEXT
);

CREATE TRIGGER IF NOT EXISTS assignment_no_delete BEFORE DELETE ON assignment
BEGIN SELECT RAISE(ABORT, 'the assignment is frozen'); END;

CREATE TRIGGER IF NOT EXISTS assignment_frozen BEFORE UPDATE ON assignment
WHEN NEW.seed IS NOT OLD.seed OR NEW.assignment_json IS NOT OLD.assignment_json
  OR NEW.assignment_sha256 IS NOT OLD.assignment_sha256 OR NEW.plan_seed IS NOT OLD.plan_seed
  OR NEW.algorithm IS NOT OLD.algorithm OR NEW.created_at IS NOT OLD.created_at
  OR (OLD.start_local_date IS NOT NULL AND NEW.start_local_date IS NOT OLD.start_local_date)
BEGIN SELECT RAISE(ABORT, 'the assignment is frozen'); END;

CREATE TABLE IF NOT EXISTS plan_items (
    id TEXT PRIMARY KEY,
    phase TEXT NOT NULL CHECK (phase IN ('baseline', 'checkpoint14', 'checkpoint28')),
    ord INTEGER NOT NULL,
    region_id TEXT NOT NULL,
    rep INTEGER NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('pending', 'running', 'done')),
    block_id TEXT,
    UNIQUE (phase, ord)
);

CREATE TRIGGER IF NOT EXISTS plan_no_delete BEFORE DELETE ON plan_items
BEGIN SELECT RAISE(ABORT, 'the plan is append-only'); END;

CREATE TRIGGER IF NOT EXISTS plan_fixed BEFORE UPDATE ON plan_items
WHEN NEW.phase IS NOT OLD.phase OR NEW.ord IS NOT OLD.ord OR NEW.region_id IS NOT OLD.region_id
  OR NEW.rep IS NOT OLD.rep OR OLD.status = 'done'
BEGIN SELECT RAISE(ABORT, 'plan items are fixed'); END;

CREATE TABLE IF NOT EXISTS session_parts (
    session_id TEXT NOT NULL REFERENCES sessions(id),
    part INTEGER NOT NULL,
    started_at TEXT NOT NULL,
    ended_at TEXT,
    end_reason TEXT,
    PRIMARY KEY (session_id, part)
);

CREATE TABLE IF NOT EXISTS missed_days (
    local_date TEXT PRIMARY KEY,
    day_index INTEGER NOT NULL,
    logged_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS task_blocks (
    id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL REFERENCES sessions(id),
    seq INTEGER NOT NULL,
    task TEXT NOT NULL,
    phase TEXT NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('measure', 'training')),
    feedback INTEGER NOT NULL CHECK (feedback IN (0, 1)),
    n_trials INTEGER NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('active', 'finished', 'stopped')),
    result TEXT,
    UNIQUE (session_id, seq)
);

CREATE TABLE IF NOT EXISTS task_trials (
    id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL REFERENCES sessions(id),
    block_id TEXT NOT NULL REFERENCES task_blocks(id),
    task TEXT NOT NULL,
    seq INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    stimulus TEXT NOT NULL,
    controller_before TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('pending', 'valid', 'invalid')),
    invalid_reason TEXT,
    response TEXT,
    score TEXT,
    rt_ms REAL,
    client_report TEXT,
    committed_at TEXT,
    UNIQUE (block_id, seq)
);

CREATE TRIGGER IF NOT EXISTS task_trials_no_delete BEFORE DELETE ON task_trials
BEGIN SELECT RAISE(ABORT, 'trials are append-only'); END;

CREATE TRIGGER IF NOT EXISTS task_trials_commit_once BEFORE UPDATE ON task_trials
WHEN OLD.status != 'pending' OR NEW.stimulus IS NOT OLD.stimulus
BEGIN SELECT RAISE(ABORT, 'committed trials are immutable'); END;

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
    _migrate(conn)
    return conn


_ADDED_COLUMNS = {
    "blocks": [("plan_item_id", "TEXT"), ("role", "TEXT NOT NULL DEFAULT 'measure'")],
    "trials": [("bg_min_de00", "REAL")],
    # v4: multi-device. A session belongs to the device that ran it; an event's
    # uid is "<device id>:<random>" so events from several devices merge.
    "sessions": [("device_id", "TEXT")],
    "events": [("uid", "TEXT")],
}


def _migrate(conn: sqlite3.Connection) -> None:
    """Add columns introduced after schema v1. Never drops or rewrites data."""
    for table, cols in _ADDED_COLUMNS.items():
        have = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
        for name, decl in cols:
            if name not in have:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {decl}")
    conn.execute(
        "INSERT INTO meta(key, value) VALUES ('schema_version', ?)"
        " ON CONFLICT(key) DO UPDATE SET value = excluded.value", (str(SCHEMA_VERSION),)
    )
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS events_uid ON events(uid)")
    if get_meta(conn, "device_id") is None:
        set_meta(conn, "device_id", str(uuid.uuid4()))
        set_meta(conn, "device_label", (platform.node() or "device")[:40])
    # Sessions from before v4 were all run on this device.
    conn.execute("UPDATE sessions SET device_id = ? WHERE device_id IS NULL", (device_id(conn),))


def get_meta(conn: sqlite3.Connection, key: str) -> str | None:
    row = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    return None if row is None else row[0]


def set_meta(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute("INSERT INTO meta(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                 (key, value))


def device_id(conn: sqlite3.Connection) -> str:
    return get_meta(conn, "device_id")


def log_event(conn: sqlite3.Connection, kind: str, session_id: str | None = None, **payload) -> None:
    conn.execute(
        "INSERT INTO events(ts, session_id, kind, payload, uid) VALUES (?, ?, ?, ?, ?)",
        (utc_now(), session_id, kind, json.dumps(payload, sort_keys=True), f"{device_id(conn)}:{uuid.uuid4().hex}"),
    )


def dumps(obj) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"))
