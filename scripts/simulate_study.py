"""Run a whole simulated 28-day study into a separate database.

    python scripts/simulate_study.py --db sim.db [--seed 1] [--skip-days 0] [--no-unblind]

For checking the results page (``python -m ctrainer serve --db sim.db`` then
open /results) and the analysis before real data exist. Never point it at
``experiment.db``: it refuses an existing file.

The simulated observer answers 2IFC trials from a Weibull function whose
threshold scale differs by region. Trained regions improve with practice
(down to about 55% of their starting threshold over about 700 trials
per region, roughly the whole training period), holdouts improve a
little (transfer) and the other regions not at all. Matching error, memory
precision and search speed improve slowly with training days. The clock is
simulated; a run takes a few minutes.
"""

from __future__ import annotations

import argparse
import base64
import json
import math
import random
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ctrainer import dither, engine, store  # noqa: E402
from ctrainer.protocol import Protocol  # noqa: E402

P = Protocol.load()
NOMINAL = {"reference": 600, "blank_after_reference": 300, "interval_1": 500, "isi": 500, "interval_2": 500}
SECONDS = {"matching": 20, "delayed": 5, "speeded": 2}


class Clock:
    def __init__(self):
        self.t = datetime(2026, 1, 5, 9, 0, tzinfo=timezone.utc)

    def __call__(self):
        return self.t

    def advance(self, **kw):
        self.t += timedelta(**kw)


def _sha(b64):
    tile = np.frombuffer(base64.b64decode(b64), dtype=np.uint8).reshape(16, 16, 3)
    return dither.patch_sha256(dither.render_patch(tile))


class Observer:
    def __init__(self, conn, rng):
        self.rng = rng
        self.roles = engine.roles(conn)
        self.alpha0 = {rid: rng.uniform(1.2, 3.0) for rid in P.raw["regions"]}
        self.alpha0.update({rid: 2.0 for rid in P.raw["practice_regions"]})
        self.trained = {rid: 0 for rid in self.roles}
        self.day = 1

    def alpha(self, rid):
        role = self.roles.get(rid)
        progress = min(1.0, sum(self.trained.values()) / (4 * 700))
        if role == "training":
            return self.alpha0[rid] * (1 - 0.45 * min(1.0, self.trained[rid] / 700))
        if role == "holdout":
            return self.alpha0[rid] * (1 - 0.12 * progress)
        return self.alpha0[rid]

    def discrimination(self, conn, spec):
        t = conn.execute("SELECT * FROM trials WHERE id = ?", (spec["trial_id"],)).fetchone()
        a = self.alpha(t["region_id"])
        p = 0.5 + 0.48 * (1 - math.exp(-((t["requested_de00"] / a) ** 2.5)))
        session = conn.execute("SELECT mode FROM sessions WHERE id = ?", (t["session_id"],)).fetchone()
        if session["mode"] == "training" and not t["is_anchor"]:
            self.trained[t["region_id"]] = self.trained.get(t["region_id"], 0) + 1
        resp = t["deviant_interval"] if self.rng.random() < p else 3 - t["deviant_interval"]
        return {"response": resp, "rt_ms": 700.0, "durations_ms": dict(NOMINAL), "focus_lost": False,
                "capture": {"reference": _sha(spec["reference_tile_b64"]), "interval_1": _sha(spec["interval_1_tile_b64"]),
                            "interval_2": _sha(spec["interval_2_tile_b64"]), "alpha_ok": True}}

    def task(self, conn, spec):
        st = json.loads(conn.execute("SELECT stimulus FROM task_trials WHERE id = ?", (spec["trial_id"],)).fetchone()[0])
        skill = 1 - 0.35 * min(1.0, (self.day - 1) / 27)  # 1.0 on day 1, 0.65 on day 28
        rep = {"rt_ms": 900.0, "focus_lost": False, "durations_ms": {}}
        task = spec["task"]
        if task == "matching":
            spread = (8 if st["surround_rgb"] else 4) * skill
            rgb = [min(255, max(0, round(v + self.rng.gauss(0, spread)))) for v in st["target_rgb"]]
            cap = {"target": st["target_rgb"], "match": rgb}
            if st["surround_rgb"]:
                cap["surround"] = st["surround_rgb"]
            rep.update(response={"rgb": rgb}, capture=cap, rt_ms=15000.0)
        elif task == "delayed":
            sd = (8 + 7 * st["set_size"]) * skill * (1 + st["delay_ms"] / 8000)
            hue = st["hues"][st["target_index"]] + self.rng.gauss(0, sd)
            rep.update(response={"hue_deg": hue}, capture={f"item{i}": it["rgb"] for i, it in enumerate(st["items"])},
                       durations_ms={"target": spec["target_ms"], "delay": spec["delay_ms"]})
        else:
            thr = 160 * skill
            p = 0.25 + 0.73 * (1 - math.exp(-((st["duration_ms"] / thr) ** 2)))
            pos = st["odd_position"] if self.rng.random() < p else self.rng.choice(
                [i for i in (1, 2, 3, 4) if i != st["odd_position"]])
            rep.update(response={"position": pos}, capture={f"patch{i}": rgb for i, rgb in enumerate(st["patches"])},
                       durations_ms={"stimulus": spec["duration_ms"]}, rt_ms=600 + 400 * self.rng.random())
        return rep


def run_session(conn, clock, obs, sid):
    for _ in range(20000):
        spec = engine.next_trial(conn, P, sid)
        if spec["type"] == "done":
            return
        if spec["type"] == "pause":
            clock.advance(seconds=90)
            engine.resume_session(conn, P, sid)
            continue
        if spec["type"] == "task_trial":
            clock.advance(seconds=SECONDS[spec["task"]])
            engine.submit_response(conn, P, spec["trial_id"], obs.task(conn, spec))
        else:
            clock.advance(seconds=4)
            engine.submit_response(conn, P, spec["trial_id"], obs.discrimination(conn, spec))
    raise RuntimeError("session did not finish")


def simulate(db, seed: int = 1, days=None, unblind: bool = True, log=print):
    """Run the study day by day; ``days`` limits which study days have a session."""
    rng = random.Random(seed)
    clock = Clock()
    saved = engine._clock
    engine._clock = clock
    try:
        conn = store.connect(db, create=True)
        engine.create_assignment(conn, P)
        obs = Observer(conn, rng)
        for day in range(1, 29):
            obs.day = day
            if days is None or day in days:
                phase = engine.today_state(conn, P).get("phase")
                run_session(conn, clock, obs, engine.start_session(conn, P))
                log(f"day {day:2d}: {phase}")
            clock.advance(days=1)
            clock.t = clock.t.replace(hour=9, minute=0, second=0)
        if unblind:
            conn.execute("BEGIN IMMEDIATE")
            store.log_event(conn, "unblinded", None, source="simulate_study")
            conn.execute("COMMIT")
        return conn
    finally:
        engine._clock = saved


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--db", required=True)
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--skip-days", type=int, default=0, help="leave this many random training days out")
    ap.add_argument("--no-unblind", action="store_true", help="leave the measurements locked")
    args = ap.parse_args(argv)
    if Path(args.db).exists():
        sys.exit(f"refusing: {args.db} exists (the simulation writes a fresh database)")
    skipped = set(random.Random(args.seed + 1).sample(range(2, 28), args.skip_days)) - {14}
    simulate(args.db, args.seed, days=set(range(1, 29)) - skipped, unblind=not args.no_unblind,
             log=lambda m: print(m, flush=True))
    print(f"wrote {args.db}" + ("" if args.no_unblind else " (unblinded)"))


if __name__ == "__main__":
    main()
