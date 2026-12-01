"""Speeded odd-one-out: four patches flash briefly, one differs by a fixed dE00.

The display time adapts with a 2-down/1-up rule on duration (70.7% correct
in this 4-alternative task). A neutral mask follows, then the participant
presses 1 to 4 (top-left, top-right, bottom-left, bottom-right) or clicks
the place. Until the first reversal the duration moves in larger steps, so
the track reaches the threshold region within a few trials. The estimate is
the geometric mean of the durations at the last six reversals, after
discarding the first two (at least 8 reversals). A measurement runs until it
has an estimate and its minimum number of trials, or reaches its maximum.
"""

from __future__ import annotations

import math

from ctrainer.color import delta_e00
from ctrainer.deviant import OutOfGamutError, solve_foil
from ctrainer.tasks import TaskContext, common_reasons, lab_of, rgb_of

NAME = "speeded"
AXES = ("hue", "lightness", "chroma")


def _cfg(protocol):
    return protocol.raw["tasks"][NAME]


def n_trials(protocol, role) -> int:
    """Upper bound of trials in a block (a measurement may end earlier, see block_done)."""
    c = _cfg(protocol)[role]
    return int(c.get("max_trials", c["trials"]))


def duration_track(protocol, history) -> dict:
    """Replay the 2-down/1-up duration rule over past valid trials.

    Trials that store their unrounded track value (``track_ms``) resynchronise
    the replay, so a change of step rule never alters what comes next.
    Fast steps apply only before the first reversal and only to such trials;
    older trials replay with the steps they were run with.
    """
    d = _cfg(protocol)["duration"]
    dur = float(d["start_ms"])
    run, last_dir, reversals = 0, 0, []
    for st, s in history:
        if st.get("track_ms") is not None:
            dur = float(st["track_ms"])
        direction = 0
        if s["correct"]:
            run += 1
            if run >= 2:
                direction, run = -1, 0
        else:
            direction, run = 1, 0
        if direction:
            if last_dir and direction != last_dir:
                reversals.append(s["duration_ms"])
            last_dir = direction
            fast = not reversals and st.get("track_ms") is not None and "fast_down" in d
            down, up = (d["fast_down"], d["fast_up"]) if fast else (d["down"], d["up"])
            dur = dur * (down if direction < 0 else up)
            dur = min(max(dur, d["min_ms"]), d["max_ms"])
    return {"duration_ms": dur, "reversals": reversals}


def threshold(protocol, reversals) -> float | None:
    d = _cfg(protocol)["duration"]
    skip, use = int(d.get("discard_reversals", 0)), int(d.get("estimate_reversals", 6))
    if len(reversals) < skip + use:
        return None
    rev = reversals[-use:]
    return math.exp(sum(math.log(r) for r in rev) / len(rev))


def block_done(protocol, role, history) -> bool:
    """A measurement ends early once it has an estimate and its minimum trials."""
    if role != "measure":
        return False
    tr = duration_track(protocol, history)
    return len(history) >= int(_cfg(protocol)["measure"]["trials"]) and threshold(protocol, tr["reversals"]) is not None


def measurement_complete(protocol, result) -> bool:
    """False for a measurement that ended without an estimate before its maximum: it continues."""
    if not result or result.get("duration_threshold_ms") is not None:
        return True
    n = result.get("n_trials")
    return n is not None and n >= n_trials(protocol, "measure")


def make_trial(ctx: TaskContext):
    cfg = _cfg(ctx.protocol)
    frame_ms = 1000 / 60
    track = duration_track(ctx.protocol, ctx.history)["duration_ms"]
    dur = max(1, round(track / frame_ms)) * frame_ms  # whole frames at 60 Hz
    pool = ctx.pool()
    for _ in range(200):
        base = ctx.rng.choice(pool)
        axis = ctx.rng.choice(AXES)
        sign = ctx.rng.choice((1, -1))
        if axis == "hue" and math.hypot(base[1], base[2]) < 5:
            continue
        try:
            odd = solve_foil(base, axis, sign, float(cfg["odd_de00"]))
        except (OutOfGamutError, ValueError):
            continue
        if ctx.safe(odd):
            break
    else:
        raise RuntimeError("could not build a speeded trial")
    base_rgb, odd_rgb = rgb_of(base), rgb_of(odd)
    odd_pos = ctx.rng.randrange(4)
    patches = [odd_rgb if i == odd_pos else base_rgb for i in range(4)]
    stimulus = {"patches": patches, "odd_position": odd_pos + 1, "axis": axis, "sign": sign,
                "duration_ms": round(dur, 3), "track_ms": round(track, 3),
                "achieved_de00": delta_e00(lab_of(base_rgb), lab_of(odd_rgb))}
    client = {"patches": patches, "duration_ms": round(dur, 3), "mask_ms": cfg["mask_ms"],
              "patch_px": cfg["patch_px"], "timeout_ms": cfg["timeout_ms"], "feedback_ms": cfg["feedback_ms"]}
    return stimulus, client


def score(ctx: TaskContext, stimulus: dict, report: dict):
    cfg = _cfg(ctx.protocol)
    expected = {f"patch{i}": rgb for i, rgb in enumerate(stimulus["patches"])}
    reasons = common_reasons(ctx.protocol, cfg, report, expected)
    tol = ctx.protocol.raw["timing_tolerance_ms"]
    shown = (report.get("durations_ms") or {}).get("stimulus")
    if shown is None or abs(float(shown) - stimulus["duration_ms"]) > tol:
        reasons.append("timing")
    resp = report.get("response")
    pos = resp.get("position") if isinstance(resp, dict) else None
    if not reasons and pos not in (1, 2, 3, 4):
        reasons.append("bad_response")
    if reasons:
        return reasons, {}, None
    correct = pos == stimulus["odd_position"]
    s = {"correct": correct, "duration_ms": stimulus["duration_ms"], "rt_ms": report.get("rt_ms"),
         "axis": stimulus["axis"], "achieved_de00": stimulus["achieved_de00"]}
    return [], s, {"correct": correct, "odd_position": stimulus["odd_position"]}


def summarize(protocol, role, trials) -> dict:
    tr = duration_track(protocol, trials)
    acc = sum(1 for _, s in trials if s["correct"]) / len(trials) if trials else None
    rts = sorted(s["rt_ms"] for _, s in trials if s["correct"] and s["rt_ms"] is not None)
    return {
        "duration_threshold_ms": threshold(protocol, tr["reversals"]),
        "n_reversals": len(tr["reversals"]),
        "n_trials": len(trials),
        "accuracy": acc,
        "median_rt_correct_ms": rts[len(rts) // 2] if rts else None,
    }
