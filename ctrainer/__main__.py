"""Researcher command line.

    python -m ctrainer serve  [--db practice.db] [--port 8010]
    python -m ctrainer status [--db practice.db]
    python -m ctrainer export [--db practice.db] --out trials.csv
"""

from __future__ import annotations

import argparse
import csv
import json
import sys

from ctrainer import store
from ctrainer.protocol import Protocol


def cmd_serve(args) -> None:
    import uvicorn

    from ctrainer.api import create_app

    app = create_app(db_path=args.db)
    print(f"Open http://127.0.0.1:{args.port}/  (database: {args.db})")
    uvicorn.run(app, host="127.0.0.1", port=args.port, log_level="warning")


def cmd_status(args) -> None:
    conn = store.connect(args.db)
    p = Protocol.load()
    print(f"database: {args.db}")
    print(f"protocol: {p.raw['version']}  sha256 {p.sha256[:12]}")
    for s in conn.execute("SELECT * FROM sessions ORDER BY started_at"):
        n = conn.execute(
            "SELECT status, COUNT(*) c FROM trials WHERE session_id = ? GROUP BY status", (s["id"],)
        ).fetchall()
        counts = ", ".join(f"{r['status']}={r['c']}" for r in n) or "no trials"
        same = "" if s["protocol_sha256"] == p.sha256 else "  [different protocol version]"
        print(f"\n{s['started_at'][:19]}  {s['mode']:<9} {s['status']:<11} {counts}{same}")
        for b in conn.execute("SELECT * FROM blocks WHERE session_id = ? ORDER BY seq", (s["id"],)):
            res = json.loads(b["result"]) if b["result"] else None
            if res:
                thr = "-" if res["threshold"] is None else f"{res['threshold']:.3f} dE00"
                print(f"   block {b['seq']}: {b['region_id']:<3} {b['status']:<8} {res['status']:<22} threshold {thr}"
                      f"  ({res['n_valid']} valid, {res['n_reversals']} reversals)")
            else:
                print(f"   block {b['seq']}: {b['region_id']:<3} {b['status']}")
        inv = conn.execute(
            "SELECT invalid_reason, COUNT(*) c FROM trials WHERE session_id = ? AND status = 'invalid'"
            " GROUP BY invalid_reason", (s["id"],)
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
    with open(args.out, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(rows[0].keys())
        for r in rows:
            w.writerow(list(r))
    print(f"wrote {len(rows)} trials to {args.out}")


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(prog="ctrainer")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("serve"); s.add_argument("--db", default="practice.db"); s.add_argument("--port", type=int, default=8010)
    s.set_defaults(fn=cmd_serve)
    s = sub.add_parser("status"); s.add_argument("--db", default="practice.db"); s.set_defaults(fn=cmd_status)
    s = sub.add_parser("export"); s.add_argument("--db", default="practice.db"); s.add_argument("--out", required=True)
    s.set_defaults(fn=cmd_export)
    args = ap.parse_args(argv)
    args.fn(args)


if __name__ == "__main__":
    main()
