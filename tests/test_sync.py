"""Two simulated devices sharing a sync folder."""

import json
import random
import sqlite3

import pytest

from ctrainer import engine, store, sync
from tests.test_registered import Clock, P, run


@pytest.fixture
def two(tmp_path, monkeypatch):
    clock = Clock()
    monkeypatch.setattr(engine, "_clock", clock)
    folder = tmp_path / "cloud"
    folder.mkdir()
    a = store.connect(tmp_path / "a.db", create=True)
    b = store.connect(tmp_path / "b.db", create=True)
    for conn, name in ((a, "Laptop"), (b, "Desktop")):
        conn.execute("BEGIN")
        sync.configure(conn, folder=str(folder), label=name)
        conn.execute("COMMIT")
    return a, b, clock, folder


def push(conn):
    sync.write_snapshot(conn)


def pull(conn):
    reps = sync.import_folder(conn)
    assert all(r["ok"] for r in reps), reps
    return reps


def counts(conn):
    return {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
            for t in ("sessions", "trials", "task_trials", "blocks", "task_blocks", "plan_items")}


def test_alternating_devices_continue_one_study(two):
    a, b, clock, folder = two
    rng = random.Random(1)
    engine.create_assignment(a, P)
    push(a)
    pull(b)
    assert engine.verify_assignment(b, P)["ok"]
    assert engine.get_assignment(b)["assignment_sha256"] == engine.get_assignment(a)["assignment_sha256"]

    # Day 1 on A: baseline, stopped partway (A's staircases are mid-run).
    sid = engine.start_session(a, P)
    for _ in range(300):
        spec = engine.next_trial(a, P, sid)
        if spec["type"] != "trial":
            break
        clock.advance(seconds=4)
        from tests.test_registered import answer, browser_report
        engine.submit_response(a, P, spec["trial_id"], browser_report(spec, answer(a, spec, rng)))
    engine.end_session(a, sid)
    push(a)

    # Day 2 on B: B continues the baseline where A left off.
    clock.advance(days=1)
    pull(b)
    assert engine.today_state(b, P)["phase"] == "baseline"
    done_on_a = b.execute("SELECT COUNT(*) FROM plan_items WHERE phase = 'baseline' AND status = 'done'").fetchone()[0]
    assert done_on_a > 0
    sid_b = engine.start_session(b, P)
    assert run(b, clock, sid_b, rng)["reason"] == "completed"
    push(b)
    assert engine._phase_done(b, "baseline", P)

    # Day 3 on A: A sees the finished baseline and trains; staircases continue from B's data.
    clock.advance(days=1)
    pull(a)
    assert engine._phase_done(a, "baseline", P)
    assert not a.execute("SELECT 1 FROM missed_days").fetchone()
    assert engine.today_state(a, P)["phase"] == "training"
    sid3 = engine.start_session(a, P)
    run(a, clock, sid3, rng)
    push(a)
    pull(b)
    assert counts(a) == counts(b)
    # Each device's sessions keep their owner.
    owners = {r[0] for r in b.execute("SELECT DISTINCT device_id FROM sessions")}
    assert owners == {store.device_id(a), store.device_id(b)}
    # Merging again changes nothing.
    before = counts(a)
    pull(a)
    pull(b)
    assert counts(a) == before == counts(b)


def test_one_session_per_day_across_devices(two):
    a, b, clock, folder = two
    rng = random.Random(2)
    engine.create_assignment(a, P)
    push(a); pull(b)
    sid = engine.start_session(a, P)
    push(a)
    pull(b)
    st = engine.today_state(b, P)
    assert st["state"] == "elsewhere" and st["device"] == "Laptop"
    run(a, clock, sid, rng)
    push(a)
    pull(b)
    assert engine.today_state(b, P)["state"] == "done_today"
    with pytest.raises(engine.EngineError):
        engine.start_session(b, P)


def test_duplicate_day_is_flagged_and_missed_day_withdrawn(two):
    a, b, clock, folder = two
    rng = random.Random(3)
    engine.create_assignment(a, P)
    push(a); pull(b)
    sid = engine.start_session(a, P)
    engine.end_session(a, sid)
    # Days 1 and 2 on A, synced; day 3 on B.
    clock.advance(days=1)
    sid2 = engine.start_session(a, P)
    engine.end_session(a, sid2)
    push(a)
    clock.advance(days=1)
    pull(b)
    sid3 = engine.start_session(b, P)
    engine.end_session(b, sid3)
    assert not b.execute("SELECT 1 FROM missed_days").fetchone()
    # Day 3 also on A, which has not seen B's session yet: both kept, flagged once.
    a_dates = {r[0] for r in a.execute("SELECT local_date FROM sessions")}
    assert len(a_dates) == 2
    sid_a3 = engine.start_session(a, P)  # A did not see B's session yet
    engine.end_session(a, sid_a3)
    push(a); push(b)
    pull(a); pull(b)
    for conn in (a, b):
        flags = conn.execute("SELECT payload FROM events WHERE kind = 'duplicate_day'").fetchall()
        assert len(flags) == 1
    assert counts(a) == counts(b)


def test_missed_day_withdrawn_when_other_device_ran_it(two):
    a, b, clock, folder = two
    engine.create_assignment(a, P)
    push(a); pull(b)
    engine.end_session(a, engine.start_session(a, P))   # day 1 on A
    push(a); pull(b)
    clock.advance(days=1)
    engine.end_session(a, engine.start_session(a, P))   # day 2 on A, not yet synced
    clock.advance(days=1)
    engine.end_session(b, engine.start_session(b, P))   # day 3 on B logs day 2 as missed
    assert [r[0] for r in b.execute("SELECT day_index FROM missed_days")] == [2]
    push(a); pull(b)
    assert not b.execute("SELECT 1 FROM missed_days").fetchone()
    assert b.execute("SELECT 1 FROM events WHERE kind = 'missed_day_withdrawn'").fetchone()
    pull(b)
    assert b.execute("SELECT COUNT(*) FROM events WHERE kind = 'missed_day_withdrawn'").fetchone()[0] == 1


def test_different_assignments_are_refused(two):
    a, b, clock, folder = two
    engine.create_assignment(a, P)
    engine.create_assignment(b, P)  # the mistake: `assign` run on both devices
    push(a)
    reps = sync.import_folder(b)
    assert not reps[0]["ok"] and "different assignment" in reps[0]["error"]
    assert b.execute("SELECT COUNT(*) FROM sessions").fetchone()[0] == 0
    assert b.execute("SELECT 1 FROM events WHERE kind = 'sync_refused'").fetchone()


def test_stale_relay_never_overwrites_owner(two, tmp_path):
    a, b, clock, folder = two
    rng = random.Random(4)
    engine.create_assignment(a, P)
    push(a); pull(b)
    sid = engine.start_session(a, P)
    push(a); pull(b)                 # B holds A's session as active
    run(a, clock, sid, rng)          # A finishes it
    push(a)
    # B's (stale) file also contains A's session as active. Importing B into A must not regress it.
    push(b)
    reps = sync.import_folder(a)
    assert all(r["ok"] for r in reps)
    assert a.execute("SELECT status FROM sessions WHERE id = ?", (sid,)).fetchone()[0] == "completed"
    pull(b)
    assert b.execute("SELECT status FROM sessions WHERE id = ?", (sid,)).fetchone()[0] == "completed"


def test_damaged_or_foreign_files_are_refused(two):
    a, b, clock, folder = two
    (folder / "junk.ctsync").write_bytes(b"not a database")
    reps = sync.import_folder(a)
    assert len(reps) == 1 and not reps[0]["ok"]


def test_checkpoint_on_another_device_warns(two):
    a, b, clock, folder = two
    rng = random.Random(5)
    engine.create_assignment(a, P)
    run(a, clock, engine.start_session(a, P), rng)
    push(a)
    clock.advance(days=13)
    pull(b)
    st = engine.today_state(b, P)
    assert st["phase"] == "checkpoint" and "Laptop" in st["device_note"]
    assert "device_note" not in engine.today_state(a, P)


def test_api_sync_roundtrip(tmp_path):
    from fastapi.testclient import TestClient
    from ctrainer.api import create_app
    folder = tmp_path / "cloud"
    folder.mkdir()
    app_a = create_app(db_path=str(tmp_path / "a.db"))
    app_b = create_app(db_path=str(tmp_path / "b.db"))
    with TestClient(app_a) as ca, TestClient(app_b) as cb:
        engine.create_assignment(app_a.state.conn, P)
        r = ca.post("/api/sync/config", json={"folder": str(folder), "device": "Laptop"})
        assert r.status_code == 200 and r.json()["folder_ok"]
        assert ca.post("/api/sync/config", json={"folder": str(tmp_path / "nope")}).status_code == 409
        cb.post("/api/sync/config", json={"folder": str(folder), "device": "Desktop"})
        assert cb.get("/api/today").json()["state"] == "ready"
        files = {f["file"] for f in cb.get("/api/sync").json()["files"]}
        assert len(files) == 2
        # Manual file route: download from A, upload to a third device.
        blob = ca.get("/api/sync/download").content
        app_c = create_app(db_path=str(tmp_path / "c.db"))
        with TestClient(app_c) as cc:
            assert cc.get("/api/today").json()["state"] == "no_assignment"
            r = cc.post("/api/sync/upload", content=blob)
            assert r.status_code == 200 and r.json()["ok"]
            assert cc.get("/api/today").json()["state"] == "ready"
            assert cc.post("/api/sync/upload", content=b"garbage").status_code == 409
