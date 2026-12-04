"""Check the compact export against the simulator's actual trial log."""

import json
import sqlite3
from collections import Counter
from contextlib import closing

from scripts.simulate_study import simulate
from scripts.summarize_training import main, qc, task_results


def test_summary_from_simulation(tmp_path):
    db = tmp_path / "study.db"
    out = tmp_path / "summary.json"
    simulate(db, seed=3, days={1, 2, 3}, unblind=False, log=lambda _: None).close()
    main(["--db", str(db), "--out", str(out), "--levels"])
    report = json.loads(out.read_text(encoding="utf-8"))
    assert report["excluded_sessions_by_mode"] == {"baseline": 1}
    assert [s["study_day"] for s in report["sessions"]] == [2, 3]
    with closing(sqlite3.connect(db)) as conn:
        expected = 0
        order = {}
        for day, region, level, correct, anchor in conn.execute(
            """SELECT s.local_date,t.region_id,t.requested_de00,t.correct,t.is_anchor FROM trials t
               JOIN sessions s ON s.id=t.session_id WHERE s.mode='training' AND t.status='valid'
               ORDER BY t.committed_at,t.rowid"""
        ):
            expected += 1
            if not anchor:
                bins = order.setdefault(region, {}).setdefault(day, Counter())
                bins[level, correct] += 1
        for s in report["sessions"]:
            for region, track in zip(order, s["discrimination"], strict=True):
                counts = order[region][s["date"]]
                assert track["levels"] == [
                    [x, counts[x, 1], counts[x, 0] + counts[x, 1]] for x in sorted({k[0] for k in counts})]
                assert region not in json.dumps(track).split('"')
            for task in ("matching", "delayed", "speeded"):
                n = conn.execute(
                    """SELECT COUNT(*) FROM task_trials t JOIN sessions s ON s.id=t.session_id
                       WHERE s.mode='training' AND s.local_date=? AND t.task=? AND t.status='valid'""",
                    (s["date"], task)).fetchone()[0]
                expected += n
                assert n == sum(g["n"] for g in s[task])
            search = s["speeded"][0]
            assert search["correct"] == sum(k for _, k, _ in search["levels"])
            assert search["n"] == sum(n for _, _, n in search["levels"])
        assert report["valid_trials"] == expected

    last = report["sessions"][-1]
    main(["--db", str(db), "--out", str(out), "--since", last["date"], "--until", last["date"], "--levels"])
    assert json.loads(out.read_text(encoding="utf-8"))["sessions"] == [last]
    main(["--db", str(db), "--out", str(out), "--since", "2099-01-01"])
    assert json.loads(out.read_text(encoding="utf-8"))["sessions"] == []


def test_partial_matching_block_and_older_picker():
    rows = [{"status": "invalid", "invalid_reason": "timing,focus_lost"},
            {"status": "pending"},
            {"status": "valid", "rt_ms": None, "score": '{"context":"isolated","error_de00":0}'}]
    assert qc(rows) == {"valid": 1, "invalid": 1, "pending": 1,
                        "invalid_reason_combinations": {"timing,focus_lost": 1}}
    group, = task_results("matching", rows, False)
    assert group["picker"] == "sliders"
    assert group["error_de00"] == [1, 0, None, 0, 0, 0]
    assert group["n"] == 1 and group["rt_ms"] is None
