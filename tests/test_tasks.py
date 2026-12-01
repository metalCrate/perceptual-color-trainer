import json
import random

import pytest

from ctrainer import engine
from ctrainer.color import delta_e00
from ctrainer.tasks import lab_of
from tests.sim_tasks import SECONDS, stimulus, task_report
from tests.test_engine_api import FORBIDDEN
from tests.test_registered import P, answer, browser_report, env, run  # noqa: F401


def _skip_discrimination(conn, clock, sid, rng):
    """Answer 2IFC trials until the first task trial is served."""
    while True:
        spec = engine.next_trial(conn, P, sid)
        if spec["type"] == "pause":
            clock.advance(seconds=90)
            engine.resume_session(conn, P, sid)
            continue
        if spec["type"] != "trial":
            return spec
        clock.advance(seconds=4)
        engine.submit_response(conn, P, spec["trial_id"], browser_report(spec, answer(conn, spec, rng)))


def _task_rows(conn, sid):
    return conn.execute("SELECT * FROM task_blocks WHERE session_id = ? ORDER BY seq", (sid,)).fetchall()


def test_baseline_runs_all_tasks_after_discrimination_and_stores_results(env):
    conn, clock = env
    rng = random.Random(3)
    engine.create_assignment(conn, P)
    sid = engine.start_session(conn, P)
    blocks = _task_rows(conn, sid)
    assert [b["task"] for b in blocks] == ["matching", "delayed", "speeded"]
    assert {b["role"] for b in blocks} == {"measure"} and not any(b["feedback"] for b in blocks)
    first = _skip_discrimination(conn, clock, sid, rng)
    assert first["type"] == "task_trial" and first["task"] == "matching"
    assert not conn.execute("SELECT 1 FROM blocks WHERE session_id = ? AND status = 'active'", (sid,)).fetchone()
    engine.end_session(conn, sid)  # the task measurements carry over to the next day
    clock.advance(days=1)
    sid2 = engine.start_session(conn, P)
    assert run(conn, clock, sid2, rng)["reason"] == "completed"
    assert engine._phase_done(conn, "baseline", P)
    results = {b["task"]: json.loads(b["result"]) for b in _task_rows(conn, sid2) if b["status"] == "finished"}
    assert set(results["matching"]) == {"isolated", "surround"}
    assert set(results["delayed"]) == {"set_size_1", "set_size_3"}
    assert results["speeded"]["accuracy"] is not None


def test_unfinished_task_baseline_carries_over(env):
    conn, clock = env
    rng = random.Random(4)
    engine.create_assignment(conn, P)
    sid = engine.start_session(conn, P)
    _skip_discrimination(conn, clock, sid, rng)
    engine.end_session(conn, sid)
    assert not engine._phase_done(conn, "baseline", P)
    clock.advance(days=1)
    assert engine.today_state(conn, P)["phase"] == "baseline"
    sid2 = engine.start_session(conn, P)
    # Discrimination is finished, so only the three task measurements are scheduled.
    assert not conn.execute("SELECT 1 FROM blocks WHERE session_id = ?", (sid2,)).fetchone()
    assert [b["task"] for b in _task_rows(conn, sid2)] == ["matching", "delayed", "speeded"]


def test_task_colours_stay_away_from_holdouts(env):
    conn, clock = env
    rng = random.Random(5)
    engine.create_assignment(conn, P)
    holdouts = [P.region(r).lab for r, role in engine.roles(conn).items() if role == "holdout"]
    sid = engine.start_session(conn, P)
    run(conn, clock, sid, rng)
    limit = P.raw["tasks"]["holdout_exclusion_de00"]
    n = 0
    for row in conn.execute("SELECT task, stimulus FROM task_trials WHERE session_id = ?", (sid,)):
        st = json.loads(row["stimulus"])
        rgbs = {"matching": lambda s: [s["target_rgb"]] + ([s["surround_rgb"]] if s["surround_rgb"] else []),
                "delayed": lambda s: [it["rgb"] for it in s["items"]],
                "speeded": lambda s: s["patches"]}[row["task"]](st)
        for rgb in rgbs:
            for h in holdouts:
                # 8-bit rounding can move a colour by a fraction of a unit.
                assert delta_e00(lab_of(rgb), h) >= limit - 0.5
            n += 1
    assert n > 100


def test_task_trial_specs_hide_answers_and_invalid_reports_are_logged(env):
    conn, clock = env
    rng = random.Random(6)
    engine.create_assignment(conn, P)
    sid = engine.start_session(conn, P, mode="practice", practice_task="speeded")
    spec = engine.next_trial(conn, P, sid)
    assert spec["type"] == "task_trial" and not FORBIDDEN & set(spec)
    assert "odd_position" not in spec and "axis" not in spec
    rep = task_report(conn, spec, rng, {"durations_ms": {"stimulus": spec["duration_ms"] + 40}})
    out = engine.submit_response(conn, P, spec["trial_id"], rep)
    assert out["status"] == "invalid"
    row = conn.execute("SELECT invalid_reason FROM task_trials WHERE id = ?", (spec["trial_id"],)).fetchone()
    assert row[0] == "timing"
    again = engine.submit_response(conn, P, spec["trial_id"], task_report(conn, spec, rng))
    assert again["duplicate"] and again["status"] == "invalid"  # commit-once


@pytest.mark.parametrize("task", ["matching", "delayed", "speeded"])
def test_practice_per_task_has_feedback(env, task):
    conn, clock = env
    rng = random.Random(7)
    sid = engine.start_session(conn, P, mode="practice", practice_task=task)
    spec = engine.next_trial(conn, P, sid)
    out = engine.submit_response(conn, P, spec["trial_id"], task_report(conn, spec, rng))
    assert out["status"] == "valid" and out["feedback"]
    # The page shows feedback as a colour-coded frame, so it needs a grade (or a hit/miss).
    fb = out["feedback"]
    if task == "speeded":
        assert isinstance(fb["correct"], bool) and fb["odd_position"] in (1, 2, 3, 4)
    else:
        assert fb["grade"] in ("good", "ok", "bad")
    done = run(conn, clock, sid, rng)
    assert done["reason"] == "completed"


def test_closed_tab_during_task_voids_the_trial_and_resumes(env):
    conn, clock = env
    rng = random.Random(8)
    engine.create_assignment(conn, P)
    sid = engine.start_session(conn, P)
    spec = _skip_discrimination(conn, clock, sid, rng)
    clock.advance(minutes=5)  # tab closed mid-trial
    nxt = engine.next_trial(conn, P, sid)
    assert nxt["type"] == "pause" and nxt["reason"] == "interrupted"
    row = conn.execute("SELECT status, invalid_reason FROM task_trials WHERE id = ?", (spec["trial_id"],)).fetchone()
    assert row["status"] == "invalid" and row["invalid_reason"].startswith("interrupted")
    engine.resume_session(conn, P, sid)
    assert run(conn, clock, sid, rng)["reason"] == "completed"
    m = [b for b in _task_rows(conn, sid) if b["task"] == "matching"][0]
    valid = conn.execute("SELECT COUNT(*) FROM task_trials WHERE block_id = ? AND status = 'valid'", (m["id"],)).fetchone()[0]
    assert valid == m["n_trials"]  # the voided trial was replaced


def test_training_tasks_adapt_across_days(env):
    conn, clock = env
    rng = random.Random(9)
    engine.create_assignment(conn, P)
    run(conn, clock, engine.start_session(conn, P), rng)
    durations = []
    for _ in range(3):
        clock.advance(days=1)
        sid = engine.start_session(conn, P)
        blocks = _task_rows(conn, sid)
        assert {b["role"] for b in blocks} == {"training"} and all(b["feedback"] for b in blocks)
        run(conn, clock, sid, rng)
        first = conn.execute(
            "SELECT controller_before FROM task_trials WHERE session_id = ? AND task = 'speeded' ORDER BY seq LIMIT 1",
            (sid,)).fetchone()
        durations.append(json.loads(first[0]))
    assert durations[0]["history_n"] == 0
    assert durations[1]["history_n"] > 0 and durations[2]["history_n"] > durations[1]["history_n"]


def test_session_durations(env):
    """Simulated active minutes, for the README estimates."""
    conn, clock = env
    rng = random.Random(10)
    engine.create_assignment(conn, P)
    out = {}
    for label in ("baseline", "training"):
        sid = engine.start_session(conn, P)
        t0 = clock.t
        run(conn, clock, sid, rng)
        parts = conn.execute("SELECT COUNT(*) FROM session_parts WHERE session_id = ?", (sid,)).fetchone()[0]
        out[label] = ((clock.t - t0).total_seconds() / 60 - 1.5 * (parts - 1), parts)
        clock.advance(days=1)
    print(out)
    assert 15 <= out["training"][0] <= 35


def test_status_and_export_cover_tasks_blind(env, tmp_path, capsys):
    from ctrainer.__main__ import main
    conn, clock = env
    rng = random.Random(12)
    engine.create_assignment(conn, P)
    run(conn, clock, engine.start_session(conn, P), rng)
    db = conn.execute("PRAGMA database_list").fetchone()[2]
    main(["status", "--db", db])
    out = capsys.readouterr().out
    assert "task matching" in out and "task speeded" in out
    main(["export", "--db", db, "--out", str(tmp_path / "x.csv")])
    import csv
    rows = list(csv.DictReader(open(tmp_path / "x_tasks.csv", encoding="utf-8")))
    assert rows and all(r["stimulus"] == "" and r["response"] == "" for r in rows)
    for r in rows:
        if r["status"] == "valid":
            keys = set(json.loads(r["score"]))
            assert not keys & {"match_lab", "match_rgb", "target_hue", "response_hue"}


def test_progress_and_summary_stay_blind(env):
    conn, clock = env
    rng = random.Random(13)
    engine.create_assignment(conn, P)
    sid = engine.start_session(conn, P)
    seen = []
    for _ in range(60):
        spec = engine.next_trial(conn, P, sid)
        seen.append(spec["progress"])
        clock.advance(seconds=4)
        engine.submit_response(conn, P, spec["trial_id"], browser_report(spec, answer(conn, spec, rng)))
    assert seen[0] == 0 and seen[-1] > 0 and seen == sorted(seen)
    s = engine.session_summary(conn, P, sid)
    assert "performance" not in s
    assert s["estimated_left_s"] is None or s["estimated_left_s"] > 0
    text = json.dumps(s)
    for rid in P.raw["regions"]:
        assert f'"{rid}"' not in text
    run(conn, clock, sid, rng)
    assert engine.session_summary(conn, P, sid)["progress"] == 1.0
    clock.advance(days=1)
    sid2 = engine.start_session(conn, P)
    run(conn, clock, sid2, rng)
    s2 = engine.session_summary(conn, P, sid2)
    assert s2["progress"] == 1.0
    perf = s2["performance"]
    assert set(perf) == {"discrimination", "matching", "delayed", "speeded"}
    assert 0.5 < perf["discrimination"]["accuracy"] < 1
    for rid in P.raw["regions"]:
        assert f'"{rid}"' not in json.dumps(s2)


def test_summary_endpoint(tmp_path):
    from fastapi.testclient import TestClient
    from ctrainer.api import create_app
    app = create_app(db_path=str(tmp_path / "s.db"))
    with TestClient(app) as c:
        sid = c.post("/api/session/start", json={"mode": "practice", "task": "speeded"}).json()["session_id"]
        spec = c.post(f"/api/session/{sid}/next").json()
        assert spec["progress"] == 0
        s = c.get(f"/api/session/{sid}/summary").json()
        assert s["mode"] == "practice" and "performance" not in s


@pytest.mark.parametrize("picker, status, stored", [(None, "valid", "sliders"), ("sliders", "valid", "sliders"),
                                                    ("wheel", "valid", "wheel"), ("brush", "invalid", None)])
def test_matching_records_which_picker_was_used(env, picker, status, stored):
    conn, clock = env
    rng = random.Random(11)
    sid = engine.start_session(conn, P, mode="practice", practice_task="matching")
    spec = engine.next_trial(conn, P, sid)
    rep = task_report(conn, spec, rng)
    if picker:
        rep["response"]["picker"] = picker
    out = engine.submit_response(conn, P, spec["trial_id"], rep)
    assert out["status"] == status
    row = conn.execute("SELECT score, invalid_reason FROM task_trials WHERE id = ?", (spec["trial_id"],)).fetchone()
    if stored:
        assert json.loads(row["score"])["picker"] == stored
    else:
        assert row["invalid_reason"] == "bad_response"


# ------------------------------------------------------------ A8: speeded measurement to an estimate
def _old_track(protocol, history):
    """The rule before A8 (fixed steps, no resync), for the replay check."""
    d = protocol.raw["tasks"]["speeded"]["duration"]
    dur, run_, last, rev = float(d["start_ms"]), 0, 0, []
    for _, s in history:
        direction = 0
        if s["correct"]:
            run_ += 1
            if run_ >= 2:
                direction, run_ = -1, 0
        else:
            direction, run_ = 1, 0
        if direction:
            if last and direction != last:
                rev.append(s["duration_ms"])
            last = direction
            dur = min(max(dur * (d["down"] if direction < 0 else d["up"]), d["min_ms"]), d["max_ms"])
    return dur, rev


def test_speeded_old_trials_replay_with_their_own_steps():
    from ctrainer.tasks import speeded
    rng = random.Random(5)
    hist = [({}, {"correct": rng.random() < 0.75, "duration_ms": 100 + i}) for i in range(40)]
    dur, rev = _old_track(P, hist)
    tr = speeded.duration_track(P, hist)
    assert tr["duration_ms"] == pytest.approx(dur) and tr["reversals"] == rev


def test_speeded_fast_steps_until_first_reversal():
    from ctrainer.tasks import speeded
    d = P.raw["tasks"]["speeded"]["duration"]
    hist, track = [], float(d["start_ms"])
    for _ in range(4):  # 4 correct: two fast moves down
        hist.append(({"track_ms": track}, {"correct": True, "duration_ms": track}))
        track = speeded.duration_track(P, hist)["duration_ms"]
    assert track == pytest.approx(d["start_ms"] * d["fast_down"] ** 2)
    hist.append(({"track_ms": track}, {"correct": False, "duration_ms": track}))  # first reversal: normal steps
    assert speeded.duration_track(P, hist)["duration_ms"] == pytest.approx(track * d["up"])


def _speeded_measure_blocks(conn):
    return conn.execute("SELECT * FROM task_blocks WHERE task = 'speeded' AND role = 'measure'"
                        " AND status = 'finished' ORDER BY rowid").fetchall()


def test_speeded_measurement_runs_to_an_estimate(env):
    conn, clock = env
    rng = random.Random(21)
    engine.create_assignment(conn, P)
    assert run(conn, clock, engine.start_session(conn, P), rng)["reason"] == "completed"
    (b,) = _speeded_measure_blocks(conn)
    res = json.loads(b["result"])
    assert res["duration_threshold_ms"] is not None and res["n_reversals"] >= 8
    assert 40 <= res["n_trials"] <= 80
    assert engine._phase_done(conn, "baseline", P)


def test_measurement_without_estimate_can_be_finished_the_same_day(env, monkeypatch):
    from ctrainer.tasks import speeded
    conn, clock = env
    rng = random.Random(22)
    engine.create_assignment(conn, P)
    # Day 1 as run before A8: 40 trials, no early end, and too few reversals for an estimate.
    with monkeypatch.context() as m:
        m.setattr(speeded, "block_done", lambda *a: False)
        m.setattr(speeded, "n_trials", lambda protocol, role: 40)
        import tests.test_registered as tr

        def always_right(conn_, spec, rng_, overrides=None):
            rep = task_report(conn_, spec, rng_, overrides)
            if spec["task"] == "speeded":
                rep["response"] = {"position": stimulus(conn_, spec["trial_id"])["odd_position"]}
            return rep
        m.setattr(tr, "task_report", always_right)
        sid = engine.start_session(conn, P)
        assert run(conn, clock, sid, rng)["reason"] == "completed"
    (old,) = _speeded_measure_blocks(conn)
    old_res = json.loads(old["result"])
    assert old_res["duration_threshold_ms"] is None and old_res["n_trials"] == 40
    assert not engine._phase_done(conn, "baseline", P)
    state = engine.today_state(conn, P)
    assert state["state"] == "ready" and state["topup"] is True
    sid2 = engine.start_session(conn, P)
    assert [e["kind"] for e in conn.execute("SELECT kind FROM events WHERE session_id = ?", (sid2,))].count(
        "measurement_topup") == 1
    blocks = _task_rows(conn, sid2)
    assert [b["task"] for b in blocks] == ["speeded"] and blocks[0]["n_trials"] == 40
    assert not conn.execute("SELECT 1 FROM blocks WHERE session_id = ?", (sid2,)).fetchone()
    # The continuation picks up from the last duration of day 1.
    spec = engine.next_trial(conn, P, sid2)
    hist = engine._task_history(conn, blocks[0])
    assert len(hist) == 40
    assert json.loads(conn.execute("SELECT controller_before FROM task_trials WHERE id = ?",
                                   (spec["trial_id"],)).fetchone()[0])["history_n"] == 40
    clock.advance(seconds=2)
    engine.submit_response(conn, P, spec["trial_id"], task_report(conn, spec, rng))
    assert run(conn, clock, sid2, rng)["reason"] == "completed"
    new = _speeded_measure_blocks(conn)[-1]
    res = json.loads(new["result"])
    assert res["n_trials"] > 40 and (res["duration_threshold_ms"] is not None or res["n_trials"] == 80)
    assert engine._phase_done(conn, "baseline", P)
    assert engine.today_state(conn, P)["state"] == "done_today"
    with pytest.raises(engine.EngineError):
        engine.start_session(conn, P)


def test_no_topup_when_measurements_are_complete(env):
    conn, clock = env
    engine.create_assignment(conn, P)
    run(conn, clock, engine.start_session(conn, P), random.Random(23))
    assert engine.today_state(conn, P)["state"] == "done_today"


def test_grade_bands():
    from ctrainer.tasks import grade
    assert [grade(e, 20, 40) for e in (0, 19.9, 20, 40, 40.1)] == ["good", "good", "ok", "ok", "bad"]
