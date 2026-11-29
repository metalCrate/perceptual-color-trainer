"""Session and trial engine for sequential-reference 2IFC staircases.

All state lives in SQLite; this module holds no session state in memory, so a
server restart loses nothing and a re-sent response is answered from the
stored trial instead of being scored twice.
"""

from __future__ import annotations

import base64
import json
import random
import secrets
import sqlite3
import uuid
from datetime import datetime, timezone

from ctrainer import dither
from ctrainer.color import delta_e00, lab_to_srgb8
from ctrainer.deviant import OutOfGamutError, solve_foil
from ctrainer.protocol import Protocol
from ctrainer.staircase import Staircase
from ctrainer.store import dumps, log_event, utc_now


class EngineError(Exception):
    """A request the engine refuses (bad state or bad input)."""


def _clock() -> datetime:
    return datetime.now(timezone.utc)


def _parse(ts: str) -> datetime:
    return datetime.fromisoformat(ts.replace("Z", "+00:00"))


# ------------------------------------------------------------------ sessions
def start_session(
    conn: sqlite3.Connection,
    protocol: Protocol,
    *,
    mode: str,
    region_ids: list[str],
    client_info: dict | None = None,
) -> str:
    """Create a session with one staircase block per region, in order.

    M1 allows only ``practice`` sessions. Registered modes arrive with the
    M2 schedule, assignment import and day rules.
    """
    if mode != "practice":
        raise EngineError("only practice sessions are available until the registered schedule exists")
    if not region_ids:
        raise EngineError("at least one region is required")
    regions = [protocol.region(r) for r in region_ids]

    conn.execute("BEGIN IMMEDIATE")
    try:
        _expire_stale(conn, protocol)
        active = conn.execute("SELECT id FROM sessions WHERE status = 'active'").fetchone()
        if active:
            raise EngineError(f"another session is active: {active['id']}")
        sid = str(uuid.uuid4())
        now = _clock()
        conn.execute(
            "INSERT INTO sessions(id, mode, protocol_version, protocol_sha256, rng_seed, local_date,"
            " started_at, status, client_info) VALUES (?,?,?,?,?,?,?,?,?)",
            (
                sid, mode, protocol.raw["version"], protocol.sha256, secrets.token_hex(16),
                now.astimezone().date().isoformat(), now.isoformat().replace("+00:00", "Z"),
                "active", dumps(client_info or {}),
            ),
        )
        feedback = 1 if protocol.raw["feedback"][mode] else 0
        for seq, region in enumerate(regions, 1):
            conn.execute(
                "INSERT INTO blocks(id, session_id, seq, kind, region_id, axis, direction, feedback, status)"
                " VALUES (?,?,?,?,?,?,?,?,?)",
                (str(uuid.uuid4()), sid, seq, "staircase", region.region_id, region.axis,
                 region.direction, feedback, "active"),
            )
        log_event(conn, "session_started", sid, mode=mode, regions=region_ids,
                  protocol_sha256=protocol.sha256)
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    return sid


def _expire_stale(conn: sqlite3.Connection, protocol: Protocol) -> None:
    limit = protocol.raw["session"]["max_active_seconds"]
    for row in conn.execute("SELECT id, started_at FROM sessions WHERE status = 'active'").fetchall():
        if (_clock() - _parse(row["started_at"])).total_seconds() > limit + protocol.timing["response_window"] / 1000 + 60:
            conn.execute("UPDATE sessions SET status = 'abandoned', ended_at = ? WHERE id = ?", (utc_now(), row["id"]))
            log_event(conn, "session_abandoned", row["id"])


def end_session(conn: sqlite3.Connection, session_id: str, reason: str = "participant") -> dict:
    conn.execute("BEGIN IMMEDIATE")
    try:
        s = _session(conn, session_id)
        if s["status"] == "active":
            conn.execute(
                "UPDATE sessions SET status = 'ended_early', ended_at = ? WHERE id = ?",
                (utc_now(), session_id),
            )
            conn.execute("UPDATE blocks SET status = 'stopped' WHERE session_id = ? AND status = 'active'", (session_id,))
            log_event(conn, "session_ended_early", session_id, reason=reason)
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    return {"status": _session(conn, session_id)["status"]}


def _session(conn, session_id) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM sessions WHERE id = ?", (session_id,)).fetchone()
    if row is None:
        raise EngineError(f"unknown session: {session_id}")
    return row


def _current_block(conn, session_id) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM blocks WHERE session_id = ? AND status = 'active' ORDER BY seq LIMIT 1",
        (session_id,),
    ).fetchone()


def block_staircase(conn, protocol: Protocol, block_id: str) -> Staircase:
    rows = conn.execute(
        "SELECT correct FROM trials WHERE block_id = ? AND status = 'valid' AND is_anchor = 0 ORDER BY seq",
        (block_id,),
    ).fetchall()
    return Staircase.replay(protocol.staircase, [r["correct"] for r in rows])


# -------------------------------------------------------------------- trials
def _is_anchor(seed: str, block_id: str, seq: int, every: int) -> bool:
    if every <= 0:
        return False
    group = (seq - 1) // every
    pos = random.Random(f"{seed}:{block_id}:anchor:{group}").randrange(every)
    return (seq - 1) % every == pos


def _stimulus(protocol: Protocol, region, level: float):
    deviant_lab = solve_foil(region.lab, region.axis, region.direction, level, tolerance=0.002, max_iterations=48)
    ref_patch = dither.render_patch(dither.tile_for_lab(region.lab))
    dev_patch = dither.render_patch(dither.tile_for_lab(deviant_lab))
    ref_ach = dither.achieved_lab(ref_patch)
    dev_ach = dither.achieved_lab(dev_patch)
    achieved = delta_e00(ref_ach, dev_ach)
    return {
        "deviant_lab": deviant_lab,
        "ref_tile": ref_patch[:16, :16],
        "dev_tile": dev_patch[:16, :16],
        "ref_sha": dither.patch_sha256(ref_patch),
        "dev_sha": dither.patch_sha256(dev_patch),
        "ref_ach": ref_ach,
        "dev_ach": dev_ach,
        "achieved": achieved,
        "gap": abs(achieved - level),
    }


def _b64(tile) -> str:
    return base64.b64encode(tile.tobytes()).decode("ascii")


def _client_spec(protocol: Protocol, session: sqlite3.Row, trial: sqlite3.Row) -> dict:
    """What the browser receives. No region, axis, level, role or answer."""
    ref_tile = dither.tile_for_lab(json.loads(trial["reference_lab"]))
    dev_tile = dither.tile_for_lab(json.loads(trial["deviant_target_lab"]))
    if dither.patch_sha256(dither.render_patch(dev_tile)) != trial["deviant_patch_sha256"]:
        raise EngineError("regenerated stimulus does not match the stored hash")
    intervals = (dev_tile, ref_tile) if trial["deviant_interval"] == 1 else (ref_tile, dev_tile)
    return {
        "type": "trial",
        "trial_id": trial["id"],
        "timing_ms": protocol.timing,
        "timing_tolerance_ms": protocol.raw["timing_tolerance_ms"],
        "patch_px": protocol.raw["display"]["patch_px"],
        "reference_tile_b64": _b64(ref_tile),
        "interval_1_tile_b64": _b64(intervals[0]),
        "interval_2_tile_b64": _b64(intervals[1]),
        "background_rgb": background_rgb(protocol),
    }


def background_rgb(protocol: Protocol) -> list[int]:
    lstar = protocol.raw["display"]["background_lstar"]
    return list(lab_to_srgb8((lstar, 0.0, 0.0)))


def next_trial(conn: sqlite3.Connection, protocol: Protocol, session_id: str) -> dict:
    """Return the pending trial, a new trial, or a 'done' message."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        result = _next_trial_locked(conn, protocol, session_id)
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    return result


def _elapsed(session) -> float:
    return (_clock() - _parse(session["started_at"])).total_seconds()


def _progress(conn, session) -> dict:
    n = conn.execute(
        "SELECT COUNT(*) FROM trials WHERE session_id = ? AND status != 'pending'", (session["id"],)
    ).fetchone()[0]
    return {"trials_done": n, "elapsed_s": round(_elapsed(session), 1)}


def _next_trial_locked(conn, protocol, session_id) -> dict:
    session = _session(conn, session_id)
    if session["status"] != "active":
        return {"type": "done", "reason": session["status"], **_progress(conn, session)}

    block = _current_block(conn, session_id)
    if block is None:
        _complete_session(conn, session_id)
        return {"type": "done", "reason": "completed", **_progress(conn, session)}

    pending = conn.execute(
        "SELECT * FROM trials WHERE block_id = ? AND status = 'pending' ORDER BY seq DESC LIMIT 1",
        (block["id"],),
    ).fetchone()
    if pending is not None:
        log_event(conn, "trial_reissued", session_id, trial_id=pending["id"])
        return {**_client_spec(protocol, session, pending), **_progress(conn, session)}

    if _elapsed(session) > protocol.raw["session"]["max_active_seconds"]:
        conn.execute("UPDATE sessions SET status = 'expired', ended_at = ? WHERE id = ?", (utc_now(), session_id))
        conn.execute("UPDATE blocks SET status = 'stopped' WHERE session_id = ? AND status = 'active'", (session_id,))
        log_event(conn, "session_expired", session_id)
        return {"type": "done", "reason": "time_limit", **_progress(conn, session)}

    sc = block_staircase(conn, protocol, block["id"])
    seq = conn.execute("SELECT COALESCE(MAX(seq), 0) + 1 FROM trials WHERE block_id = ?", (block["id"],)).fetchone()[0]
    anchors = protocol.raw["anchors"]
    is_anchor = _is_anchor(session["rng_seed"], block["id"], seq, int(anchors["every_n_trials"]))
    level = float(anchors["level_de00"]) if is_anchor else sc.level
    region = protocol.region(block["region_id"])
    try:
        stim = _stimulus(protocol, region, level)
    except OutOfGamutError as exc:
        log_event(conn, "stimulus_out_of_gamut", session_id, region=region.region_id, level=level, error=str(exc))
        raise EngineError(f"stimulus out of gamut: {exc}") from exc
    if stim["gap"] > protocol.raw["quantization_gap_max_de00"]:
        log_event(conn, "quantization_gap_exceeded", session_id, region=region.region_id, level=level, gap=stim["gap"])
        raise EngineError(f"quantization gap {stim['gap']:.4f} exceeds the registered maximum")

    rng = random.Random(f"{session['rng_seed']}:{block['id']}:{seq}")
    deviant_interval = rng.choice((1, 2))
    trial_id = str(uuid.uuid4())
    conn.execute(
        "INSERT INTO trials(id, session_id, block_id, seq, created_at, is_anchor, region_id, axis, direction,"
        " requested_de00, reference_lab, deviant_target_lab, reference_achieved_lab, deviant_achieved_lab,"
        " achieved_de00, quantization_gap, reference_patch_sha256, deviant_patch_sha256, deviant_interval,"
        " controller_before, status) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            trial_id, session_id, block["id"], seq, utc_now(), int(is_anchor), region.region_id, region.axis,
            region.direction, level, dumps(list(region.lab)), dumps(list(stim["deviant_lab"])),
            dumps(list(stim["ref_ach"])), dumps(list(stim["dev_ach"])), stim["achieved"], stim["gap"],
            stim["ref_sha"], stim["dev_sha"], deviant_interval, dumps(sc.snapshot()), "pending",
        ),
    )
    trial = conn.execute("SELECT * FROM trials WHERE id = ?", (trial_id,)).fetchone()
    return {**_client_spec(protocol, session, trial), **_progress(conn, session)}


def _complete_session(conn, session_id) -> None:
    conn.execute(
        "UPDATE sessions SET status = 'completed', ended_at = ? WHERE id = ? AND status = 'active'",
        (utc_now(), session_id),
    )
    log_event(conn, "session_completed", session_id)


# ---------------------------------------------------------------- responses
def _validate(protocol: Protocol, trial, report: dict) -> list[str]:
    reasons = []
    t = protocol.timing
    tol = protocol.raw["timing_tolerance_ms"]
    response = report.get("response")
    rt = report.get("rt_ms")
    if response is None:
        reasons.append("timeout")
    elif rt is None or not (0 <= float(rt) <= t["response_window"]):
        reasons.append("timeout")
    if report.get("focus_lost"):
        reasons.append("focus_lost")
    durations = report.get("durations_ms") or {}
    for phase, key in (("reference", "reference"), ("blank_after_reference", "blank_after_reference"),
                       ("interval_1", "interval_1"), ("isi", "isi"), ("interval_2", "interval_2")):
        d = durations.get(phase)
        if d is None or abs(float(d) - t[key]) > tol:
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


def submit_response(conn: sqlite3.Connection, protocol: Protocol, trial_id: str, report: dict) -> dict:
    """Commit one response atomically. Re-sending returns the stored outcome."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        out = _submit_locked(conn, protocol, trial_id, report)
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    return out


def _outcome(trial, feedback: bool, block_done: bool, duplicate: bool) -> dict:
    show = feedback and trial["status"] == "valid"
    return {
        "status": trial["status"],
        "feedback": (bool(trial["correct"]) if show else None),
        "block_done": block_done,
        "duplicate": duplicate,
    }


def _submit_locked(conn, protocol, trial_id, report) -> dict:
    trial = conn.execute("SELECT * FROM trials WHERE id = ?", (trial_id,)).fetchone()
    if trial is None:
        raise EngineError(f"unknown trial: {trial_id}")
    block = conn.execute("SELECT * FROM blocks WHERE id = ?", (trial["block_id"],)).fetchone()
    if trial["status"] != "pending":
        log_event(conn, "duplicate_response", trial["session_id"], trial_id=trial_id)
        return _outcome(trial, bool(block["feedback"]), block["status"] != "active", True)

    session = _session(conn, trial["session_id"])
    reasons = _validate(protocol, trial, report)
    if session["status"] != "active":
        reasons.append(f"session_{session['status']}")
    response = report.get("response")
    if response not in (1, 2, None):
        raise EngineError("response must be 1, 2 or null")
    correct = None if response is None else int(response == trial["deviant_interval"])
    status = "invalid" if reasons else "valid"

    controller_after = None
    block_done = False
    if status == "valid" and not trial["is_anchor"] and block["status"] == "active":
        sc = block_staircase(conn, protocol, block["id"])
        sc.update(bool(correct))
        controller_after = sc.snapshot()
        if sc.finished:
            block_done = True

    client_report = {k: report.get(k) for k in ("durations_ms", "capture", "focus_lost", "frame_ms", "user_agent", "dpr")}
    conn.execute(
        "UPDATE trials SET status = ?, invalid_reason = ?, response = ?, correct = ?, rt_ms = ?,"
        " client_report = ?, controller_after = ?, committed_at = ? WHERE id = ? AND status = 'pending'",
        (status, ",".join(reasons) or None, response, correct, report.get("rt_ms"), dumps(client_report),
         dumps(controller_after) if controller_after else None, utc_now(), trial_id),
    )
    if block_done:
        sc_final = block_staircase(conn, protocol, block["id"])
        conn.execute(
            "UPDATE blocks SET status = 'finished', result = ? WHERE id = ?",
            (dumps({**sc_final.estimate(), "reversals": sc_final.reversal_levels}), block["id"]),
        )
        log_event(conn, "block_finished", trial["session_id"], block_id=block["id"], region=block["region_id"],
                  result=sc_final.estimate())
        if _current_block(conn, trial["session_id"]) is None:
            _complete_session(conn, trial["session_id"])
    trial = conn.execute("SELECT * FROM trials WHERE id = ?", (trial_id,)).fetchone()
    return _outcome(trial, bool(block["feedback"]), block_done, False)
