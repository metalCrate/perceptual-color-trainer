"""Multi-device sync through a folder that a cloud service already syncs.

Each device keeps its own database and writes one snapshot file of it into
the sync folder: ``ctrainer-<name>-<id>.ctsync``. A device writes only its own
file, so the cloud service never has two devices editing one file. Before
every session (and when the page loads) the app merges the other devices'
files into its own database.

Merge rules (rows are never deleted or rewritten, except as listed):

* The assignment is copied once to a device that has none. Two devices with
  different assignments are a hard error: nothing is merged.
* A session belongs to the device that ran it (``sessions.device_id``). Only
  that device's own file is trusted for its sessions, blocks, parts and trials,
  so a stale copy relayed by a third device can never overwrite newer data.
* Trials are added if missing; a trial still pending locally takes the owner's
  committed version (the commit-once rule still holds).
* A baseline or checkpoint run finished on another device marks the plan item
  done here.
* Events merge by uid. Missed days are recomputed: a day logged as missed on
  one device is withdrawn (and the withdrawal logged) if another device ran a
  registered session that day.
* Two registered sessions on the same local day on different devices are both
  kept and flagged with a ``duplicate_day`` event for the analysis to decide.
"""

from __future__ import annotations

import os
import re
import shutil
import sqlite3
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from ctrainer import store
from ctrainer.store import log_event, utc_now

SUFFIX = ".ctsync"


class SyncError(Exception):
    pass


# ------------------------------------------------------------------ settings
def sync_dir(conn) -> Path | None:
    v = store.get_meta(conn, "sync_dir")
    return Path(v) if v else None


def configure(conn, *, folder: str | None = None, label: str | None = None) -> None:
    if folder is not None:
        folder = folder.strip()
        if folder:
            p = Path(folder).expanduser()
            if not p.is_dir():
                raise SyncError(f"folder not found: {p}")
            store.set_meta(conn, "sync_dir", str(p.resolve()))
        else:
            conn.execute("DELETE FROM meta WHERE key = 'sync_dir'")
        log_event(conn, "sync_configured", None, folder=folder or None)
    if label is not None:
        label = re.sub(r"\s+", " ", label).strip()[:40]
        if not label:
            raise SyncError("the device name cannot be empty")
        store.set_meta(conn, "device_label", label)
        log_event(conn, "device_renamed", None, label=label)


def _slug(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9]+", "-", text).strip("-").lower()[:24] or "device"


def own_filename(conn) -> str:
    return f"ctrainer-{_slug(store.get_meta(conn, 'device_label') or '')}-{store.device_id(conn)[:8]}{SUFFIX}"


# ------------------------------------------------------------------ snapshot
def write_snapshot_to(conn, dest: Path) -> Path:
    """Consistent copy of the whole database, written atomically."""
    dest = Path(dest)
    tmp = dest.with_name("." + dest.name + ".tmp")
    if tmp.exists():
        tmp.unlink()
    out = sqlite3.connect(str(tmp))
    try:
        conn.backup(out)
        out.execute("PRAGMA journal_mode=DELETE")
    finally:
        out.close()
    os.replace(tmp, dest)
    return dest


def write_snapshot(conn) -> Path | None:
    folder = sync_dir(conn)
    if folder is None:
        return None
    if not folder.is_dir():
        raise SyncError(f"sync folder not reachable: {folder}")
    mine = store.device_id(conn)[:8]
    # A renamed device leaves its old file behind; remove only our own.
    for old in folder.glob(f"ctrainer-*-{mine}{SUFFIX}"):
        if old.name != own_filename(conn):
            old.unlink()
    path = write_snapshot_to(conn, folder / own_filename(conn))
    store.set_meta(conn, "last_snapshot_at", utc_now())
    return path


# ------------------------------------------------------------------ import
def import_folder(conn) -> list[dict]:
    """Merge every other device's file in the sync folder. One report per file."""
    folder = sync_dir(conn)
    if folder is None or not folder.is_dir():
        return []
    reports = []
    for f in sorted(folder.glob(f"*{SUFFIX}")):
        if f.name.endswith(store.device_id(conn)[:8] + SUFFIX):
            continue
        reports.append(import_file(conn, f))
    store.set_meta(conn, "last_import_at", utc_now())
    return reports


def import_file(conn, path: Path) -> dict:
    """Copy the file first (a cloud client may be rewriting it), then merge."""
    path = Path(path)
    mtime = datetime.fromtimestamp(path.stat().st_mtime, timezone.utc).isoformat(timespec="seconds")
    with tempfile.TemporaryDirectory() as td:
        local = Path(td) / "remote.db"
        shutil.copyfile(path, local)
        try:
            return {"file": path.name, "file_time": mtime, **merge(conn, local)}
        except SyncError as exc:
            log_event(conn, "sync_refused", None, file=path.name, reason=str(exc))
            return {"file": path.name, "file_time": mtime, "ok": False, "error": str(exc)}


def _cols(conn, table: str) -> list[str]:
    return [r[1] for r in conn.execute(f"PRAGMA main.table_info({table})")]


def merge(conn, remote_path: Path) -> dict:
    try:
        probe = sqlite3.connect(f"file:{remote_path}?mode=ro", uri=True)
        ok = probe.execute("PRAGMA quick_check").fetchone()[0]
        meta = dict(probe.execute("SELECT key, value FROM meta").fetchall())
        probe.close()
    except sqlite3.DatabaseError as exc:
        raise SyncError(f"not a readable data file: {exc}") from exc
    if ok != "ok":
        raise SyncError("the file is damaged (integrity check failed)")
    other = meta.get("device_id")
    if not other:
        raise SyncError("the file has no device id (made by an older version of the app)")
    if other == store.device_id(conn):
        raise SyncError("this file comes from this device")
    if meta.get("schema_version") != str(store.SCHEMA_VERSION):
        raise SyncError(f"the other device runs data format {meta.get('schema_version')}, this one"
                        f" {store.SCHEMA_VERSION}: update the app on both devices")
    label = meta.get("device_label") or other[:8]
    store.set_meta(conn, f"device_label:{other}", label)

    conn.execute("ATTACH DATABASE ? AS r", (str(remote_path),))
    try:
        conn.execute("BEGIN IMMEDIATE")
        try:
            counts = _merge_locked(conn, other, label)
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
    finally:
        conn.execute("DETACH DATABASE r")
    return {"ok": True, "device_id": other, "device": label, **counts}


def _merge_locked(conn, other: str, label: str) -> dict:
    added = {}
    # 1. assignment
    mine_a = conn.execute("SELECT * FROM main.assignment").fetchone()
    theirs_a = conn.execute("SELECT * FROM r.assignment").fetchone()
    if theirs_a is not None:
        if mine_a is None:
            if conn.execute("SELECT 1 FROM main.sessions WHERE mode != 'practice' LIMIT 1").fetchone():
                raise SyncError("this device has registered sessions but no assignment")
            cols = ", ".join(_cols(conn, "assignment"))
            conn.execute(f"INSERT INTO main.assignment({cols}) SELECT {cols} FROM r.assignment")
            log_event(conn, "assignment_imported", None, from_device=other,
                      assignment_sha256=theirs_a["assignment_sha256"])
            added["assignment"] = 1
        else:
            if (mine_a["assignment_sha256"] != theirs_a["assignment_sha256"]
                    or mine_a["seed_sha256"] != theirs_a["seed_sha256"]):
                raise SyncError(f"{label} has a different assignment. Each device must get the assignment"
                                " by syncing from the first device, never by running `assign` again.")
            if mine_a["start_local_date"] is None and theirs_a["start_local_date"] is not None:
                conn.execute("UPDATE main.assignment SET start_local_date = ? WHERE id = 1",
                             (theirs_a["start_local_date"],))
            elif (mine_a["start_local_date"] and theirs_a["start_local_date"]
                  and mine_a["start_local_date"] != theirs_a["start_local_date"]):
                raise SyncError(f"{label} started the study on a different date")
    # 2. plan
    cols = ", ".join(_cols(conn, "plan_items"))
    n0 = conn.total_changes
    conn.execute(f"INSERT OR IGNORE INTO main.plan_items({cols}) SELECT {cols} FROM r.plan_items")
    added["plan_items"] = conn.total_changes - n0

    owned = "SELECT id FROM r.sessions WHERE device_id = :dev"
    # 3. sessions, blocks, task blocks, parts: the owner's file is authoritative.
    for table, key in (("sessions", "id"), ("blocks", "id"), ("task_blocks", "id"),
                       ("session_parts", "session_id, part")):
        cl = _cols(conn, table)
        where = "device_id = :dev" if table == "sessions" else f"session_id IN ({owned})"
        sets = ", ".join(f"{c} = excluded.{c}" for c in cl if c not in key.split(", "))
        n0 = conn.total_changes
        conn.execute(
            f"INSERT INTO main.{table}({', '.join(cl)}) SELECT {', '.join(cl)} FROM r.{table} WHERE {where} AND true"
            f" ON CONFLICT({key}) DO UPDATE SET {sets}", {"dev": other})
        added[table] = conn.total_changes - n0
    # 4. trials: add missing; a locally pending copy takes the owner's commit.
    for table, mutable in (
        ("trials", ["status", "invalid_reason", "response", "correct", "rt_ms", "client_report",
                    "controller_after", "committed_at"]),
        ("task_trials", ["status", "invalid_reason", "response", "score", "rt_ms", "client_report", "committed_at"]),
    ):
        cl = ", ".join(_cols(conn, table))
        n0 = conn.total_changes
        conn.execute(f"INSERT OR IGNORE INTO main.{table}({cl}) SELECT {cl} FROM r.{table}"
                     f" WHERE session_id IN ({owned})", {"dev": other})
        sel = ", ".join(mutable)
        conn.execute(
            f"UPDATE main.{table} SET ({sel}) = (SELECT {sel} FROM r.{table} x WHERE x.id = main.{table}.id)"
            f" WHERE status = 'pending' AND id IN (SELECT id FROM r.{table} WHERE status != 'pending'"
            f" AND session_id IN ({owned}))", {"dev": other})
        added[table] = conn.total_changes - n0
    # 5. plan items finished elsewhere
    for row in conn.execute(
        "SELECT p.id, p.block_id FROM r.plan_items p JOIN r.blocks b ON b.id = p.block_id"
        f" WHERE p.status = 'done' AND b.session_id IN ({owned})", {"dev": other}).fetchall():
        conn.execute("UPDATE main.plan_items SET status = 'done', block_id = ? WHERE id = ? AND status != 'done'",
                     (row[1], row[0]))
    # 6. events, by uid; events written before uids existed belong to the file's device.
    n0 = conn.total_changes
    conn.execute(
        "INSERT OR IGNORE INTO main.events(ts, session_id, kind, payload, uid)"
        " SELECT ts, session_id, kind, payload, COALESCE(uid, :dev || ':legacy:' || id) FROM r.events"
        " WHERE uid IS NULL OR uid LIKE :dev || ':%'", {"dev": other})
    added["events"] = conn.total_changes - n0
    # 7. missed days: union, then withdraw any day that a device did run.
    ran = "SELECT local_date FROM main.sessions WHERE mode != 'practice'"
    conn.execute(f"INSERT OR IGNORE INTO main.missed_days SELECT * FROM r.missed_days WHERE local_date NOT IN ({ran})")
    held = conn.execute(
        "SELECT local_date FROM main.missed_days WHERE local_date IN"
        " (SELECT local_date FROM main.sessions WHERE mode != 'practice')").fetchall()
    for (d,) in held:
        conn.execute("DELETE FROM main.missed_days WHERE local_date = ?", (d,))
        log_event(conn, "missed_day_withdrawn", None, local_date=d, reason="session found on another device")
    # 8. duplicate days across devices
    for d, n in conn.execute(
        "SELECT local_date, COUNT(DISTINCT device_id) FROM main.sessions WHERE mode != 'practice'"
        " GROUP BY local_date HAVING COUNT(DISTINCT device_id) > 1").fetchall():
        if not conn.execute("SELECT 1 FROM main.events WHERE kind = 'duplicate_day' AND payload LIKE ?",
                            (f'%"{d}"%',)).fetchone():
            log_event(conn, "duplicate_day", None, local_date=d, devices=n)
    log_event(conn, "sync_import", None, from_device=other, **{k: v for k, v in added.items() if v})
    return {"added": {k: v for k, v in added.items() if v}}


# ------------------------------------------------------------------ status
def status(conn) -> dict:
    me = store.device_id(conn)
    folder = sync_dir(conn)
    devices = []
    for dev, n, last in conn.execute(
        "SELECT device_id, COUNT(*), MAX(local_date) FROM sessions WHERE mode != 'practice' GROUP BY device_id"):
        devices.append({"device": store.get_meta(conn, "device_label") if dev == me
                        else store.get_meta(conn, f"device_label:{dev}") or dev[:8],
                        "this_device": dev == me, "sessions": n, "last_session_date": last})
    files = []
    if folder and folder.is_dir():
        for f in sorted(folder.glob(f"*{SUFFIX}")):
            files.append({"file": f.name, "this_device": f.name == own_filename(conn),
                          "modified": datetime.fromtimestamp(f.stat().st_mtime, timezone.utc)
                          .isoformat(timespec="seconds")})
    flags = [r[0] for r in conn.execute(
        "SELECT kind || ' ' || payload FROM events WHERE kind IN ('duplicate_day', 'sync_refused')"
        " GROUP BY kind, payload ORDER BY MAX(id) DESC LIMIT 5")]
    return {
        "device": store.get_meta(conn, "device_label"), "device_id": me[:8],
        "folder": str(folder) if folder else None,
        "folder_ok": bool(folder and folder.is_dir()),
        "last_import_at": store.get_meta(conn, "last_import_at"),
        "last_snapshot_at": store.get_meta(conn, "last_snapshot_at"),
        "devices": devices, "files": files, "flags": flags,
    }
