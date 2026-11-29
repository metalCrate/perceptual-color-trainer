"""Simulated browser for the secondary tasks (tests only)."""

import json

SECONDS = {"matching": 20, "delayed": 5, "speeded": 2}


def stimulus(conn, trial_id):
    row = conn.execute("SELECT stimulus FROM task_trials WHERE id = ?", (trial_id,)).fetchone()
    return json.loads(row["stimulus"])


def task_report(conn, spec, rng, overrides=None):
    st = stimulus(conn, spec["trial_id"])
    task = spec["task"]
    rep = {"rt_ms": 900.0, "focus_lost": False, "durations_ms": {}}
    if task == "matching":
        rgb = [min(255, max(0, v + rng.randint(-4, 4))) for v in st["target_rgb"]]
        cap = {"target": st["target_rgb"], "match": rgb}
        if st["surround_rgb"]:
            cap["surround"] = st["surround_rgb"]
        rep.update(response={"rgb": rgb}, capture=cap, rt_ms=15000.0)
    elif task == "delayed":
        hue = st["hues"][st["target_index"]] + rng.gauss(0, 10 + 8 * st["set_size"])
        rep.update(response={"hue_deg": hue},
                   capture={f"item{i}": it["rgb"] for i, it in enumerate(st["items"])},
                   durations_ms={"target": spec["target_ms"], "delay": spec["delay_ms"]})
    elif task == "speeded":
        p = 0.25 + 0.7 * min(1.0, st["duration_ms"] / 300)
        pos = st["odd_position"] if rng.random() < p else rng.choice([i for i in (1, 2, 3, 4) if i != st["odd_position"]])
        rep.update(response={"position": pos},
                   capture={f"patch{i}": rgb for i, rgb in enumerate(st["patches"])},
                   durations_ms={"stimulus": spec["duration_ms"]})
    rep.update(overrides or {})
    return rep
