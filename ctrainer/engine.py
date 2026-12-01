"""Session and trial engine for sequential-reference 2IFC staircases.

All state lives in SQLite; this module holds no session state in memory, so a
server restart loses nothing and a re-sent response is answered from the
stored trial instead of being scored twice.

Session structure
-----------------
* practice    one staircase on a practice colour; never counts as data.
* baseline    the baseline plan items (24 staircases), interleaved up to 5 at
              a time, in parts of at most 15 minutes active time with breaks.
              Unfinished items carry over to the next day's session.
* checkpoint  Day 14 and Day 28: one staircase per assignment region.
* training    150 trials on the matched-training regions, interleaved, each
              region's staircase continuing from previous training sessions.
"""

from __future__ import annotations

import base64
import dataclasses
import hashlib
import json
import random
import secrets
import sqlite3
import uuid
from datetime import date, datetime, timedelta, timezone

from ctrainer import assignment as assign_mod
from ctrainer import store
from ctrainer import dither
from ctrainer.color import delta_e00, lab_to_srgb8
from ctrainer.deviant import OutOfGamutError, solve_foil
from ctrainer.protocol import Protocol
from ctrainer.psi import PsiController
from ctrainer import tasks as tasks_mod
from ctrainer.staircase import Staircase
from ctrainer.store import dumps, log_event

REGISTERED = ("baseline", "checkpoint", "training")


class EngineError(Exception):
    """A request the engine refuses (bad state or bad input)."""


def _clock() -> datetime:
    return datetime.now(timezone.utc)


_ROLLOVER: dict[str, int] = {}


def _rollover_hour() -> int:
    if "h" not in _ROLLOVER:
        _ROLLOVER["h"] = int(Protocol.load().raw["session"].get("day_rollover_hour", 0))
    return _ROLLOVER["h"]


def _today() -> date:
    """The study day: local date, rolling over at ``session.day_rollover_hour`` (04:00)."""
    return (_clock().astimezone() - timedelta(hours=_rollover_hour())).date()


def _parse(ts: str) -> datetime:
    return datetime.fromisoformat(ts.replace("Z", "+00:00"))


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")


def utc_now() -> str:
    """Timestamps that drive session logic come from the engine clock."""
    return _iso(_clock())


class _tx:
    """BEGIN IMMEDIATE ... COMMIT/ROLLBACK."""

    def __init__(self, conn):
        self.conn = conn

    def __enter__(self):
        self.conn.execute("BEGIN IMMEDIATE")
        return self.conn

    def __exit__(self, exc_type, exc, tb):
        self.conn.execute("ROLLBACK" if exc_type else "COMMIT")
        return False


# --------------------------------------------------------------- assignment
def get_assignment(conn) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM assignment WHERE id = 1").fetchone()


def roles(conn) -> dict[str, str]:
    """Server-side only: region_id -> 'holdout' | 'training'. Never sent to the client."""
    row = get_assignment(conn)
    if row is None:
        return {}
    out = {}
    for p in json.loads(row["assignment_json"])["pairs"]:
        out[p["holdout"]] = "holdout"
        out[p["training"]] = "training"
    return out


def create_assignment(conn, protocol: Protocol) -> dict:
    """Generate the seed, the frozen assignment and the measurement plan once."""
    with _tx(conn):
        if get_assignment(conn) is not None:
            raise EngineError("an assignment already exists and is frozen")
        if conn.execute("SELECT 1 FROM sessions WHERE mode != 'practice' LIMIT 1").fetchone():
            raise EngineError("registered sessions exist; refusing to create an assignment")
        seed = secrets.token_hex(32)
        plan_seed = secrets.token_hex(16)
        a = assign_mod.derive(protocol, seed)
        conn.execute(
            "INSERT INTO assignment(id, created_at, algorithm, seed, seed_sha256, assignment_json,"
            " assignment_sha256, plan_seed, protocol_sha256) VALUES (1,?,?,?,?,?,?,?,?)",
            (utc_now(), a["algorithm"], seed, hashlib.sha256(seed.encode()).hexdigest(),
             assign_mod.canonical(a), assign_mod.sha(a), plan_seed, protocol.sha256),
        )
        _create_plan(conn, protocol, a, plan_seed)
        log_event(conn, "assignment_created", None, assignment_sha256=assign_mod.sha(a),
                  seed_sha256=hashlib.sha256(seed.encode()).hexdigest())
    return {"assignment_sha256": assign_mod.sha(a), "seed_sha256": hashlib.sha256(seed.encode()).hexdigest()}


def _create_plan(conn, protocol: Protocol, a: dict, plan_seed: str) -> None:
    assigned = sorted({p["holdout"] for p in a["pairs"]} | {p["training"] for p in a["pairs"]})
    everything = sorted(protocol.raw["regions"])
    b = protocol.raw["schedule"]["baseline"]
    rng = random.Random(f"{plan_seed}:baseline")
    first = [(r, 1) for r in everything] * 1
    rng.shuffle(first)
    items = list(first)
    for rep in range(2, max(b["assignment_region_reps"], b["other_region_reps"]) + 1):
        more = [(r, rep) for r in everything
                if rep <= (b["assignment_region_reps"] if r in assigned else b["other_region_reps"])]
        rng.shuffle(more)
        items += more
    phases = {"baseline": items}
    for cp in protocol.raw["schedule"]["checkpoints"]:
        order = [(r, 1) for r in assigned]
        random.Random(f"{plan_seed}:{cp['id']}").shuffle(order)
        phases[cp["id"]] = order
    for phase, seq in phases.items():
        for ord_, (region, rep) in enumerate(seq, 1):
            conn.execute(
                "INSERT INTO plan_items(id, phase, ord, region_id, rep, status) VALUES (?,?,?,?,?, 'pending')",
                (str(uuid.uuid4()), phase, ord_, region, rep),
            )


def verify_assignment(conn, protocol: Protocol) -> dict:
    row = get_assignment(conn)
    if row is None:
        return {"ok": False, "reason": "no assignment"}
    rederived = assign_mod.derive(protocol, row["seed"])
    ok = (assign_mod.sha(rederived) == row["assignment_sha256"]
          and assign_mod.canonical(rederived) == row["assignment_json"]
          and hashlib.sha256(row["seed"].encode()).hexdigest() == row["seed_sha256"])
    return {"ok": ok, "assignment_sha256": row["assignment_sha256"], "created_at": row["created_at"]}


# ---------------------------------------------------------------- day state
def _day_index(conn, today: date) -> int | None:
    a = get_assignment(conn)
    if a is None or a["start_local_date"] is None:
        return None
    return (today - date.fromisoformat(a["start_local_date"])).days + 1


def _phase_done(conn, phase: str, protocol: Protocol | None = None) -> bool:
    n = conn.execute("SELECT COUNT(*) FROM plan_items WHERE phase = ? AND status != 'done'", (phase,)).fetchone()[0]
    if n:
        return False
    protocol = protocol or Protocol.load()
    for task in protocol.raw.get("tasks", {}).get("order", []):
        if not _task_measured(conn, protocol, task, phase):
            return False
    return True


def _task_measured(conn, protocol: Protocol, task: str, phase: str) -> bool:
    """A finished measurement block exists and the task accepts its result
    (speeded odd-one-out continues a measurement that ended without an estimate, A8)."""
    mod = tasks_mod.registry()[task]
    check = getattr(mod, "measurement_complete", None)
    for r in conn.execute("SELECT result FROM task_blocks WHERE task = ? AND phase = ? AND role = 'measure'"
                          " AND status = 'finished'", (task, phase)):
        if check is None or check(protocol, json.loads(r["result"] or "null")):
            return True
    return False


def _prior_measure_trials(conn, task: str, phase: str) -> int:
    """Valid trials of finished (but incomplete) measurement blocks that a new block continues."""
    return conn.execute(
        "SELECT COUNT(*) FROM task_trials t JOIN task_blocks b ON b.id = t.block_id WHERE b.task = ? AND b.phase = ?"
        " AND b.role = 'measure' AND b.status = 'finished' AND t.status = 'valid'", (task, phase)).fetchone()[0]


def _topup_due(conn, protocol: Protocol, phase: str) -> bool:
    """A8: today's registered session is done, all discrimination runs of this
    measurement phase are done, and a task measurement ended without an
    estimate. One more session may continue it today."""
    if phase not in ("baseline", "checkpoint14", "checkpoint28"):
        return False
    if conn.execute("SELECT 1 FROM plan_items WHERE phase = ? AND status != 'done' LIMIT 1", (phase,)).fetchone():
        return False
    for task in protocol.raw.get("tasks", {}).get("order", []):
        if not _task_measured(conn, protocol, task, phase) and _prior_measure_trials(conn, task, phase):
            return True
    return False


def _phase_started(conn, phase: str) -> bool:
    return conn.execute(
        "SELECT 1 FROM plan_items WHERE phase = ? AND status != 'pending' LIMIT 1", (phase,)
    ).fetchone() is not None or conn.execute(
        "SELECT 1 FROM blocks b JOIN plan_items p ON p.id = b.plan_item_id WHERE p.phase = ? LIMIT 1", (phase,)
    ).fetchone() is not None


def next_phase(conn, today: date) -> str:
    """Which registered session today's session should be."""
    if get_assignment(conn) is None:
        return "no_assignment"
    if not _phase_done(conn, "baseline"):
        return "baseline"
    day = _day_index(conn, today) or 1
    if day >= 28:
        return "complete" if _phase_done(conn, "checkpoint28") else "checkpoint28"
    if day >= 14 and not _phase_done(conn, "checkpoint14"):
        return "checkpoint14"
    return "training"


def _close_stale(conn, today: date) -> None:
    """End sessions from earlier days that were left open."""
    for s in conn.execute("SELECT * FROM sessions WHERE status = 'active' AND device_id = ?",
                          (store.device_id(conn),)).fetchall():
        # Strictly earlier: a session dated by the old midnight rule can be "ahead" of
        # today's 04:00 study day right after the update, and must not be closed.
        if s["local_date"] < today.isoformat():
            _end_session_locked(conn, s["id"], "day_over")


def today_state(conn, protocol: Protocol) -> dict:
    """What the participant page should offer. Contains no assignment roles."""
    today = _today()
    with _tx(conn):
        _close_stale(conn, today)
    me = store.device_id(conn)
    s = conn.execute(
        "SELECT * FROM sessions WHERE status = 'active' AND device_id = ? ORDER BY started_at DESC LIMIT 1", (me,)
    ).fetchone()
    if s is not None:
        part = _last_part(conn, s["id"])
        paused = part is not None and part["ended_at"] is not None
        wait = 0
        if paused:
            wait = max(0, protocol.raw["session"]["min_break_seconds"] - (_clock() - _parse(part["ended_at"])).total_seconds())
        return {"state": "paused" if paused else "running", "session_id": s["id"], "mode": s["mode"],
                "part": part["part"] if part else 0, "resume_in_s": round(wait), **_remaining(conn, s["id"])}
    elsewhere = conn.execute(
        "SELECT device_id FROM sessions WHERE status = 'active' AND device_id != ? AND local_date = ?"
        " AND mode != 'practice' LIMIT 1", (me, today.isoformat())).fetchone()
    if elsewhere:
        return {"state": "elsewhere", "device": device_label(conn, elsewhere[0])}
    phase = next_phase(conn, today)
    done_today = conn.execute(
        "SELECT 1 FROM sessions WHERE mode != 'practice' AND local_date = ? LIMIT 1", (today.isoformat(),)
    ).fetchone() is not None
    if phase in ("no_assignment", "complete"):
        return {"state": phase}
    topup = done_today and _topup_due(conn, protocol, phase)
    if done_today and not topup:
        return {"state": "done_today"}
    out = {"state": "ready", "phase": "checkpoint" if phase.startswith("checkpoint") else phase,
           "day": _day_index(conn, today) or 1}
    if topup:
        out["topup"] = True
    if phase.startswith("checkpoint"):
        base = measurement_device(conn)
        if base and base != me:
            out["device_note"] = (f"Baseline was measured on {device_label(conn, base)}. Run checkpoints on that"
                                  " device too, or screen differences will mix into the result.")
    return out


def device_label(conn, dev: str) -> str:
    if dev == store.device_id(conn):
        return store.get_meta(conn, "device_label") or "this device"
    return store.get_meta(conn, f"device_label:{dev}") or f"device {dev[:8]}"


def measurement_device(conn) -> str | None:
    """The device that ran most of the baseline."""
    row = conn.execute(
        "SELECT s.device_id, COUNT(*) n FROM trials t JOIN sessions s ON s.id = t.session_id"
        " WHERE s.mode = 'baseline' AND t.status = 'valid' GROUP BY s.device_id ORDER BY n DESC LIMIT 1").fetchone()
    return row[0] if row else None


def _remaining(conn, session_id) -> dict:
    n = total = 0
    for table in ("blocks", "task_blocks"):
        n += conn.execute(f"SELECT COUNT(*) FROM {table} WHERE session_id = ? AND status = 'active'", (session_id,)).fetchone()[0]
        total += conn.execute(f"SELECT COUNT(*) FROM {table} WHERE session_id = ?", (session_id,)).fetchone()[0]
    return {"blocks_left": n, "blocks_total": total}


# ------------------------------------------------------------------ sessions
def start_session(conn, protocol: Protocol, *, mode: str = "registered",
                  region_ids: list[str] | None = None, client_info: dict | None = None,
                  practice_task: str | None = None) -> str:
    today = _today()
    with _tx(conn):
        _close_stale(conn, today)
        active = conn.execute("SELECT id FROM sessions WHERE status = 'active' AND device_id = ?",
                              (store.device_id(conn),)).fetchone()
        if active:
            raise EngineError(f"another session is active: {active['id']}")
        if mode == "practice":
            sid = _insert_session(conn, protocol, "practice", today, client_info)
            if practice_task:
                if practice_task not in tasks_mod.registry():
                    raise EngineError(f"unknown task: {practice_task}")
                _insert_task_block(conn, protocol, sid, 1, practice_task, "practice", "training", True,
                                   int(protocol.raw["tasks"].get("practice_trials", 6)))
            else:
                ids = region_ids or ["P1"]
                for r in ids:
                    if not protocol.region(r).practice:
                        raise EngineError("practice sessions may only use practice regions")
                for seq, r in enumerate(ids, 1):
                    _insert_block(conn, protocol, sid, seq, protocol.region(r), "measure", "practice", None)
        elif mode == "registered":
            sid = _start_registered(conn, protocol, today, client_info)
        else:
            raise EngineError(f"unknown mode: {mode}")
        conn.execute("INSERT INTO session_parts(session_id, part, started_at) VALUES (?, 1, ?)", (sid, utc_now()))
        log_event(conn, "session_started", sid, mode=mode, protocol_sha256=protocol.sha256)
    return sid


def _insert_session(conn, protocol, mode, today, client_info) -> str:
    sid = str(uuid.uuid4())
    conn.execute(
        "INSERT INTO sessions(id, mode, protocol_version, protocol_sha256, rng_seed, local_date,"
        " started_at, status, client_info, device_id) VALUES (?,?,?,?,?,?,?,?,?,?)",
        (sid, mode, protocol.raw["version"], protocol.sha256, secrets.token_hex(16), today.isoformat(),
         utc_now(), "active", dumps(client_info or {}), store.device_id(conn)),
    )
    return sid


def _insert_block(conn, protocol, sid, seq, region, role, mode, plan_item_id) -> str:
    bid = str(uuid.uuid4())
    feedback = 1 if protocol.raw["feedback"][mode] else 0
    conn.execute(
        "INSERT INTO blocks(id, session_id, seq, kind, region_id, axis, direction, feedback, status,"
        " plan_item_id, role) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (bid, sid, seq, "staircase", region.region_id, region.axis, region.direction, feedback, "active",
         plan_item_id, role),
    )
    return bid


def _start_registered(conn, protocol, today, client_info) -> str:
    a = get_assignment(conn)
    if a is None:
        raise EngineError("no assignment yet: run `python -m ctrainer assign` first")
    topup = False
    if conn.execute(
        "SELECT 1 FROM sessions WHERE mode != 'practice' AND local_date = ? LIMIT 1", (today.isoformat(),)
    ).fetchone():
        topup = _topup_due(conn, protocol, next_phase(conn, today))
        if not topup:
            raise EngineError("today's session has already been run")
    if a["start_local_date"] is None:
        conn.execute("UPDATE assignment SET start_local_date = ? WHERE id = 1", (today.isoformat(),))
    _log_missed_days(conn, today)
    phase = next_phase(conn, today)
    if phase in ("no_assignment", "complete"):
        raise EngineError(f"no session to run: {phase}")
    if phase == "checkpoint28" and not _phase_started(conn, "checkpoint14"):
        log_event(conn, "checkpoint_missed", None, checkpoint="checkpoint14")
    mode = "checkpoint" if phase.startswith("checkpoint") else phase
    sid = _insert_session(conn, protocol, mode, today, client_info)
    if topup:
        log_event(conn, "measurement_topup", sid, phase=phase)
    if phase == "training":
        trained = sorted(r for r, role in roles(conn).items() if role == "training")
        random.Random(f"{a['plan_seed']}:{sid}").shuffle(trained)
        for seq, r in enumerate(trained, 1):
            _insert_block(conn, protocol, sid, seq, protocol.region(r), "training", "training", None)
    else:
        items = conn.execute(
            "SELECT * FROM plan_items WHERE phase = ? AND status != 'done' ORDER BY ord", (phase,)
        ).fetchall()
        for seq, it in enumerate(items, 1):
            bid = _insert_block(conn, protocol, sid, seq, protocol.region(it["region_id"]), "measure", mode, it["id"])
            conn.execute("UPDATE plan_items SET status = 'running', block_id = ? WHERE id = ?", (bid, it["id"]))
    _add_task_blocks(conn, protocol, sid, phase, mode)
    return sid


def _insert_task_block(conn, protocol, sid, seq, task, phase, role, feedback, n) -> str:
    bid = str(uuid.uuid4())
    conn.execute(
        "INSERT INTO task_blocks(id, session_id, seq, task, phase, role, feedback, n_trials, status)"
        " VALUES (?,?,?,?,?,?,?,?, 'active')",
        (bid, sid, seq, task, phase, role, int(bool(feedback)), n),
    )
    return bid


def _add_task_blocks(conn, protocol, sid, phase, mode) -> None:
    """Secondary tasks follow discrimination each day. A measurement block is
    added until one has been completed for that phase."""
    if "tasks" not in protocol.raw:
        return
    role = "training" if phase == "training" else "measure"
    feedback = bool(protocol.raw["feedback"][mode])
    reg = tasks_mod.registry()
    for seq, task in enumerate(protocol.raw["tasks"]["order"], 1):
        n = reg[task].n_trials(protocol, role)
        if role == "measure":
            if _task_measured(conn, protocol, task, phase):
                continue
            n = max(1, n - _prior_measure_trials(conn, task, phase))  # continuing an unfinished measurement
        _insert_task_block(conn, protocol, sid, seq, task, phase, role, feedback, n)


def _log_missed_days(conn, today: date) -> None:
    a = get_assignment(conn)
    start = date.fromisoformat(a["start_local_date"])
    held = {r[0] for r in conn.execute("SELECT DISTINCT local_date FROM sessions WHERE mode != 'practice'")}
    d = start
    while d < today:
        if d.isoformat() not in held:
            conn.execute(
                "INSERT OR IGNORE INTO missed_days(local_date, day_index, logged_at) VALUES (?,?,?)",
                (d.isoformat(), (d - start).days + 1, utc_now()),
            )
        d += timedelta(days=1)


def _last_part(conn, sid) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM session_parts WHERE session_id = ? ORDER BY part DESC LIMIT 1", (sid,)
    ).fetchone()


def pause_session(conn, session_id: str, reason: str = "participant") -> dict:
    with _tx(conn):
        s = _session(conn, session_id)
        if s["status"] != "active":
            raise EngineError(f"session is {s['status']}")
        _end_part(conn, session_id, reason)
    return {"status": "paused"}


def _end_part(conn, sid, reason, at: str | None = None) -> None:
    part = _last_part(conn, sid)
    if part is not None and part["ended_at"] is None:
        conn.execute(
            "UPDATE session_parts SET ended_at = ?, end_reason = ? WHERE session_id = ? AND part = ?",
            (at or utc_now(), reason, sid, part["part"]),
        )
        log_event(conn, "part_ended", sid, part=part["part"], reason=reason)


def _void_pending(conn, sid, reason) -> None:
    """A trial that was handed out but never answered is closed as invalid, never re-shown."""
    for table in ("trials", "task_trials"):
        for t in conn.execute(f"SELECT id FROM {table} WHERE session_id = ? AND status = 'pending'", (sid,)).fetchall():
            conn.execute(
                f"UPDATE {table} SET status = 'invalid', invalid_reason = ?, committed_at = ? WHERE id = ?",
                (reason, utc_now(), t["id"]),
            )
            log_event(conn, "trial_voided", sid, trial_id=t["id"], reason=reason)


def _last_activity(conn, sid) -> datetime:
    part = _last_part(conn, sid)
    times = [part["started_at"]] if part else []
    for table in ("trials", "task_trials"):
        row = conn.execute(
            f"SELECT MAX(created_at), MAX(committed_at) FROM {table} WHERE session_id = ?", (sid,)
        ).fetchone()
        times += [t for t in row if t]
    return max(_parse(t) for t in times)


def log_client_event(conn, session_id: str, kind: str, detail: dict | None = None) -> dict:
    if kind not in ("page_hidden", "page_visible", "page_closing", "window_blur", "window_focus", "error"):
        raise EngineError(f"unknown client event: {kind}")
    with _tx(conn):
        _session(conn, session_id)
        log_event(conn, f"client_{kind}", session_id, **(detail or {}))
    return {"logged": True}


def resume_session(conn, protocol: Protocol, session_id: str) -> dict:
    with _tx(conn):
        _close_stale(conn, _today())
        s = _session(conn, session_id)
        if s["status"] != "active":
            raise EngineError(f"session is {s['status']}")
        part = _last_part(conn, session_id)
        if part["ended_at"] is None:
            return {"status": "running", "part": part["part"]}
        waited = (_clock() - _parse(part["ended_at"])).total_seconds()
        need = protocol.raw["session"]["min_break_seconds"]
        if waited < need:
            raise EngineError(f"take a break of at least {need} s before continuing")
        _void_pending(conn, session_id, "interrupted:paused")
        conn.execute(
            "INSERT INTO session_parts(session_id, part, started_at) VALUES (?,?,?)",
            (session_id, part["part"] + 1, utc_now()),
        )
        log_event(conn, "part_started", session_id, part=part["part"] + 1, break_s=round(waited))
    return {"status": "running", "part": part["part"] + 1}


def end_session(conn, session_id: str, reason: str = "participant") -> dict:
    with _tx(conn):
        _end_session_locked(conn, session_id, reason)
    return {"status": _session(conn, session_id)["status"]}


def _end_session_locked(conn, session_id, reason) -> None:
    s = _session(conn, session_id)
    if s["status"] != "active":
        return
    _end_part(conn, session_id, reason)
    _void_pending(conn, session_id, "interrupted:session_closed")
    conn.execute("UPDATE sessions SET status = 'ended_early', ended_at = ? WHERE id = ?", (utc_now(), session_id))
    for b in conn.execute("SELECT * FROM blocks WHERE session_id = ? AND status = 'active'", (session_id,)).fetchall():
        conn.execute("UPDATE blocks SET status = 'stopped' WHERE id = ?", (b["id"],))
        if b["plan_item_id"]:
            # An unfinished staircase is restarted from scratch next time; its trials stay as data.
            conn.execute(
                "UPDATE plan_items SET status = 'pending', block_id = NULL WHERE id = ? AND status = 'running'",
                (b["plan_item_id"],),
            )
    conn.execute("UPDATE task_blocks SET status = 'stopped' WHERE session_id = ? AND status = 'active'", (session_id,))
    log_event(conn, "session_ended_early", session_id, reason=reason)


def _session(conn, session_id) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM sessions WHERE id = ?", (session_id,)).fetchone()
    if row is None:
        raise EngineError(f"unknown session: {session_id}")
    return row


# --------------------------------------------------------------- staircases
def _tracking(protocol: Protocol):
    big = 10 ** 9
    return dataclasses.replace(protocol.staircase, target_reversals=big, max_valid_trials=big,
                               censor_consecutive_bound_hits=big)


def block_staircase(conn, protocol: Protocol, block_id: str):
    """Controller for a block: Psi for measurement runs, the staircase for training."""
    block = conn.execute("SELECT * FROM blocks WHERE id = ?", (block_id,)).fetchone()
    if block["role"] == "training":
        rows = conn.execute(
            "SELECT t.correct FROM trials t JOIN blocks b ON b.id = t.block_id"
            " WHERE b.role = 'training' AND t.region_id = ? AND t.status = 'valid' AND t.is_anchor = 0"
            " ORDER BY t.committed_at, t.rowid", (block["region_id"],),
        ).fetchall()
        return Staircase.replay(_tracking(protocol), [r["correct"] for r in rows])
    rows = conn.execute(
        "SELECT correct, requested_de00 FROM trials WHERE block_id = ? AND status = 'valid' AND is_anchor = 0"
        " ORDER BY seq", (block_id,),
    ).fetchall()
    if protocol.raw.get("measurement", {}).get("method") == "psi":
        return PsiController.replay(protocol.raw["measurement"], [(r["requested_de00"], r["correct"]) for r in rows])
    return Staircase.replay(protocol.staircase, [r["correct"] for r in rows])


# -------------------------------------------------------------------- trials
def background_lab(protocol: Protocol) -> tuple[float, float, float]:
    return (float(protocol.raw["display"]["background_lstar"]), 0.0, 0.0)


def background_rgb(protocol: Protocol) -> list[int]:
    return list(lab_to_srgb8(background_lab(protocol)))


def _stimulus(protocol: Protocol, region, level: float):
    deviant_lab = solve_foil(region.lab, region.axis, region.direction, level, tolerance=0.002, max_iterations=48)
    ref_patch = dither.render_patch(dither.tile_for_lab(region.lab))
    dev_patch = dither.render_patch(dither.tile_for_lab(deviant_lab))
    ref_ach = dither.achieved_lab(ref_patch)
    dev_ach = dither.achieved_lab(dev_patch)
    achieved = delta_e00(ref_ach, dev_ach)
    bg = background_lab(protocol)
    return {
        "deviant_lab": deviant_lab,
        "ref_sha": dither.patch_sha256(ref_patch),
        "dev_sha": dither.patch_sha256(dev_patch),
        "ref_ach": ref_ach,
        "dev_ach": dev_ach,
        "achieved": achieved,
        "gap": abs(achieved - level),
        "bg_min": min(delta_e00(ref_ach, bg), delta_e00(dev_ach, bg)),
    }


def _b64(tile) -> str:
    return base64.b64encode(tile.tobytes()).decode("ascii")


def _client_spec(protocol: Protocol, trial: sqlite3.Row) -> dict:
    """What the browser receives. No region, axis, level, role or answer."""
    ref_tile = dither.tile_for_lab(json.loads(trial["reference_lab"]))
    dev_tile = dither.tile_for_lab(json.loads(trial["deviant_target_lab"]))
    if dither.patch_sha256(dither.render_patch(dev_tile)) != trial["deviant_patch_sha256"]:
        raise EngineError("regenerated stimulus does not match the stored hash")
    intervals = (dev_tile, ref_tile) if trial["deviant_interval"] == 1 else (ref_tile, dev_tile)
    d = protocol.raw["display"]
    return {
        "type": "trial",
        "trial_id": trial["id"],
        "timing_ms": protocol.timing,
        "timing_tolerance_ms": protocol.raw["timing_tolerance_ms"],
        "patch_px": d["patch_px"],
        "frame_px": d.get("frame_px", 0),
        "frame_rgb": d.get("frame_rgb", [0, 0, 0]),
        "background_rgb": background_rgb(protocol),
        "reference_tile_b64": _b64(ref_tile),
        "interval_1_tile_b64": _b64(intervals[0]),
        "interval_2_tile_b64": _b64(intervals[1]),
    }


def next_trial(conn, protocol: Protocol, session_id: str) -> dict:
    """Return the pending trial, a new trial, a pause, or 'done'."""
    with _tx(conn):
        _close_stale(conn, _today())
        return _next_trial_locked(conn, protocol, session_id)


def _part_elapsed(conn, sid) -> float:
    part = _last_part(conn, sid)
    return (_clock() - _parse(part["started_at"])).total_seconds()


def _progress(conn, sid, protocol: Protocol | None = None) -> dict:
    n = sum(conn.execute(f"SELECT COUNT(*) FROM {t} WHERE session_id = ? AND status != 'pending'", (sid,)).fetchone()[0]
            for t in ("trials", "task_trials"))
    return {"trials_done": n, "progress": round(_fraction_done(conn, sid, protocol or Protocol.load()), 4),
            **_remaining(conn, sid)}


_COUNTED = "status != 'pending' AND COALESCE(invalid_reason, '') NOT LIKE 'interrupted%'"


def _fraction_done(conn, sid, protocol) -> float:
    """Share of today's planned work that is done. Contains no region or role."""
    done = target = 0.0
    psi_n = int(protocol.raw["measurement"]["trials"])
    training = False
    for b in conn.execute("SELECT * FROM blocks WHERE session_id = ? AND status IN ('active', 'finished')", (sid,)):
        if b["role"] == "training":
            training = True
            continue
        target += psi_n
        if b["status"] == "finished":
            done += psi_n
        else:
            done += min(psi_n, conn.execute(
                "SELECT COUNT(*) FROM trials WHERE block_id = ? AND status = 'valid' AND is_anchor = 0",
                (b["id"],)).fetchone()[0])
    if training:
        per = int(protocol.raw["schedule"]["training"]["trials_per_session"])
        target += per
        done += min(per, conn.execute(f"SELECT COUNT(*) FROM trials WHERE session_id = ? AND {_COUNTED}",
                                      (sid,)).fetchone()[0])
    for b in conn.execute("SELECT * FROM task_blocks WHERE session_id = ? AND status IN ('active', 'finished')", (sid,)):
        target += b["n_trials"]
        done += b["n_trials"] if b["status"] == "finished" else min(b["n_trials"], _counted(conn, b["id"]))
    return done / target if target else 0.0


def _active_seconds(conn, sid) -> float:
    total = 0.0
    for p in conn.execute("SELECT * FROM session_parts WHERE session_id = ?", (sid,)):
        end = _parse(p["ended_at"]) if p["ended_at"] else _clock()
        total += max(0.0, (end - _parse(p["started_at"])).total_seconds())
    return total


def session_summary(conn, protocol: Protocol, session_id: str) -> dict:
    """Shown at breaks, between tasks and at the end. Time and progress always;
    performance only for training sessions (which already give feedback), and
    never per region or compared with earlier days."""
    s = _session(conn, session_id)
    frac = _fraction_done(conn, session_id, protocol)
    active = _active_seconds(conn, session_id)
    left = active * (1 - frac) / frac if frac >= 0.05 else None
    out = {"mode": s["mode"], "progress": round(frac, 4), "active_s": round(active),
           "estimated_left_s": None if left is None else round(left),
           "parts": conn.execute("SELECT COUNT(*) FROM session_parts WHERE session_id = ?", (session_id,)).fetchone()[0]}
    if s["mode"] == "training":
        perf = {}
        row = conn.execute(
            "SELECT COUNT(*) n, SUM(correct) c FROM trials WHERE session_id = ? AND status = 'valid' AND is_anchor = 0",
            (session_id,)).fetchone()
        if row["n"]:
            perf["discrimination"] = {"trials": row["n"], "accuracy": round(row["c"] / row["n"], 3)}
        for b in conn.execute("SELECT * FROM task_blocks WHERE session_id = ? AND status = 'finished'", (session_id,)):
            perf[b["task"]] = json.loads(b["result"])
        out["performance"] = perf
    return out


def _active_blocks(conn, protocol, sid) -> list[sqlite3.Row]:
    rows = conn.execute(
        "SELECT * FROM blocks WHERE session_id = ? AND status = 'active' ORDER BY seq", (sid,)
    ).fetchall()
    if rows and rows[0]["role"] == "measure":
        rows = rows[: int(protocol.raw["schedule"]["measure_concurrent_staircases"])]
    return rows


def _next_trial_locked(conn, protocol, sid) -> dict:
    session = _session(conn, sid)
    if session["status"] != "active":
        return {"type": "done", "reason": session["status"], **_progress(conn, sid, protocol)}
    part = _last_part(conn, sid)
    if part["ended_at"] is not None:
        return {"type": "pause", "reason": part["end_reason"], "part": part["part"], **_progress(conn, sid, protocol)}

    # Interruption: the page went away (crash, closed tab, sleep) while a part was running.
    last = _last_activity(conn, sid)
    idle = (_clock() - last).total_seconds()
    if idle > protocol.raw["session"]["inactivity_seconds"]:
        _void_pending(conn, sid, "interrupted:inactive")
        _end_part(conn, sid, "interrupted", at=_iso(last))
        log_event(conn, "interruption_detected", sid, idle_s=round(idle))
        return {"type": "pause", "reason": "interrupted", "part": part["part"], **_progress(conn, sid, protocol)}
    # A trial handed out but not answered (page reloaded mid-trial) is voided, never re-shown.
    _void_pending(conn, sid, "interrupted:reloaded")

    blocks = _active_blocks(conn, protocol, sid)
    task_block = None if blocks else conn.execute(
        "SELECT * FROM task_blocks WHERE session_id = ? AND status = 'active' ORDER BY seq LIMIT 1", (sid,)
    ).fetchone()
    if not blocks and task_block is None:
        _complete_session(conn, sid)
        return {"type": "done", "reason": "completed", **_progress(conn, sid, protocol)}

    if _part_elapsed(conn, sid) > protocol.raw["session"]["max_active_seconds_per_part"]:
        _end_part(conn, sid, "time")
        return {"type": "pause", "reason": "time", "part": part["part"], **_progress(conn, sid, protocol)}

    if task_block is not None:
        return {**_next_task_trial(conn, protocol, session, task_block), **_progress(conn, sid, protocol)}

    n_session = conn.execute("SELECT COUNT(*) FROM trials WHERE session_id = ?", (sid,)).fetchone()[0] + 1
    rng = random.Random(f"{session['rng_seed']}:{n_session}")
    last = conn.execute(
        "SELECT block_id FROM trials WHERE session_id = ? ORDER BY created_at DESC LIMIT 1", (sid,)
    ).fetchone()
    choices = [b for b in blocks if last is None or b["id"] != last["block_id"]] or blocks
    block = rng.choice(choices)

    anchors = protocol.raw["anchors"]
    every = int(anchors["every_n_trials"])
    is_anchor = every > 0 and (n_session - 1) % every == random.Random(
        f"{session['rng_seed']}:anchor:{(n_session - 1) // every}").randrange(every)
    sc = block_staircase(conn, protocol, block["id"])
    level = float(anchors["level_de00"]) if is_anchor else sc.level
    region = protocol.region(block["region_id"])
    try:
        stim = _stimulus(protocol, region, level)
    except OutOfGamutError as exc:
        log_event(conn, "stimulus_out_of_gamut", sid, block_id=block["id"], level=level, error=str(exc))
        raise EngineError(f"stimulus out of gamut: {exc}") from exc
    if stim["gap"] > protocol.raw["quantization_gap_max_de00"]:
        log_event(conn, "quantization_gap_exceeded", sid, block_id=block["id"], level=level, gap=stim["gap"])
        raise EngineError(f"quantization gap {stim['gap']:.4f} exceeds the registered maximum")

    seq = conn.execute("SELECT COALESCE(MAX(seq), 0) + 1 FROM trials WHERE block_id = ?", (block["id"],)).fetchone()[0]
    deviant_interval = rng.choice((1, 2))
    trial_id = str(uuid.uuid4())
    conn.execute(
        "INSERT INTO trials(id, session_id, block_id, seq, created_at, is_anchor, region_id, axis, direction,"
        " requested_de00, reference_lab, deviant_target_lab, reference_achieved_lab, deviant_achieved_lab,"
        " achieved_de00, quantization_gap, reference_patch_sha256, deviant_patch_sha256, deviant_interval,"
        " controller_before, status, bg_min_de00) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (trial_id, sid, block["id"], seq, utc_now(), int(is_anchor), region.region_id, region.axis,
         region.direction, level, dumps(list(region.lab)), dumps(list(stim["deviant_lab"])),
         dumps(list(stim["ref_ach"])), dumps(list(stim["dev_ach"])), stim["achieved"], stim["gap"],
         stim["ref_sha"], stim["dev_sha"], deviant_interval, dumps(sc.snapshot()), "pending", stim["bg_min"]),
    )
    trial = conn.execute("SELECT * FROM trials WHERE id = ?", (trial_id,)).fetchone()
    return {**_client_spec(protocol, trial), **_progress(conn, sid, protocol)}


def _complete_session(conn, sid) -> None:
    _end_part(conn, sid, "completed")
    conn.execute(
        "UPDATE sessions SET status = 'completed', ended_at = ? WHERE id = ? AND status = 'active'", (utc_now(), sid)
    )
    log_event(conn, "session_completed", sid)


# ---------------------------------------------------------------- responses
def _validate(protocol: Protocol, trial, report: dict) -> list[str]:
    reasons = []
    t = protocol.timing
    tol = protocol.raw["timing_tolerance_ms"]
    response = report.get("response")
    rt = report.get("rt_ms")
    if response is None or rt is None or not (0 <= float(rt) <= t["response_window"]):
        reasons.append("timeout")
    if report.get("focus_lost"):
        reasons.append("focus_lost")
    durations = report.get("durations_ms") or {}
    for phase in ("reference", "blank_after_reference", "interval_1", "isi", "interval_2"):
        d = durations.get(phase)
        if d is None or abs(float(d) - t[phase]) > tol:
            reasons.append("timing")
            break
    capture = report.get("capture") or {}
    ref, dev = trial["reference_patch_sha256"], trial["deviant_patch_sha256"]
    expected = {
        "reference": ref,
        "interval_1": dev if trial["deviant_interval"] == 1 else ref,
        "interval_2": dev if trial["deviant_interval"] == 2 else ref,
    }
    if not capture.get("alpha_ok") or any(capture.get(k) != v for k, v in expected.items()):
        reasons.append("capture_mismatch")
    return reasons


def submit_response(conn, protocol: Protocol, trial_id: str, report: dict) -> dict:
    """Commit one response atomically. Re-sending returns the stored outcome."""
    with _tx(conn):
        return _submit_locked(conn, protocol, trial_id, report)


def _outcome(trial, feedback: bool, block_done: bool, duplicate: bool) -> dict:
    show = feedback and trial["status"] == "valid"
    return {"status": trial["status"], "feedback": (bool(trial["correct"]) if show else None),
            "block_done": block_done, "duplicate": duplicate}


def _submit_locked(conn, protocol, trial_id, report) -> dict:
    trial = conn.execute("SELECT * FROM trials WHERE id = ?", (trial_id,)).fetchone()
    if trial is None:
        if conn.execute("SELECT 1 FROM task_trials WHERE id = ?", (trial_id,)).fetchone():
            return _submit_task(conn, protocol, trial_id, report)
        raise EngineError(f"unknown trial: {trial_id}")
    block = conn.execute("SELECT * FROM blocks WHERE id = ?", (trial["block_id"],)).fetchone()
    if trial["status"] != "pending":
        log_event(conn, "duplicate_response", trial["session_id"], trial_id=trial_id)
        return _outcome(trial, bool(block["feedback"]), block["status"] != "active", True)

    session = _session(conn, trial["session_id"])
    response = report.get("response")
    if response not in (1, 2, None):
        raise EngineError("response must be 1, 2 or null")
    reasons = _validate(protocol, trial, report)
    if session["status"] != "active":
        reasons.append(f"session_{session['status']}")
    if block["status"] != "active":
        reasons.append("block_closed")
    correct = None if response is None else int(response == trial["deviant_interval"])
    status = "invalid" if reasons else "valid"

    controller_after = None
    block_done = False
    if status == "valid" and not trial["is_anchor"]:
        sc = block_staircase(conn, protocol, block["id"])
        sc.update(bool(correct))
        controller_after = sc.snapshot()
        block_done = block["role"] == "measure" and sc.finished

    client_report = {k: report.get(k) for k in ("durations_ms", "capture", "focus_lost", "frame_ms", "user_agent", "dpr")}
    conn.execute(
        "UPDATE trials SET status = ?, invalid_reason = ?, response = ?, correct = ?, rt_ms = ?,"
        " client_report = ?, controller_after = ?, committed_at = ? WHERE id = ? AND status = 'pending'",
        (status, ",".join(reasons) or None, response, correct, report.get("rt_ms"), dumps(client_report),
         dumps(controller_after) if controller_after else None, utc_now(), trial_id),
    )
    sid = trial["session_id"]
    if block_done:
        _finish_block(conn, protocol, block)
    if block["role"] == "training":
        n = conn.execute(
            "SELECT COUNT(*) FROM trials WHERE session_id = ? AND status != 'pending'"
            " AND COALESCE(invalid_reason, '') NOT LIKE 'interrupted%'", (sid,)).fetchone()[0]
        if n >= int(protocol.raw["schedule"]["training"]["trials_per_session"]):
            for b in conn.execute("SELECT * FROM blocks WHERE session_id = ? AND status = 'active'", (sid,)).fetchall():
                _finish_block(conn, protocol, b)
            block_done = True
    if block_done and not _any_active(conn, sid):
        _complete_session(conn, sid)
    trial = conn.execute("SELECT * FROM trials WHERE id = ?", (trial_id,)).fetchone()
    return _outcome(trial, bool(block["feedback"]), block_done, False)


def _finish_block(conn, protocol, block) -> None:
    sc = block_staircase(conn, protocol, block["id"])
    result = sc.snapshot() if block["role"] == "training" else {**sc.estimate(), "reversals": getattr(sc, "reversal_levels", [])}
    conn.execute("UPDATE blocks SET status = 'finished', result = ? WHERE id = ?", (dumps(result), block["id"]))
    if block["plan_item_id"]:
        conn.execute("UPDATE plan_items SET status = 'done' WHERE id = ?", (block["plan_item_id"],))
    log_event(conn, "block_finished", block["session_id"], block_id=block["id"])


def _any_active(conn, sid) -> bool:
    return any(conn.execute(f"SELECT 1 FROM {t} WHERE session_id = ? AND status = 'active' LIMIT 1", (sid,)).fetchone()
               for t in ("blocks", "task_blocks"))


# ------------------------------------------------------------ secondary tasks
def _holdout_labs(conn, protocol) -> list:
    return [protocol.region(r).lab for r, role in roles(conn).items() if role == "holdout"]


def _task_history(conn, block) -> list[tuple[dict, dict]]:
    if block["phase"] == "practice":
        rows = conn.execute(
            "SELECT stimulus, score FROM task_trials WHERE block_id = ? AND status = 'valid' ORDER BY seq",
            (block["id"],)).fetchall()
    elif block["role"] == "measure":
        # This block plus the finished measurement blocks it continues (A8); stopped blocks restart.
        rows = conn.execute(
            "SELECT t.stimulus, t.score FROM task_trials t JOIN task_blocks b ON b.id = t.block_id"
            " WHERE b.task = ? AND b.phase = ? AND b.role = 'measure' AND t.status = 'valid'"
            " AND (b.id = ? OR b.status = 'finished') ORDER BY t.committed_at, t.rowid",
            (block["task"], block["phase"], block["id"])).fetchall()
    else:
        rows = conn.execute(
            "SELECT t.stimulus, t.score FROM task_trials t JOIN task_blocks b ON b.id = t.block_id"
            " WHERE b.task = ? AND b.role = 'training' AND b.phase = 'training' AND t.status = 'valid'"
            " ORDER BY t.committed_at, t.rowid", (block["task"],)).fetchall()
    return [(json.loads(r["stimulus"]), json.loads(r["score"])) for r in rows]


def _task_ctx(conn, protocol, session, block, seq) -> "tasks_mod.TaskContext":
    return tasks_mod.TaskContext(
        protocol=protocol, role=block["role"],
        rng=random.Random(f"{session['rng_seed']}:{block['id']}:{seq}"),
        holdout_labs=_holdout_labs(conn, protocol), history=_task_history(conn, block),
        index=seq - 1, block_seed=f"{session['rng_seed']}:{block['id']}", n_trials=block["n_trials"],
    )


def _counted(conn, block_id) -> int:
    return conn.execute(
        "SELECT COUNT(*) FROM task_trials WHERE block_id = ? AND status != 'pending'"
        " AND COALESCE(invalid_reason, '') NOT LIKE 'interrupted%'", (block_id,)).fetchone()[0]


def _next_task_trial(conn, protocol, session, block) -> dict:
    mod = tasks_mod.registry()[block["task"]]
    seq = conn.execute("SELECT COALESCE(MAX(seq), 0) + 1 FROM task_trials WHERE block_id = ?", (block["id"],)).fetchone()[0]
    ctx = _task_ctx(conn, protocol, session, block, _counted(conn, block["id"]) + 1)
    stimulus, client = mod.make_trial(ctx)
    controller = {"history_n": len(ctx.history)}
    if block["task"] == "delayed" and block["role"] == "training":
        controller.update(mod.training_level(protocol, ctx.history))
    if block["task"] == "speeded":
        controller["duration_ms"] = stimulus["duration_ms"]
    tid = str(uuid.uuid4())
    conn.execute(
        "INSERT INTO task_trials(id, session_id, block_id, task, seq, created_at, stimulus, controller_before, status)"
        " VALUES (?,?,?,?,?,?,?,?, 'pending')",
        (tid, session["id"], block["id"], block["task"], seq, utc_now(), dumps(stimulus), dumps(controller)),
    )
    return {"type": "task_trial", "task": block["task"], "trial_id": tid,
            "background_rgb": background_rgb(protocol), **client}


def _submit_task(conn, protocol, trial_id, report) -> dict:
    trial = conn.execute("SELECT * FROM task_trials WHERE id = ?", (trial_id,)).fetchone()
    block = conn.execute("SELECT * FROM task_blocks WHERE id = ?", (trial["block_id"],)).fetchone()
    if trial["status"] != "pending":
        log_event(conn, "duplicate_response", trial["session_id"], trial_id=trial_id)
        fb = json.loads(trial["score"] or "{}").get("_feedback") if block["feedback"] else None
        return {"status": trial["status"], "feedback": fb, "block_done": block["status"] != "active", "duplicate": True}
    session = _session(conn, trial["session_id"])
    mod = tasks_mod.registry()[block["task"]]
    ctx = _task_ctx(conn, protocol, session, block, trial["seq"])
    reasons, score, feedback = mod.score(ctx, json.loads(trial["stimulus"]), report)
    if session["status"] != "active":
        reasons.append(f"session_{session['status']}")
    if block["status"] != "active":
        reasons.append("block_closed")
    status = "invalid" if reasons else "valid"
    stored = {**score, "_feedback": feedback} if status == "valid" else {}
    client_report = {k: report.get(k) for k in ("durations_ms", "capture", "focus_lost", "frame_ms", "user_agent", "dpr")}
    conn.execute(
        "UPDATE task_trials SET status = ?, invalid_reason = ?, response = ?, score = ?, rt_ms = ?, client_report = ?,"
        " committed_at = ? WHERE id = ? AND status = 'pending'",
        (status, ",".join(reasons) or None, dumps(report.get("response")), dumps(stored), report.get("rt_ms"),
         dumps(client_report), utc_now(), trial_id),
    )
    done = False
    early = getattr(mod, "block_done", None)
    history = _task_history(conn, block) if block["role"] == "measure" else None
    if _counted(conn, block["id"]) >= block["n_trials"] or (
            early is not None and status == "valid" and early(protocol, block["role"], history)):
        if history is None:
            rows = conn.execute("SELECT stimulus, score FROM task_trials WHERE block_id = ? AND status = 'valid'"
                                " ORDER BY seq", (block["id"],)).fetchall()
            history = [(json.loads(r["stimulus"]), json.loads(r["score"])) for r in rows]
        result = mod.summarize(protocol, block["role"], history)
        conn.execute("UPDATE task_blocks SET status = 'finished', result = ? WHERE id = ?", (dumps(result), block["id"]))
        log_event(conn, "task_block_finished", session["id"], task=block["task"], block_id=block["id"])
        done = True
        if not _any_active(conn, session["id"]):
            _complete_session(conn, session["id"])
    show = bool(block["feedback"]) and status == "valid"
    return {"status": status, "feedback": feedback if show else None, "block_done": done, "duplicate": False}
