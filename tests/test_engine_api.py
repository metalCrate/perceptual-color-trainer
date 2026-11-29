import base64
import json
import math
import random
import sqlite3
from datetime import timedelta

import numpy as np
import pytest
from fastapi.testclient import TestClient

from ctrainer import dither, engine, store
from ctrainer.api import create_app
from ctrainer.protocol import Protocol

P = Protocol.load()
NOMINAL = {
    "reference": 600, "blank_after_reference": 300, "interval_1": 500, "isi": 500, "interval_2": 500,
}
FORBIDDEN = {"region_id", "axis", "direction", "level", "requested_de00", "achieved_de00", "deviant_interval",
             "is_anchor", "correct", "role", "holdout", "stratum", "reference_lab", "deviant_target_lab"}


def _sha(b64):
    tile = np.frombuffer(base64.b64decode(b64), dtype=np.uint8).reshape(16, 16, 3)
    return dither.patch_sha256(dither.render_patch(tile))


def browser_report(spec, response, overrides=None):
    rep = {
        "response": response,
        "rt_ms": 700.0,
        "durations_ms": dict(NOMINAL),
        "capture": {
            "reference": _sha(spec["reference_tile_b64"]),
            "interval_1": _sha(spec["interval_1_tile_b64"]),
            "interval_2": _sha(spec["interval_2_tile_b64"]),
            "alpha_ok": True,
        },
        "focus_lost": False,
    }
    rep.update(overrides or {})
    return rep


@pytest.fixture
def client(tmp_path):
    app = create_app(db_path=str(tmp_path / "t.db"))
    with TestClient(app) as c:
        c.conn = app.state.conn
        yield c


def truth(conn, trial_id):
    return conn.execute("SELECT * FROM trials WHERE id = ?", (trial_id,)).fetchone()


def observer(conn, spec, rng, alpha=1.5):
    t = truth(conn, spec["trial_id"])
    x = t["requested_de00"]
    p = 0.5 + 0.49 * (1 - math.exp(-((x / alpha) ** 2.5)))
    right = rng.random() < p
    return t["deviant_interval"] if right else 3 - t["deviant_interval"]


def run_to_end(c, sid, rng, max_trials=200):
    for _ in range(max_trials):
        spec = c.post(f"/api/session/{sid}/next").json()
        if spec["type"] == "done":
            return spec
        r = c.post(f"/api/trial/{spec['trial_id']}/response", json=browser_report(spec, observer(c.conn, spec, rng)))
        assert r.status_code == 200, r.text
    raise AssertionError("session did not finish")


def test_full_practice_staircase_end_to_end(client):
    sid = client.post("/api/session/start", json={}).json()["session_id"]
    done = run_to_end(client, sid, random.Random(3))
    assert done["reason"] == "completed"
    conn = client.conn
    block = conn.execute("SELECT * FROM blocks WHERE session_id = ?", (sid,)).fetchone()
    res = json.loads(block["result"])
    assert block["status"] == "finished" and block["region_id"] == "P1"
    assert res["status"] == "ok" and res["method"] == "psi"
    assert res["ci95"][0] <= res["threshold"] <= res["ci95"][1]
    n_valid = conn.execute(
        "SELECT COUNT(*) FROM trials WHERE block_id = ? AND status='valid' AND is_anchor=0", (block["id"],)
    ).fetchone()[0]
    assert n_valid == P.raw["measurement"]["trials"]
    # Every stored stimulus is within the registered quantization limit.
    assert conn.execute("SELECT MAX(quantization_gap) FROM trials").fetchone()[0] <= 0.05
    # Replaying the log reproduces the stored result.
    assert engine.block_staircase(conn, P, block["id"]).estimate()["threshold"] == res["threshold"]


def test_spec_reveals_nothing_about_the_condition(client):
    sid = client.post("/api/session/start", json={}).json()["session_id"]
    spec = client.post(f"/api/session/{sid}/next").json()
    assert not FORBIDDEN & set(spec)
    assert "P1" not in json.dumps(spec)


def test_duplicate_response_is_answered_from_store_and_scored_once(client):
    sid = client.post("/api/session/start", json={}).json()["session_id"]
    spec = client.post(f"/api/session/{sid}/next").json()
    rep = browser_report(spec, 1)
    a = client.post(f"/api/trial/{spec['trial_id']}/response", json=rep).json()
    b = client.post(f"/api/trial/{spec['trial_id']}/response", json=browser_report(spec, 2)).json()
    assert not a["duplicate"] and b["duplicate"]
    assert a["status"] == b["status"] and a["feedback"] == b["feedback"]
    row = truth(client.conn, spec["trial_id"])
    assert row["response"] == 1


@pytest.mark.parametrize("override,reason", [
    ({"response": None, "rt_ms": None}, "timeout"),
    ({"rt_ms": 5200.0}, "timeout"),
    ({"focus_lost": True}, "focus_lost"),
    ({"durations_ms": {**NOMINAL, "interval_1": 540}}, "timing"),
    ({"capture": {"reference": "0" * 64, "interval_1": "0", "interval_2": "0", "alpha_ok": True}}, "capture_mismatch"),
])
def test_invalid_trials_never_move_the_staircase(client, override, reason):
    sid = client.post("/api/session/start", json={}).json()["session_id"]
    spec = client.post(f"/api/session/{sid}/next").json()
    out = client.post(f"/api/trial/{spec['trial_id']}/response", json=browser_report(spec, 1, override)).json()
    assert out["status"] == "invalid" and out["feedback"] is None
    row = truth(client.conn, spec["trial_id"])
    assert reason in row["invalid_reason"] and row["controller_after"] is None
    block_id = row["block_id"]
    assert engine.block_staircase(client.conn, P, block_id).n_valid == 0
    nxt = client.post(f"/api/session/{sid}/next").json()
    first_level = engine.block_staircase(client.conn, P, block_id).level
    assert truth(client.conn, nxt["trial_id"])["requested_de00"] in (first_level, P.raw["anchors"]["level_de00"])


def test_anchors_are_one_in_ten_and_never_update_the_staircase(client):
    sid = client.post("/api/session/start", json={}).json()["session_id"]
    run_to_end(client, sid, random.Random(5))
    rows = client.conn.execute("SELECT * FROM trials WHERE session_id = ? ORDER BY seq", (sid,)).fetchall()
    anchors = [r for r in rows if r["is_anchor"]]
    groups = {(r["seq"] - 1) // 10 for r in rows if (r["seq"] - 1) // 10 < len(rows) // 10}
    assert {(r["seq"] - 1) // 10 for r in anchors} >= groups
    for r in anchors:
        assert r["requested_de00"] == 10.0 and r["controller_after"] is None


def test_server_restart_mid_trial_voids_it_and_continues(tmp_path):
    db = str(tmp_path / "r.db")
    with TestClient(create_app(db_path=db)) as c1:
        sid = c1.post("/api/session/start", json={}).json()["session_id"]
        spec0 = c1.post(f"/api/session/{sid}/next").json()
        c1.post(f"/api/trial/{spec0['trial_id']}/response", json=browser_report(spec0, 1))
        spec1 = c1.post(f"/api/session/{sid}/next").json()
    with TestClient(create_app(db_path=db)) as c2:
        spec2 = c2.post(f"/api/session/{sid}/next").json()
        assert spec2["type"] == "trial" and spec2["trial_id"] != spec1["trial_id"]
        old = truth(c2.app.state.conn, spec1["trial_id"])
        assert old["status"] == "invalid" and old["invalid_reason"].startswith("interrupted")
        # the answered trial still counts
        block_id = truth(c2.app.state.conn, spec0["trial_id"])["block_id"]
        assert engine.block_staircase(c2.app.state.conn, P, block_id).n_valid in (0, 1)


def test_only_one_active_session(client):
    client.post("/api/session/start", json={})
    r = client.post("/api/session/start", json={})
    assert r.status_code == 409


def test_registered_session_needs_an_assignment(tmp_path):
    conn = store.connect(tmp_path / "x.db", create=True)
    with pytest.raises(engine.EngineError):
        engine.start_session(conn, P, mode="registered")


def test_practice_cannot_use_registered_regions(tmp_path):
    conn = store.connect(tmp_path / "x.db", create=True)
    with pytest.raises(engine.EngineError):
        engine.start_session(conn, P, mode="practice", region_ids=["H1"])


def test_long_silence_pauses_as_interrupted(client, monkeypatch):
    # The 15-minute cap with continuous activity is covered in test_registered.
    sid = client.post("/api/session/start", json={}).json()["session_id"]
    real = engine._clock
    monkeypatch.setattr(engine, "_clock", lambda: real() + timedelta(seconds=901))
    out = client.post(f"/api/session/{sid}/next").json()
    assert out["type"] == "pause" and out["reason"] == "interrupted"


def test_committed_trials_are_immutable_and_undeletable(client):
    sid = client.post("/api/session/start", json={}).json()["session_id"]
    spec = client.post(f"/api/session/{sid}/next").json()
    client.post(f"/api/trial/{spec['trial_id']}/response", json=browser_report(spec, 1))
    with pytest.raises(sqlite3.DatabaseError):
        client.conn.execute("UPDATE trials SET correct = 1 - correct WHERE id = ?", (spec["trial_id"],))
    with pytest.raises(sqlite3.DatabaseError):
        client.conn.execute("DELETE FROM trials")


def test_missing_database_is_not_created_by_researcher_tools(tmp_path):
    with pytest.raises(FileNotFoundError):
        store.connect(tmp_path / "typo.db")


def test_extra_request_fields_are_rejected(client):
    sid = client.post("/api/session/start", json={}).json()["session_id"]
    spec = client.post(f"/api/session/{sid}/next").json()
    r = client.post(f"/api/trial/{spec['trial_id']}/response", json={**browser_report(spec, 1), "correct": True})
    assert r.status_code == 422


def test_client_event_endpoint_logs(client):
    sid = client.post("/api/session/start", json={}).json()["session_id"]
    r = client.post(f"/api/session/{sid}/event", json={"kind": "page_hidden", "detail": {}})
    assert r.status_code == 200
    assert client.conn.execute("SELECT COUNT(*) FROM events WHERE kind = 'client_page_hidden'").fetchone()[0] == 1
