"""Results for the results page (``/results``).

Two views with different blinding:

* ``training_progress`` is available during the study. It reports the
  training staircases and the training blocks of the three tasks: what the
  participant practises anyway. Staircases are labelled A-D in order of first
  use; no region id, axis, colour or role is returned, and nothing from
  baseline or checkpoint sessions is included.
* ``measurements`` returns baseline and checkpoint thresholds, the Psi fits
  behind them, the holdout-versus-trained comparison and the task
  measurements. It is locked until ``python -m ctrainer unblind --confirm``
  has been run (an ``unblinded`` event exists, on any device).
"""

from __future__ import annotations

import json
import math
from collections import defaultdict
from datetime import date

import numpy as np

from ctrainer import engine
from ctrainer.protocol import Protocol
from ctrainer.psi import TARGET_P, PsiController, level_at
from ctrainer.staircase import Staircase

PHASES = ("baseline", "checkpoint14", "checkpoint28")


# ------------------------------------------------------------------ helpers
def is_unblinded(conn) -> bool:
    return conn.execute("SELECT 1 FROM events WHERE kind = 'unblinded' LIMIT 1").fetchone() is not None


def _start(conn) -> date | None:
    a = engine.get_assignment(conn)
    if a is None or a["start_local_date"] is None:
        return None
    return date.fromisoformat(a["start_local_date"])


def _day(start: date | None, local_date: str) -> int | None:
    return None if start is None else (date.fromisoformat(local_date) - start).days + 1


def _gmean(xs) -> float | None:
    xs = [x for x in xs if x is not None and x > 0]
    return math.exp(sum(math.log(x) for x in xs) / len(xs)) if xs else None


def _median(xs) -> float | None:
    xs = sorted(x for x in xs if x is not None)
    if not xs:
        return None
    m = len(xs) // 2
    return xs[m] if len(xs) % 2 else (xs[m - 1] + xs[m]) / 2


def log_linear_fit(days, values) -> dict | None:
    """Least-squares fit of log(value) = a + b * day (an exponential trend).

    Returns the fitted curve, the change per week in percent and R^2; None
    with fewer than 3 distinct days.
    """
    pts = [(d, v) for d, v in zip(days, values) if d is not None and v is not None and v > 0]
    if len({d for d, _ in pts}) < 3:
        return None
    x = np.array([d for d, _ in pts], float)
    y = np.log([v for _, v in pts])
    b, a = np.polyfit(x, y, 1)
    pred = a + b * x
    ss_res = float(((y - pred) ** 2).sum())
    ss_tot = float(((y - y.mean()) ** 2).sum())
    xs = np.linspace(x.min(), x.max(), 30)
    return {
        "days": [round(float(v), 3) for v in xs],
        "values": [float(v) for v in np.exp(a + b * xs)],
        "pct_per_week": float((math.exp(7 * b) - 1) * 100),
        "r2": None if ss_tot == 0 else 1 - ss_res / ss_tot,
        "n": len(pts),
    }


def _daily(rows, key_day):
    by = defaultdict(list)
    for r in rows:
        by[key_day(r)].append(r)
    return sorted(by.items(), key=lambda kv: (kv[0] is None, kv[0]))


# ---------------------------------------------------------- training view
def training_progress(conn, protocol: Protocol) -> dict:
    """Training staircases and task training. Contains no region, axis or role."""
    start = _start(conn)
    return {
        "unblinded": is_unblinded(conn),
        "start_date": start.isoformat() if start else None,
        "discrimination": _training_staircases(conn, protocol, start),
        "matching": _training_matching(conn, start),
        "delayed": _training_delayed(conn, start),
        "speeded": _training_speeded(conn, start),
    }


def _training_staircases(conn, protocol: Protocol, start) -> dict:
    rows = conn.execute(
        "SELECT t.region_id, t.requested_de00, t.correct, s.local_date FROM trials t"
        " JOIN blocks b ON b.id = t.block_id JOIN sessions s ON s.id = t.session_id"
        " WHERE b.role = 'training' AND s.mode = 'training' AND t.status = 'valid' AND t.is_anchor = 0"
        " ORDER BY t.committed_at, t.rowid").fetchall()
    order: list[str] = []
    per: dict[str, list] = defaultdict(list)
    for r in rows:
        if r["region_id"] not in per:
            order.append(r["region_id"])
        per[r["region_id"]].append(r)
    params = engine._tracking(protocol)
    staircases, daily_all = [], defaultdict(list)
    for i, rid in enumerate(order):
        label = chr(ord("A") + i)
        trs = per[rid]
        sc = Staircase.replay(params, [r["correct"] for r in trs])
        trials = []
        for n, (r, h) in enumerate(zip(trs, sc.history), start=1):
            trials.append({"n": n, "level": r["requested_de00"], "correct": bool(r["correct"]),
                           "reversal": h["reversal"], "day": _day(start, r["local_date"]), "date": r["local_date"]})
        days = []
        for d, grp in _daily(trials, lambda t: t["day"]):
            levels = [t["level"] for t in grp]
            rev = [t["level"] for t in grp if t["reversal"]]
            days.append({"day": d, "date": grp[0]["date"], "n": len(grp),
                         "accuracy": sum(t["correct"] for t in grp) / len(grp),
                         "gmean_level": _gmean(levels), "median_reversal": _median(rev), "n_reversals": len(rev)})
            daily_all[d].extend(levels)
        staircases.append({
            "label": label, "trials": trials, "days": days,
            "current_level": sc.level, "n_valid": sc.n_valid, "n_reversals": len(sc.reversal_levels),
            "fit": log_linear_fit([d["day"] for d in days], [d["gmean_level"] for d in days]),
        })
    overall = [{"day": d, "gmean_level": _gmean(v), "n": len(v)} for d, v in sorted(daily_all.items(), key=lambda kv: (kv[0] is None, kv[0]))]
    return {"staircases": staircases, "overall_days": overall,
            "overall_fit": log_linear_fit([d["day"] for d in overall], [d["gmean_level"] for d in overall])}


def _task_training_rows(conn, task: str):
    rows = conn.execute(
        "SELECT t.score, t.controller_before, t.rt_ms, s.local_date, b.id AS block_id, b.result FROM task_trials t"
        " JOIN task_blocks b ON b.id = t.block_id JOIN sessions s ON s.id = t.session_id"
        " WHERE t.task = ? AND b.role = 'training' AND b.phase = 'training' AND t.status = 'valid'"
        " ORDER BY t.committed_at, t.rowid", (task,)).fetchall()
    return [{"score": json.loads(r["score"] or "{}"), "ctl": json.loads(r["controller_before"] or "{}"),
             "date": r["local_date"], "block_id": r["block_id"], "result": r["result"]} for r in rows]


def _training_matching(conn, start) -> dict:
    rows = _task_training_rows(conn, "matching")
    trials = [{"n": i, "day": _day(start, r["date"]), "date": r["date"], "error_de00": r["score"].get("error_de00"),
               "context": r["score"].get("context"), "picker": r["score"].get("picker")}
              for i, r in enumerate(rows, start=1)]
    out = {"trials": trials, "days": {}, "fits": {}}
    for ctx in ("isolated", "surround"):
        days = []
        for d, grp in _daily([t for t in trials if t["context"] == ctx], lambda t: t["day"]):
            errs = [t["error_de00"] for t in grp]
            days.append({"day": d, "date": grp[0]["date"], "n": len(grp), "median_de00": _median(errs),
                         "mean_de00": sum(errs) / len(errs)})
        out["days"][ctx] = days
        out["fits"][ctx] = log_linear_fit([d["day"] for d in days], [d["median_de00"] for d in days])
    return out


def _training_delayed(conn, start) -> dict:
    rows = _task_training_rows(conn, "delayed")
    trials = [{"n": i, "day": _day(start, r["date"]), "date": r["date"],
               "abs_error_deg": abs(r["score"].get("error_deg", 0.0)),
               "set_size": r["score"].get("set_size"), "delay_ms": r["score"].get("delay_ms")}
              for i, r in enumerate(rows, start=1)]
    days = []
    for d, grp in _daily(trials, lambda t: t["day"]):
        days.append({"day": d, "date": grp[0]["date"], "n": len(grp),
                     "mean_abs_error_deg": sum(t["abs_error_deg"] for t in grp) / len(grp),
                     "mean_set_size": sum(t["set_size"] for t in grp) / len(grp),
                     "mean_delay_ms": sum(t["delay_ms"] for t in grp) / len(grp),
                     "max_set_size": max(t["set_size"] for t in grp)})
    return {"trials": trials, "days": days}


def _training_speeded(conn, start) -> dict:
    rows = _task_training_rows(conn, "speeded")
    trials = [{"n": i, "day": _day(start, r["date"]), "date": r["date"], "duration_ms": r["score"].get("duration_ms"),
               "correct": bool(r["score"].get("correct")), "rt_ms": r["score"].get("rt_ms")}
              for i, r in enumerate(rows, start=1)]
    results = {r["block_id"]: json.loads(r["result"]) for r in rows if r["result"]}
    by_day_thr = defaultdict(list)
    for r in rows:
        res = results.get(r["block_id"])
        if res and res.get("duration_threshold_ms"):
            by_day_thr[_day(start, r["date"])].append(res["duration_threshold_ms"])
    days = []
    for d, grp in _daily(trials, lambda t: t["day"]):
        days.append({"day": d, "date": grp[0]["date"], "n": len(grp),
                     "accuracy": sum(t["correct"] for t in grp) / len(grp),
                     "gmean_duration_ms": _gmean([t["duration_ms"] for t in grp]),
                     "threshold_ms": _gmean(set(by_day_thr.get(d, [])))})
    fit_vals = [d["threshold_ms"] or d["gmean_duration_ms"] for d in days]
    return {"trials": trials, "days": days, "fit": log_linear_fit([d["day"] for d in days], fit_vals)}


# ------------------------------------------------------- measurement view
class Locked(Exception):
    """Measurements stay hidden until the unblind step has been run."""


def measurements(conn, protocol: Protocol) -> dict:
    if not is_unblinded(conn):
        raise Locked("Measurement results unlock after `python -m ctrainer unblind --confirm` (after Day 28).")
    a = engine.get_assignment(conn)
    pairs = json.loads(a["assignment_json"])["pairs"] if a else []
    roles = engine.roles(conn)
    start = _start(conn)
    regions = {rid: {"region": rid, "axis": reg["axis"], "stratum": reg.get("stratum"),
                     "role": roles.get(rid, "unassigned"), "lch": reg["lch"]}
               for rid, reg in protocol.raw["regions"].items()}
    blocks = conn.execute(
        "SELECT b.id, b.region_id, b.result, p.phase, p.rep, s.local_date FROM blocks b"
        " JOIN plan_items p ON p.id = b.plan_item_id JOIN sessions s ON s.id = b.session_id"
        " WHERE b.role = 'measure' AND b.status = 'finished' AND s.mode IN ('baseline', 'checkpoint')"
        " ORDER BY s.started_at, b.seq").fetchall()
    runs = []
    for b in blocks:
        res = json.loads(b["result"] or "{}")
        runs.append({"block_id": b["id"], "region": b["region_id"], "phase": b["phase"], "rep": b["rep"],
                     "day": _day(start, b["local_date"]), "date": b["local_date"],
                     "threshold": res.get("threshold"), "ci95": res.get("ci95"), "status": res.get("status"),
                     "n_valid": res.get("n_valid"), "fit": _psi_fit(conn, protocol, b["id"])})
    thresholds = defaultdict(dict)
    for rid in regions:
        for ph in PHASES:
            vals = [r["threshold"] for r in runs if r["region"] == rid and r["phase"] == ph]
            if vals:
                thresholds[rid][ph] = _gmean(vals)
    return {
        "regions": list(regions.values()),
        "pairs": pairs,
        "runs": runs,
        "thresholds": thresholds,
        "comparison": _comparison(pairs, thresholds),
        "tasks": _task_measurements(conn),
    }


def _psi_fit(conn, protocol: Protocol, block_id: str) -> dict | None:
    rows = conn.execute(
        "SELECT requested_de00, correct FROM trials WHERE block_id = ? AND status = 'valid' AND is_anchor = 0"
        " ORDER BY seq", (block_id,)).fetchall()
    cfg = protocol.raw.get("measurement", {})
    if not rows or cfg.get("method") != "psi":
        return None
    c = PsiController.replay(cfg, [(r["requested_de00"], r["correct"]) for r in rows])
    psi = c.psi
    post = psi._post()
    curve = (post[..., None] * psi.pc).sum(axis=(0, 1))  # posterior-predictive p(correct)
    alpha = float(np.exp((post * np.log(psi.A)).sum()))
    beta = float(np.exp((post * np.log(psi.B)).sum()))
    data = defaultdict(lambda: [0, 0])
    for r in rows:
        k = round(float(r["requested_de00"]), 3)
        data[k][0] += 1
        data[k][1] += int(r["correct"])
    return {
        "x": [round(float(v), 4) for v in psi.xs], "p": [round(float(v), 4) for v in curve],
        "alpha": alpha, "beta": beta, "lapse": psi.lapse, "target_p": TARGET_P,
        "x_target": float(level_at(TARGET_P, alpha, beta, psi.lapse)),
        "data": [{"level": k, "n": n, "k": kc} for k, (n, kc) in sorted(data.items())],
    }


def _change(thr: dict, ph: str) -> float | None:
    """Percent change of threshold from baseline (negative = better)."""
    b, v = thr.get("baseline"), thr.get(ph)
    return None if not b or not v else (v / b - 1) * 100


def _comparison(pairs, thresholds) -> dict:
    rows = []
    for p in pairs:
        row = {"axis": p["axis"], "training": p["training"], "holdout": p["holdout"]}
        for ph in ("checkpoint14", "checkpoint28"):
            row[f"training_{ph}"] = _change(thresholds.get(p["training"], {}), ph)
            row[f"holdout_{ph}"] = _change(thresholds.get(p["holdout"], {}), ph)
        rows.append(row)
    summary = {}
    # Checkpoints measure only the eight assignment regions, so there is no
    # untrained, unassigned comparison group after baseline.
    for role in ("training", "holdout"):
        ids = [p[role] for p in pairs]
        for ph in ("checkpoint14", "checkpoint28"):
            ratios = [thresholds[r][ph] / thresholds[r]["baseline"] for r in ids
                      if thresholds.get(r, {}).get(ph) and thresholds[r].get("baseline")]
            g = _gmean(ratios)
            summary[f"{role}_{ph}"] = None if g is None else (g - 1) * 100
            summary[f"{role}_{ph}_n"] = len(ratios)
    for ph in ("checkpoint14", "checkpoint28"):
        t, h = summary.get(f"training_{ph}"), summary.get(f"holdout_{ph}")
        summary[f"transfer_{ph}"] = None if not t or h is None or t >= 0 else h / t
    return {"pairs": rows, "summary": summary}


def _task_measurements(conn) -> dict:
    out = defaultdict(dict)
    for b in conn.execute(
            "SELECT b.task, b.phase, b.result FROM task_blocks b JOIN sessions s ON s.id = b.session_id"
            " WHERE b.role = 'measure' AND b.status = 'finished' AND s.mode IN ('baseline', 'checkpoint')"
            " ORDER BY s.started_at, b.seq"):
        # A continuation block (A8) summarises the whole measurement, so the last one wins.
        out[b["task"]][b["phase"]] = json.loads(b["result"] or "{}")
    return out
