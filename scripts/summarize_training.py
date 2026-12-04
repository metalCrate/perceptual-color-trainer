"""Export blinded, session-level training evidence from a trainer SQLite database."""

import argparse
import json
import math
import os
import sqlite3
import statistics
import tempfile
from collections import Counter, defaultdict
from contextlib import closing
from datetime import date
from pathlib import Path


def describe(values):
    xs = sorted(x for x in values if x is not None)
    if not xs:
        return None

    def quantile(p):
        i = (len(xs) - 1) * p
        lo = int(i)
        return xs[lo] + (i - lo) * (xs[math.ceil(i)] - xs[lo])

    return [len(xs), round(statistics.mean(xs), 4),
            round(statistics.stdev(xs), 4) if len(xs) > 1 else None,
            *(round(quantile(p), 4) for p in (0.25, 0.5, 0.75))]


def qc(rows):
    counts = Counter(r["status"] for r in rows)
    reasons = Counter(r["invalid_reason"] or "unspecified" for r in rows if r["status"] == "invalid")
    return {**counts, "invalid_reason_combinations": dict(reasons)} if reasons else dict(counts)


def levels(pairs):
    bins = defaultdict(list)
    for level, correct in pairs:
        bins[level].append(correct)
    return [[x, sum(answers), len(answers)] for x, answers in sorted(bins.items())]


def circular_moment(angles):
    radians = [math.radians(x) for x in angles if x is not None]
    if not radians:
        return None
    return [round(statistics.mean(fn(x) for x in radians), 6) for fn in (math.cos, math.sin)]


def discrimination(rows, labels, include_levels):
    tracks = defaultdict(list)
    anchors = []
    for r in rows:
        if r["status"] == "valid":
            if r["is_anchor"]:
                anchors.append(r)
            else:
                tracks[labels[r["region_id"]]].append(r)
    out = []
    for track, trials in sorted(tracks.items()):
        requested = [t["requested_de00"] for t in trials]
        reversals = []
        for t in trials:
            before = json.loads(t["controller_before"])["reversals"]
            after = json.loads(t["controller_after"])["reversals"]
            reversals.extend(after[len(before):])
        row = {"track": track, "n": len(trials), "correct": sum(t["correct"] for t in trials),
               "requested_de00": describe(requested),
               "first_last_requested_de00": [requested[0], requested[-1]],
               "gmean_requested_de00": round(statistics.geometric_mean(requested), 4),
               "achieved_de00": describe(t["achieved_de00"] for t in trials),
               "max_gap_de00": round(max(t["quantization_gap"] for t in trials), 4),
               "reversal_de00": describe(reversals),
               "rt_ms": describe(t["rt_ms"] for t in trials)}
        if include_levels:
            row["levels"] = levels((t["requested_de00"], t["correct"]) for t in trials)
        out.append(row)
    return out, {"n": len(anchors), "correct": sum(t["correct"] for t in anchors)}


def task_results(task, rows, include_levels):
    groups = defaultdict(list)
    for r in rows:
        if r["status"] != "valid":
            continue
        s = json.loads(r["score"])
        if task == "matching":
            key = (s["context"], s.get("picker", "sliders"))
        elif task == "delayed":
            key = (s["set_size"], s["delay_ms"])
        else:
            key = ()
        groups[key].append((s, r["rt_ms"]))

    out = []
    for key, group in sorted(groups.items()):
        scores = [s for s, _ in group]
        row = {"n": len(group), "rt_ms": describe(rt for _, rt in group)}
        if task == "matching":
            row["context"], row["picker"] = key
            row["error_de00"] = describe(s["error_de00"] for s in scores)
            for field in ("d_lstar", "d_cstar"):
                row[field] = describe(s.get(field) for s in scores)
            row["mean_cos_sin_hue_error"] = circular_moment(s.get("d_hue_deg") for s in scores)
        elif task == "delayed":
            row["set_size"], row["delay_ms"] = key
            angles = [s["error_deg"] for s in scores]
            row["abs_error_deg"] = describe(abs(x) for x in angles)
            # First circular moment preserves direction and concentration across +/-180.
            row["mean_cos_sin_error"] = circular_moment(angles)
        else:
            row["correct"] = sum(s["correct"] for s in scores)
            row["duration_ms"] = describe(s["duration_ms"] for s in scores)
            row["correct_rt_ms"] = describe(rt for s, rt in group if s["correct"])
            if include_levels:
                row["levels"] = levels((s["duration_ms"], s["correct"]) for s in scores)
        out.append(row)
    return out


def build_report(conn, *, since=None, until=None, include_levels=False):
    # Assign letters before date filtering, in the results page's first-valid-use order.
    labels = {}
    for r in conn.execute(
        """SELECT t.region_id FROM trials t JOIN blocks b ON b.id=t.block_id
           JOIN sessions s ON s.id=t.session_id WHERE s.mode='training' AND b.role='training'
           AND t.status='valid' AND t.is_anchor=0 ORDER BY t.committed_at,t.rowid"""
    ):
        if r[0] not in labels:
            labels[r[0]] = chr(ord("A") + len(labels))
    have_tasks = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='task_trials'").fetchone()
    have_device = any(r[1] == "device_id" for r in conn.execute("PRAGMA table_info(sessions)"))
    start = conn.execute("SELECT start_local_date FROM assignment").fetchone()
    start = date.fromisoformat(start[0]) if start and start[0] else None
    report = {
        "format": "ctrainer.training.v1", "since": since, "until": until,
        "scope": "One participant. Training sessions and training blocks only. Session dates are local.",
        "guide": {
            "distributions": "[nonmissing n, mean, sample SD, Q1, median, Q3]; linear quantiles; null = unavailable.",
            "discrimination": "2IFC, chance 1/2. Lower achieved/requested dE00 is harder. Reversal levels describe training, not checkpoint thresholds. Anchors are separate.",
            "matching": "Lower error dE00 is better; d_lstar and d_cstar are match minus target.",
            "delayed": "Lower absolute angular error is better at equal set size and delay. Mean cosine and sine summarize signed circular error.",
            "speeded": "4 alternatives, chance 1/4. Interpret accuracy with display duration (shorter is harder) and response time.",
            "quality": "Counts cover every selected attempt; absent statuses count as zero. Only valid trials enter performance summaries.",
            "limits": "Within-session trial order, raw stimuli and individual responses are omitted. These training data describe practice and cannot establish transfer.",
        },
        "selected_attempts": 0, "valid_trials": 0, "performance_groups": 0, "sessions": [],
    }
    report["excluded_sessions_by_mode"] = dict(conn.execute(
        """SELECT mode,COUNT(*) FROM sessions WHERE mode!='training'
           AND (? IS NULL OR local_date>=?) AND (? IS NULL OR local_date<=?) GROUP BY mode""",
        (since, since, until, until)))
    if include_levels:
        report["guide"]["levels"] = "[exact presented level, correct, valid n]; requested dE00 for discrimination, display ms for speeded."
    devices = {}
    for s in conn.execute("SELECT * FROM sessions WHERE mode='training' ORDER BY local_date,started_at,id"):
        day = s["local_date"]
        device = s["device_id"] if have_device else None
        if device and device not in devices:
            devices[device] = len(devices) + 1
        if (since and day < since) or (until and day > until):
            continue
        trials = conn.execute(
            """SELECT t.region_id,t.is_anchor,t.status,t.invalid_reason,t.requested_de00,t.achieved_de00,
                      t.quantization_gap,t.correct,t.rt_ms,t.controller_before,t.controller_after
               FROM trials t JOIN blocks b ON b.id=t.block_id WHERE t.session_id=? AND b.role='training'
               ORDER BY t.committed_at,t.rowid""", (s["id"],)).fetchall()
        disc, anchors = discrimination(trials, labels, include_levels)
        entry = {"date": day, "study_day": (date.fromisoformat(day) - start).days + 1 if start else None,
                 "session_status": s["status"], "device": devices.get(device),
                 "protocol_version": s["protocol_version"], "protocol_sha256": s["protocol_sha256"],
                 "quality": {"discrimination": qc(trials)}, "discrimination": disc, "anchors": anchors}
        task_rows = defaultdict(list)
        if have_tasks:
            for r in conn.execute(
                """SELECT t.task,t.status,t.invalid_reason,t.score,t.rt_ms FROM task_trials t
                   JOIN task_blocks b ON b.id=t.block_id WHERE t.session_id=?
                   AND b.role='training' AND b.phase='training' ORDER BY t.committed_at,t.rowid""", (s["id"],)):
                task_rows[r["task"]].append(r)
        for task, rows in task_rows.items():
            if task not in ("matching", "delayed", "speeded"):
                raise ValueError(f"unsupported training task: {task}")
            entry["quality"][task] = qc(rows)
            entry[task] = task_results(task, rows, include_levels)
        if "speeded" in task_rows:
            entry["speeded_block_estimates"] = []
            for block in conn.execute(
                """SELECT result FROM task_blocks WHERE session_id=? AND task='speeded'
                   AND phase='training' AND role='training' AND status='finished' ORDER BY seq""", (s["id"],)):
                result = json.loads(block["result"] or "{}")
                entry["speeded_block_estimates"].append({
                    k: result.get(k) for k in ("n_trials", "n_reversals", "duration_threshold_ms")})
        report["selected_attempts"] += len(trials) + sum(map(len, task_rows.values()))
        report["valid_trials"] += sum(q.get("valid", 0) for q in entry["quality"].values())
        report["performance_groups"] += len(disc) + bool(anchors["n"]) + sum(len(entry[t]) for t in task_rows)
        report["sessions"].append(entry)
    return report


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--db", type=Path, default=Path("experiment.db"))
    ap.add_argument("--out", type=Path, default=Path("exports/training-summary.json"))
    ap.add_argument("--since", type=date.fromisoformat, help="first local session date, inclusive")
    ap.add_argument("--until", type=date.fromisoformat, help="last local session date, inclusive")
    ap.add_argument("--levels", action="store_true", help="add exact success counts at each presented difficulty")
    args = ap.parse_args(argv)
    if args.since and args.until and args.since > args.until:
        ap.error("--since must be on or before --until")
    db, out = args.db.resolve(), args.out.resolve()
    if out.suffix.lower() != ".json" or db == out or (out.exists() and db.exists() and db.samefile(out)):
        ap.error("--out must be a JSON file distinct from the database")
    try:
        with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as conn:
            conn.row_factory = sqlite3.Row
            conn.execute("BEGIN")  # one consistent snapshot, including committed WAL data
            report = build_report(conn, since=args.since and args.since.isoformat(),
                                  until=args.until and args.until.isoformat(), include_levels=args.levels)
        data = json.dumps(report, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
        out.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=out.parent, delete=False) as tmp:
            temp_path = Path(tmp.name)
        try:
            temp_path.write_bytes((data + "\n").encode("utf-8"))
            os.replace(temp_path, out)
        finally:
            temp_path.unlink(missing_ok=True)
    except (OSError, sqlite3.Error, ValueError, KeyError) as exc:
        ap.exit(1, f"Could not export training summary: {exc}\n")
    print(f"{report['valid_trials']} valid trials from {report['selected_attempts']} attempts -> "
          f"{report['performance_groups']} performance groups in {len(report['sessions'])} sessions. Wrote {out}")


if __name__ == "__main__":
    main()
