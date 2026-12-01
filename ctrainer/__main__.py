"""Researcher command line.

    python -m ctrainer serve   [--db experiment.db] [--port 8010]
    python -m ctrainer assign  [--db experiment.db]      create the frozen assignment once
    python -m ctrainer verify  [--db experiment.db]      re-derive the assignment and check integrity
    python -m ctrainer status  [--db experiment.db]      sessions, plan progress, flags (blind)
    python -m ctrainer export  [--db experiment.db] --out trials.csv
    python -m ctrainer unblind [--db experiment.db] --confirm   print roles (logged)

Nothing except ``unblind`` prints which regions are trained or held out.
"""

from __future__ import annotations

import argparse
from pathlib import Path
import csv
import json
import sys

from ctrainer import engine, store
from ctrainer.protocol import Protocol


def cmd_serve(args) -> None:
    import uvicorn

    from ctrainer.api import create_app

    app = create_app(db_path=args.db)
    print(f"Open http://127.0.0.1:{args.port}/  (database: {args.db})")
    uvicorn.run(app, host="127.0.0.1", port=args.port, log_level="warning")


def cmd_assign(args) -> None:
    conn = store.connect(args.db, create=True)
    out = engine.create_assignment(conn, Protocol.load())
    print("Assignment created and frozen. Roles are not shown (blinding).")
    print(f"assignment sha256: {out['assignment_sha256']}")
    print(f"seed sha256:       {out['seed_sha256']}")
    print("Keep a copy of the database file; the seed lives only there.")


def cmd_verify(args) -> None:
    conn = store.connect(args.db)
    p = Protocol.load()
    v = engine.verify_assignment(conn, p)
    print(f"assignment: {'OK' if v['ok'] else 'FAILED'} ({v.get('reason') or v['assignment_sha256'][:16]})")
    bad = conn.execute("SELECT COUNT(*) FROM trials WHERE quantization_gap > ?", (p.raw["quantization_gap_max_de00"],)).fetchone()[0]
    print(f"trials over the quantization limit: {bad}")
    other = conn.execute("SELECT COUNT(*) FROM sessions WHERE protocol_sha256 != ?", (p.sha256,)).fetchone()[0]
    print(f"sessions run under another protocol version: {other}")
    orphan = conn.execute("SELECT COUNT(*) FROM trials t LEFT JOIN blocks b ON b.id = t.block_id WHERE b.id IS NULL").fetchone()[0]
    print(f"trials without a block: {orphan}")
    print(f"integrity_check: {conn.execute('PRAGMA integrity_check').fetchone()[0]}")
    if not v["ok"] or bad or orphan:
        sys.exit(1)


def cmd_unblind(args) -> None:
    if not args.confirm:
        sys.exit("Refusing: add --confirm. This reveals training and holdout roles and is logged.")
    conn = store.connect(args.db)
    a = engine.get_assignment(conn)
    if a is None:
        sys.exit("no assignment")
    conn.execute("BEGIN IMMEDIATE")
    store.log_event(conn, "unblinded", None)
    conn.execute("COMMIT")
    for pair in json.loads(a["assignment_json"])["pairs"]:
        print(f"{pair['axis']:<10} holdout {pair['holdout']}  matched training {pair['training']}")


def cmd_status(args) -> None:
    conn = store.connect(args.db)
    p = Protocol.load()
    print(f"database: {args.db}")
    print(f"protocol: {p.raw['version']}  sha256 {p.sha256[:12]}")
    a = engine.get_assignment(conn)
    if a is not None:
        print(f"assignment: frozen {a['created_at'][:19]}, start date {a['start_local_date'] or 'not started'}")
        for r in conn.execute("SELECT phase, SUM(status='done') d, COUNT(*) n FROM plan_items GROUP BY phase ORDER BY phase"):
            print(f"   {r['phase']:<13} {r['d']}/{r['n']} staircases done")
        missed = [r[0] for r in conn.execute("SELECT local_date FROM missed_days ORDER BY local_date")]
        print(f"   missed days: {', '.join(missed) if missed else 'none'}")
    flag = p.raw["display"]["background_closeness_flag_de00"]
    near = conn.execute("SELECT COUNT(*) FROM trials WHERE bg_min_de00 < ?", (flag,)).fetchone()[0]
    print(f"trials with a patch within {flag} dE00 of the background: {near}")
    for s in conn.execute("SELECT * FROM sessions ORDER BY started_at"):
        n = conn.execute(
            "SELECT status, COUNT(*) c FROM trials WHERE session_id = ? GROUP BY status", (s["id"],)
        ).fetchall()
        counts = ", ".join(f"{r['status']}={r['c']}" for r in n) or "no trials"
        same = "" if s["protocol_sha256"] == p.sha256 else "  [different protocol version]"
        print(f"\n{s['started_at'][:19]}  {s['mode']:<9} {s['status']:<11} {counts}{same}")
        for b in conn.execute("SELECT * FROM blocks WHERE session_id = ? ORDER BY seq", (s["id"],)):
            res = json.loads(b["result"]) if b["result"] else None
            if b["role"] == "training":
                print(f"   block {b['seq']}: training staircase {b['status']}")
                continue
            if res:
                thr = "-" if res["threshold"] is None else f"{res['threshold']:.3f} dE00"
                label = b["region_id"] if s["mode"] == "practice" else "---"  # region hidden: repeat counts would reveal roles
                print(f"   block {b['seq']}: {label:<3} {b['status']:<8} {res['status']:<22} threshold {thr}"
                      + (f"  95% CI {res['ci95'][0]:.2f}-{res['ci95'][1]:.2f}" if res.get("ci95") else "")
                      + f"  ({res['n_valid']} valid, {res.get('method', 'staircase')})")
            else:
                print(f"   block {b['seq']}: {b['status']}")
        for b in conn.execute("SELECT * FROM task_blocks WHERE session_id = ? ORDER BY seq", (s["id"],)):
            n_valid = conn.execute("SELECT COUNT(*) FROM task_trials WHERE block_id = ? AND status = 'valid'",
                                   (b["id"],)).fetchone()[0]
            res = json.dumps(json.loads(b["result"]), separators=(",", ":")) if b["result"] else ""
            print(f"   task {b['task']:<9} {b['role']:<8} {b['status']:<8} {n_valid}/{b['n_trials']} valid  {res}")
        inv = conn.execute(
            "SELECT invalid_reason, COUNT(*) c FROM task_trials WHERE session_id = ? AND status = 'invalid'"
            " GROUP BY invalid_reason UNION ALL "
            "SELECT invalid_reason, COUNT(*) c FROM trials WHERE session_id = ? AND status = 'invalid'"
            " GROUP BY invalid_reason", (s["id"], s["id"])
        ).fetchall()
        for r in inv:
            print(f"   invalid: {r['invalid_reason']} x{r['c']}")
        gap = conn.execute(
            "SELECT MAX(quantization_gap) FROM trials WHERE session_id = ?", (s["id"],)
        ).fetchone()[0]
        if gap is not None:
            print(f"   max quantization gap: {gap:.5f} dE00")


def cmd_export(args) -> None:
    conn = store.connect(args.db)
    rows = conn.execute(
        "SELECT t.*, s.mode, s.protocol_sha256, b.seq AS block_seq FROM trials t"
        " JOIN sessions s ON s.id = t.session_id JOIN blocks b ON b.id = t.block_id"
        " ORDER BY s.started_at, b.seq, t.seq"
    ).fetchall()
    if not rows:
        print("no trials", file=sys.stderr)
        return
    hidden = {"region_id", "reference_lab", "deviant_target_lab", "reference_achieved_lab", "deviant_achieved_lab"}
    if args.include_regions:
        conn.execute("BEGIN IMMEDIATE")
        store.log_event(conn, "export_with_regions", None)
        conn.execute("COMMIT")
        hidden = set()
    with open(args.out, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        keys = list(rows[0].keys())
        w.writerow(keys)
        for r in rows:
            w.writerow(["" if (k in hidden and r["mode"] != "practice") else r[k] for k in keys])
    note = "" if args.include_regions else " (region columns blanked for registered trials; --include-regions to unblind)"
    print(f"wrote {len(rows)} trials to {args.out}{note}")
    _export_tasks(conn, args)


# Score keys that carry no colour identity. Colours are blanked by default:
# across many trials the colours a task never shows would outline the holdouts.
_TASK_SAFE_KEYS = {"error_de00", "d_lstar", "d_cstar", "d_hue_deg", "context", "error_deg", "set_size",
                   "delay_ms", "correct", "duration_ms", "rt_ms", "axis", "achieved_de00", "picker"}


def _export_tasks(conn, args) -> None:
    rows = conn.execute(
        "SELECT t.id, t.session_id, s.mode, s.protocol_sha256, b.phase, b.role, t.task, b.seq AS block_seq, t.seq,"
        " t.created_at, t.committed_at, t.status, t.invalid_reason, t.rt_ms, t.score, t.stimulus, t.response,"
        " t.controller_before, t.client_report FROM task_trials t JOIN task_blocks b ON b.id = t.block_id"
        " JOIN sessions s ON s.id = t.session_id ORDER BY s.started_at, b.seq, t.seq"
    ).fetchall()
    if not rows:
        return
    out = Path(args.out)
    path = out.with_name(out.stem + "_tasks" + out.suffix)
    with open(path, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        keys = list(rows[0].keys())
        w.writerow(keys)
        for r in rows:
            vals = dict(r)
            if not args.include_regions and r["mode"] != "practice":
                score = json.loads(r["score"] or "{}")
                vals["score"] = json.dumps({k: v for k, v in score.items() if k in _TASK_SAFE_KEYS})
                vals["stimulus"] = vals["response"] = ""
            w.writerow([vals[k] for k in keys])
    print(f"wrote {len(rows)} task trials to {path}")


def cmd_sync(args) -> None:
    from ctrainer import sync
    conn = store.connect(args.db, create=args.folder is not None)
    if args.folder is not None or args.name is not None:
        conn.execute("BEGIN IMMEDIATE")
        sync.configure(conn, folder=args.folder, label=args.name)
        conn.execute("COMMIT")
    for r in sync.import_folder(conn):
        print(("merged " if r.get("ok") else "REFUSED ") + f"{r['file']}: {r.get('added') or r.get('error')}")
    path = sync.write_snapshot(conn)
    st = sync.status(conn)
    print(f"this device: {st['device']} ({st['device_id']}), folder: {st['folder'] or 'not set'}")
    if path:
        print(f"wrote {path}")
    for d in st["devices"]:
        print(f"   {d['device']:<20} {d['sessions']} sessions, last {d['last_session_date']}")


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(prog="ctrainer")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("serve"); s.add_argument("--db", default="experiment.db"); s.add_argument("--port", type=int, default=8010)
    s.set_defaults(fn=cmd_serve)
    for name, fn in (("assign", cmd_assign), ("verify", cmd_verify)):
        s = sub.add_parser(name); s.add_argument("--db", default="experiment.db"); s.set_defaults(fn=fn)
    s = sub.add_parser("unblind"); s.add_argument("--db", default="experiment.db"); s.add_argument("--confirm", action="store_true")
    s.set_defaults(fn=cmd_unblind)
    s = sub.add_parser("status"); s.add_argument("--db", default="experiment.db"); s.set_defaults(fn=cmd_status)
    s = sub.add_parser("sync", help="merge other devices' files from the sync folder and write this device's")
    s.add_argument("--db", default="experiment.db"); s.add_argument("--folder"); s.add_argument("--name")
    s.set_defaults(fn=cmd_sync)
    s = sub.add_parser("export"); s.add_argument("--db", default="experiment.db"); s.add_argument("--out", required=True)
    s.add_argument("--include-regions", action="store_true")
    s.set_defaults(fn=cmd_export)
    args = ap.parse_args(argv)
    args.fn(args)


if __name__ == "__main__":
    main()
