"""Results page: training view stays blind, measurements unlock only after unblinding."""

import json

import pytest
from fastapi.testclient import TestClient

from ctrainer import engine, results, store
from ctrainer.api import create_app
from ctrainer.protocol import Protocol
from scripts.simulate_study import simulate

P = Protocol.load()


@pytest.fixture(scope="module")
def sim_db(tmp_path_factory):
    """Baseline, three training days, both checkpoints; not yet unblinded."""
    path = tmp_path_factory.mktemp("sim") / "sim.db"
    conn = simulate(str(path), seed=3, days={1, 2, 3, 4, 14, 28}, unblind=False, log=lambda m: None)
    conn.close()
    return path


def _client(path):
    return TestClient(create_app(db_path=str(path)))


def test_log_linear_fit_recovers_a_known_trend():
    days = list(range(1, 15))
    vals = [3.0 * 0.9 ** (d / 7) for d in days]
    f = results.log_linear_fit(days, vals)
    assert f["pct_per_week"] == pytest.approx(-10.0, abs=1e-6)
    assert f["r2"] == pytest.approx(1.0)
    assert results.log_linear_fit([1, 2], [1.0, 2.0]) is None


def test_training_view_names_no_region_axis_or_role(sim_db):
    with _client(sim_db) as c:
        r = c.get("/api/results/training")
    assert r.status_code == 200
    d = r.json()
    text = json.dumps(d)
    for rid in list(P.raw["regions"]) + list(P.raw["practice_regions"]):
        assert f'"{rid}"' not in text
    for word in ("holdout", "lightness", "chroma", "\"hue\"", "region", "_lab", "rgb"):
        assert word not in text.lower().replace("unblinded", "")
    sc = d["discrimination"]["staircases"]
    assert [s["label"] for s in sc] == ["A", "B", "C", "D"]
    # Training days only: days 2-4, nothing from baseline (1) or checkpoints (14, 28).
    assert {x["day"] for s in sc for x in s["days"]} == {2, 3, 4}
    assert all(s["fit"] is not None for s in sc)
    assert {x["day"] for x in d["delayed"]["days"]} == {2, 3, 4}
    assert d["speeded"]["trials"] and d["matching"]["days"]["isolated"]


def test_training_staircase_matches_engine_replay(sim_db):
    conn = store.connect(sim_db)
    d = results.training_progress(conn, P)
    trained = sorted(r for r, role in engine.roles(conn).items() if role == "training")
    current = sorted(engine.block_staircase(conn, P, conn.execute(
        "SELECT id FROM blocks WHERE role = 'training' AND region_id = ? ORDER BY rowid DESC LIMIT 1", (rid,)
    ).fetchone()[0]).level for rid in trained)
    assert sorted(s["current_level"] for s in d["discrimination"]["staircases"]) == pytest.approx(current)


def test_measurements_locked_until_unblind_then_complete(sim_db):
    with _client(sim_db) as c:
        assert c.get("/api/results/measurements").status_code == 423
        assert c.get("/results").status_code == 200
    conn = store.connect(sim_db)
    conn.execute("BEGIN IMMEDIATE")
    store.log_event(conn, "unblinded", None)
    conn.execute("COMMIT")
    with _client(sim_db) as c:
        r = c.get("/api/results/measurements")
    assert r.status_code == 200
    d = r.json()
    assert {r["phase"] for r in d["runs"]} == {"baseline", "checkpoint14", "checkpoint28"}
    assert len([r for r in d["runs"] if r["phase"] == "baseline"]) == 24
    run = d["runs"][0]
    assert run["fit"]["data"] and len(run["fit"]["x"]) == len(run["fit"]["p"])
    assert sum(p["n"] for p in run["fit"]["data"]) == run["n_valid"]
    roles = engine.roles(conn)
    for p in d["comparison"]["pairs"]:
        assert roles[p["training"]] == "training" and roles[p["holdout"]] == "holdout"
        assert p["training_checkpoint28"] is not None and p["holdout_checkpoint28"] is not None
    assert set(d["tasks"]) == {"matching", "delayed", "speeded"}
    assert set(d["tasks"]["matching"]) == {"baseline", "checkpoint14", "checkpoint28"}


def test_plotly_is_served_locally(tmp_path):
    with _client(tmp_path / "e.db") as c:
        r = c.get("/static/vendor/plotly.min.js")
    assert r.status_code == 200 and len(r.content) > 1_000_000
