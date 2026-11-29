import json
import random
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

from ctrainer import assignment, engine, store
from ctrainer.protocol import Protocol
from tests.test_engine_api import FORBIDDEN, browser_report
from tests.sim_tasks import SECONDS, task_report

P = Protocol.load()


class Clock:
    def __init__(self):
        self.t = datetime(2026, 12, 1, 9, 0, tzinfo=timezone.utc)

    def __call__(self):
        return self.t

    def advance(self, **kw):
        self.t += timedelta(**kw)


@pytest.fixture
def env(tmp_path, monkeypatch):
    clock = Clock()
    monkeypatch.setattr(engine, "_clock", clock)
    conn = store.connect(tmp_path / "e.db", create=True)
    return conn, clock


def answer(conn, spec, rng, alpha=1.5):
    t = conn.execute("SELECT * FROM trials WHERE id = ?", (spec["trial_id"],)).fetchone()
    import math
    p = 0.5 + 0.49 * (1 - math.exp(-((t["requested_de00"] / alpha) ** 2.5)))
    return t["deviant_interval"] if rng.random() < p else 3 - t["deviant_interval"]


def run(conn, clock, sid, rng, limit=5000, resume=True):
    """Drive a session like the browser: 4 s per trial, resume after breaks."""
    for _ in range(limit):
        spec = engine.next_trial(conn, P, sid)
        if spec["type"] == "done":
            return spec
        if spec["type"] == "pause":
            if not resume:
                return spec
            clock.advance(seconds=90)
            engine.resume_session(conn, P, sid)
            continue
        assert not FORBIDDEN & set(spec)
        if spec["type"] == "task_trial":
            clock.advance(seconds=SECONDS[spec["task"]])
            engine.submit_response(conn, P, spec["trial_id"], task_report(conn, spec, rng))
            continue
        clock.advance(seconds=4)
        engine.submit_response(conn, P, spec["trial_id"], browser_report(spec, answer(conn, spec, rng)))
    raise AssertionError("did not finish")


# ------------------------------------------------------------- assignment
def test_assignment_follows_the_rules_for_many_seeds():
    for i in range(200):
        a = assignment.derive(P, f"seed-{i}")
        pairs = a["pairs"]
        assert [p["axis"] for p in pairs].count("hue") == 2
        assert [p["axis"] for p in pairs].count("lightness") == 1
        assert [p["axis"] for p in pairs].count("chroma") == 1
        used = [p["holdout"] for p in pairs] + [p["training"] for p in pairs]
        assert len(set(used)) == 8
        for p in pairs:
            h, t = P.raw["regions"][p["holdout"]], P.raw["regions"][p["training"]]
            assert h["stratum"] == t["stratum"] == "MIDDLE"
            assert h["axis"] == t["axis"] == p["axis"]


def test_assignment_is_deterministic_from_seed():
    assert assignment.derive(P, "abc") == assignment.derive(P, "abc")


def test_assignment_created_once_frozen_and_verifiable(env):
    conn, _ = env
    out = engine.create_assignment(conn, P)
    assert set(out) == {"assignment_sha256", "seed_sha256"}  # nothing that names a role
    assert engine.verify_assignment(conn, P)["ok"]
    with pytest.raises(engine.EngineError):
        engine.create_assignment(conn, P)
    with pytest.raises(sqlite3.DatabaseError):
        conn.execute("UPDATE assignment SET seed = 'x'")
    with pytest.raises(sqlite3.DatabaseError):
        conn.execute("DELETE FROM assignment")


def test_plan_has_24_baseline_staircases_and_8_per_checkpoint(env):
    conn, _ = env
    engine.create_assignment(conn, P)
    count = dict(conn.execute("SELECT phase, COUNT(*) FROM plan_items GROUP BY phase").fetchall())
    assert count == {"baseline": 24, "checkpoint14": 8, "checkpoint28": 8}
    roles = engine.roles(conn)
    reps = conn.execute("SELECT region_id, COUNT(*) c FROM plan_items WHERE phase='baseline' GROUP BY region_id")
    for r in reps:
        assert r["c"] == (2 if r["region_id"] in roles else 1)
    first16 = [r[0] for r in conn.execute("SELECT region_id FROM plan_items WHERE phase='baseline' ORDER BY ord LIMIT 16")]
    assert sorted(first16) == sorted(P.raw["regions"])


# ------------------------------------------------------------------ flow
def test_today_state_never_names_regions_or_roles(env):
    conn, _ = env
    engine.create_assignment(conn, P)
    s = json.dumps(engine.today_state(conn, P))
    for rid in P.raw["regions"]:
        assert rid not in s
    assert "holdout" not in s and "training\"" not in s.replace('"phase": "training"', "")


def test_baseline_in_parts_then_training_then_checkpoints(env):
    conn, clock = env
    rng = random.Random(11)
    engine.create_assignment(conn, P)
    assert engine.today_state(conn, P) == {"state": "ready", "phase": "baseline", "day": 1}

    sid = engine.start_session(conn, P)
    done = run(conn, clock, sid, rng)
    assert done["reason"] == "completed"
    parts = conn.execute("SELECT COUNT(*) FROM session_parts WHERE session_id = ?", (sid,)).fetchone()[0]
    assert parts >= 3  # 24 staircases do not fit in one 15-minute part
    assert engine._phase_done(conn, "baseline")
    # No part exceeded the cap by more than one trial.
    for p in conn.execute("SELECT * FROM session_parts WHERE session_id = ?", (sid,)):
        dur = (engine._parse(p["ended_at"]) - engine._parse(p["started_at"])).total_seconds()
        assert dur <= P.raw["session"]["max_active_seconds_per_part"] + max(SECONDS.values()) + 5  # at most one trial over
    # Interleaving: never the same staircase twice in a row while others are open.
    with pytest.raises(engine.EngineError):
        engine.start_session(conn, P)  # one session per day
    assert engine.today_state(conn, P)["state"] == "done_today"

    clock.advance(days=1)
    st = engine.today_state(conn, P)
    assert st["phase"] == "training"
    sid2 = engine.start_session(conn, P)
    run(conn, clock, sid2, rng)
    n = conn.execute("SELECT COUNT(*) FROM trials WHERE session_id = ?", (sid2,)).fetchone()[0]
    assert n == 150
    trained = {r for r, role in engine.roles(conn).items() if role == "training"}
    used = {r[0] for r in conn.execute("SELECT DISTINCT region_id FROM trials WHERE session_id = ?", (sid2,))}
    assert used == trained

    # Day 3 training continues each region's staircase from where it was.
    clock.advance(days=1)
    sid3 = engine.start_session(conn, P)
    first = engine.next_trial(conn, P, sid3)
    t = conn.execute("SELECT * FROM trials WHERE id = ?", (first["trial_id"],)).fetchone()
    if not t["is_anchor"]:
        before = json.loads(t["controller_before"])
        assert before["n_valid"] > 0
    engine.end_session(conn, sid3)

    # Skip to day 14: checkpoint; days 4-13 are logged as missed.
    clock.advance(days=11)
    assert engine.today_state(conn, P)["phase"] == "checkpoint"
    sid14 = engine.start_session(conn, P)
    run(conn, clock, sid14, rng)
    assert engine._phase_done(conn, "checkpoint14")
    missed = [r[0] for r in conn.execute("SELECT day_index FROM missed_days ORDER BY day_index")]
    assert missed == list(range(4, 14))

    clock.advance(days=14)
    sid28 = engine.start_session(conn, P)
    assert conn.execute("SELECT mode FROM sessions WHERE id = ?", (sid28,)).fetchone()[0] == "checkpoint"
    run(conn, clock, sid28, rng)
    clock.advance(days=1)
    assert engine.today_state(conn, P)["state"] == "complete"


def test_unfinished_baseline_carries_over_and_restarts_open_staircases(env):
    conn, clock = env
    rng = random.Random(2)
    engine.create_assignment(conn, P)
    sid = engine.start_session(conn, P)
    spec = run(conn, clock, sid, rng, resume=False)  # stop at the first break
    assert spec["type"] == "pause"
    done_before = conn.execute("SELECT COUNT(*) FROM plan_items WHERE phase='baseline' AND status='done'").fetchone()[0]
    assert 0 < done_before < 24
    clock.advance(days=1)
    assert engine.today_state(conn, P)["phase"] == "baseline"
    assert conn.execute("SELECT status FROM sessions WHERE id = ?", (sid,)).fetchone()[0] == "ended_early"
    assert conn.execute("SELECT COUNT(*) FROM plan_items WHERE status='running'").fetchone()[0] == 0
    sid2 = engine.start_session(conn, P)
    n_blocks = conn.execute("SELECT COUNT(*) FROM blocks WHERE session_id = ?", (sid2,)).fetchone()[0]
    assert n_blocks == 24 - done_before


def test_resume_needs_a_break(env):
    conn, clock = env
    engine.create_assignment(conn, P)
    sid = engine.start_session(conn, P)
    engine.pause_session(conn, sid)
    with pytest.raises(engine.EngineError):
        engine.resume_session(conn, P, sid)
    clock.advance(seconds=61)
    assert engine.resume_session(conn, P, sid)["part"] == 2


def test_background_closeness_is_recorded(env):
    conn, clock = env
    rng = random.Random(4)
    engine.create_assignment(conn, P)
    sid = engine.start_session(conn, P)
    for _ in range(20):
        spec = engine.next_trial(conn, P, sid)
        clock.advance(seconds=4)
        engine.submit_response(conn, P, spec["trial_id"], browser_report(spec, answer(conn, spec, rng)))
    assert conn.execute("SELECT COUNT(*) FROM trials WHERE bg_min_de00 IS NULL").fetchone()[0] == 0


def test_cli_status_and_export_stay_blind(env, tmp_path, capsys):
    conn, clock = env
    from ctrainer.__main__ import main
    db = conn.execute("PRAGMA database_list").fetchone()[2]
    engine.create_assignment(conn, P)
    sid = engine.start_session(conn, P)
    rng = random.Random(9)
    for _ in range(40):
        spec = engine.next_trial(conn, P, sid)
        clock.advance(seconds=4)
        engine.submit_response(conn, P, spec["trial_id"], browser_report(spec, answer(conn, spec, rng)))
    main(["status", "--db", db])
    main(["export", "--db", db, "--out", str(tmp_path / "x.csv")])
    out = capsys.readouterr().out + (tmp_path / "x.csv").read_text()
    for rid in P.raw["regions"]:
        assert f",{rid}," not in out and f" {rid} " not in out
    main(["verify", "--db", db])
    assert "assignment: OK" in capsys.readouterr().out


def test_closed_tab_is_detected_logged_and_continued(env):
    conn, clock = env
    rng = random.Random(8)
    engine.create_assignment(conn, P)
    sid = engine.start_session(conn, P)
    for _ in range(12):
        spec = engine.next_trial(conn, P, sid)
        clock.advance(seconds=4)
        engine.submit_response(conn, P, spec["trial_id"], browser_report(spec, answer(conn, spec, rng)))
    shown = engine.next_trial(conn, P, sid)          # trial handed out, then the tab dies
    before = {b["id"]: engine.block_staircase(conn, P, b["id"]).n_valid
              for b in conn.execute("SELECT id FROM blocks WHERE session_id = ?", (sid,))}
    clock.advance(minutes=40)                          # participant comes back later the same day
    st = engine.today_state(conn, P)
    assert st["state"] == "running"
    out = engine.next_trial(conn, P, sid)
    assert out["type"] == "pause" and out["reason"] == "interrupted"
    t = conn.execute("SELECT * FROM trials WHERE id = ?", (shown["trial_id"],)).fetchone()
    assert t["status"] == "invalid" and t["invalid_reason"] == "interrupted:inactive"
    part = conn.execute("SELECT * FROM session_parts WHERE session_id = ? AND part = 1", (sid,)).fetchone()
    assert part["end_reason"] == "interrupted"
    assert (engine._parse(part["ended_at"]) - engine._parse(part["started_at"])).total_seconds() < 120
    kinds = [r[0] for r in conn.execute("SELECT kind FROM events WHERE session_id = ?", (sid,))]
    assert "interruption_detected" in kinds and "trial_voided" in kinds
    engine.resume_session(conn, P, sid)
    after = {b["id"]: engine.block_staircase(conn, P, b["id"]).n_valid
             for b in conn.execute("SELECT id FROM blocks WHERE session_id = ?", (sid,))}
    assert after == before                              # every run continues where it stopped
    nxt = engine.next_trial(conn, P, sid)
    assert nxt["type"] == "trial"


def test_interrupted_training_continues_same_day_and_restarts_next_day(env):
    conn, clock = env
    rng = random.Random(6)
    engine.create_assignment(conn, P)
    run(conn, clock, engine.start_session(conn, P), rng)
    clock.advance(days=1)
    sid = engine.start_session(conn, P)
    for _ in range(50):
        spec = engine.next_trial(conn, P, sid)
        clock.advance(seconds=4)
        engine.submit_response(conn, P, spec["trial_id"], browser_report(spec, answer(conn, spec, rng)))
    engine.next_trial(conn, P, sid)
    clock.advance(minutes=5)
    assert engine.next_trial(conn, P, sid)["reason"] == "interrupted"
    clock.advance(seconds=61)
    engine.resume_session(conn, P, sid)
    run(conn, clock, sid, rng)
    counted = conn.execute(
        "SELECT COUNT(*) FROM trials WHERE session_id = ? AND COALESCE(invalid_reason,'') NOT LIKE 'interrupted%'",
        (sid,)).fetchone()[0]
    assert counted == 150


def test_client_events_are_logged(env):
    conn, _ = env
    sid = engine.start_session(conn, P, mode="practice")
    engine.log_client_event(conn, sid, "page_closing", {"note": "x"})
    assert conn.execute("SELECT COUNT(*) FROM events WHERE kind = 'client_page_closing'").fetchone()[0] == 1
    with pytest.raises(engine.EngineError):
        engine.log_client_event(conn, sid, "anything")


def test_study_day_rolls_over_at_4am_not_midnight(env):
    conn, clock = env
    rng = random.Random(21)
    engine.create_assignment(conn, P)
    assert P.raw["session"]["day_rollover_hour"] == 4
    clock.t = datetime(2026, 12, 1, 23, 58, tzinfo=timezone.utc)  # tests run in UTC
    sid = engine.start_session(conn, P)
    for _ in range(60):  # on past midnight
        spec = engine.next_trial(conn, P, sid)
        clock.advance(seconds=4)
        engine.submit_response(conn, P, spec["trial_id"], browser_report(spec, answer(conn, spec, rng)))
    assert engine.next_trial(conn, P, sid)["type"] == "trial"
    assert conn.execute("SELECT status FROM sessions WHERE id = ?", (sid,)).fetchone()[0] == "active"
    engine.end_session(conn, sid)
    assert clock.t.hour == 0
    assert engine.today_state(conn, P)["state"] == "done_today"   # still study day 1 after midnight
    clock.t = datetime(2026, 12, 2, 4, 1, tzinfo=timezone.utc)
    st = engine.today_state(conn, P)
    assert st["state"] == "ready" and st["day"] == 2


def test_session_dated_by_midnight_rule_survives_the_update(env):
    """Started at 00:10 under the old rule (dated the new day); the 04:00 rule must not close it."""
    conn, clock = env
    engine.create_assignment(conn, P)
    clock.t = datetime(2026, 12, 2, 0, 10, tzinfo=timezone.utc)
    sid = engine.start_session(conn, P)
    conn.execute("UPDATE sessions SET local_date = '2026-12-02' WHERE id = ?", (sid,))  # old-rule date
    clock.advance(minutes=1)
    assert engine.today_state(conn, P)["state"] in ("running", "paused")
    assert conn.execute("SELECT status FROM sessions WHERE id = ?", (sid,)).fetchone()[0] == "active"
