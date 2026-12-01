"""Delayed estimation of hue (colour working memory; Zhang & Luck, 2008).

1 to 4 patches appear for 500 ms at positions on a ring, a blank delay
follows, then one position is cued and the participant clicks the remembered
hue on a colour wheel (L*, C* fixed; wheel rotated randomly each trial).
Error = signed hue difference in degrees. Measurement mixes set sizes 1 and
3 at a fixed 1,000 ms delay. Training adapts set size and delay on separate
steps (see protocol); the history used for that is the previous valid
training trials, so the rule is rebuilt from the log.
"""

from __future__ import annotations

from ctrainer.color import delta_e00
from ctrainer.protocol import lch_to_lab
from ctrainer.tasks import TaskContext, common_reasons, grade, lab_of, rgb_of

NAME = "delayed"
POSITIONS = 4


def _cfg(protocol):
    return protocol.raw["tasks"][NAME]


def n_trials(protocol, role) -> int:
    return int(_cfg(protocol)[role]["trials"])


def _wheel_rgb(cfg, hue: float) -> list[int]:
    l, c = cfg["wheel_lch"]
    return rgb_of(lch_to_lab(l, c, hue % 360))


def training_level(protocol, history) -> dict:
    """Set size and delay for the next training trial, from past valid trials."""
    cfg = _cfg(protocol)
    t = cfg["training"]
    size = int(t["start_set_size"])
    steps = list(t["delay_steps_ms"])
    d_i = steps.index(int(t["start_delay_ms"]))
    window = int(t["window"])
    errs = [abs(s["error_deg"]) for _, s in history]
    adapt_size = True
    for w in range(len(errs) // window):
        mean = sum(errs[w * window:(w + 1) * window]) / window
        step = -1 if mean > t["bad_error_deg"] else (1 if mean < t["good_error_deg"] else 0)
        if adapt_size:
            size = min(max(size + step, t["set_size_range"][0]), t["set_size_range"][1])
        else:
            d_i = min(max(d_i + step, 0), len(steps) - 1)
        adapt_size = not adapt_size
    return {"set_size": size, "delay_ms": steps[d_i]}


def make_trial(ctx: TaskContext):
    cfg = _cfg(ctx.protocol)
    if ctx.role == "measure":
        set_size = int(ctx.balanced(cfg["measure"]["set_sizes"]))
        delay = int(cfg["measure"]["delay_ms"])
    else:
        lv = training_level(ctx.protocol, ctx.history)
        set_size, delay = lv["set_size"], lv["delay_ms"]
    l, c = cfg["wheel_lch"]
    hues: list[float] = []
    tries = 0
    while len(hues) < set_size:
        tries += 1
        h = ctx.rng.uniform(0, 360)
        sep = min((abs((h - o + 180) % 360 - 180) for o in hues), default=360)
        if sep >= cfg["min_hue_separation_deg"] and ctx.safe(lch_to_lab(l, c, h)):
            hues.append(round(h, 2))
        if tries > 10000:
            raise RuntimeError("could not place delayed-estimation colours")
    positions = ctx.rng.sample(range(POSITIONS), set_size)
    target = ctx.rng.randrange(set_size)
    items = [{"position": p, "rgb": _wheel_rgb(cfg, h)} for p, h in zip(positions, hues)]
    rotation = round(ctx.rng.uniform(0, 360), 2)
    stimulus = {"hues": hues, "items": items, "target_index": target, "set_size": set_size,
                "delay_ms": delay, "wheel_rotation_deg": rotation}
    client = {"items": items, "cue_position": positions[target], "target_ms": cfg["target_ms"],
              "delay_ms": delay, "wheel_lch": cfg["wheel_lch"], "wheel_rotation_deg": rotation,
              "positions": POSITIONS, "patch_px": cfg["patch_px"], "timeout_ms": cfg["timeout_ms"],
              "feedback_ms": cfg["feedback_ms"]}
    return stimulus, client


def score(ctx: TaskContext, stimulus: dict, report: dict):
    cfg = _cfg(ctx.protocol)
    expected = {f"item{i}": it["rgb"] for i, it in enumerate(stimulus["items"])}
    reasons = common_reasons(ctx.protocol, cfg, report, expected)
    durations = report.get("durations_ms") or {}
    tol = ctx.protocol.raw["timing_tolerance_ms"]
    for key, want in (("target", cfg["target_ms"]), ("delay", stimulus["delay_ms"])):
        if durations.get(key) is None or abs(float(durations[key]) - want) > tol:
            reasons.append("timing")
            break
    resp = report.get("response")
    hue = resp.get("hue_deg") if isinstance(resp, dict) else None
    if not reasons and not isinstance(hue, (int, float)):
        reasons.append("bad_response")
    if reasons:
        return reasons, {}, None
    target_hue = stimulus["hues"][stimulus["target_index"]]
    err = (float(hue) - target_hue + 180) % 360 - 180
    l, c = cfg["wheel_lch"]
    s = {"error_deg": err, "response_hue": float(hue) % 360, "target_hue": target_hue,
         "set_size": stimulus["set_size"], "delay_ms": stimulus["delay_ms"],
         "error_de00": delta_e00(lch_to_lab(l, c, target_hue), lch_to_lab(l, c, float(hue)))}
    t = cfg["training"]
    return [], s, {"error_deg": round(err), "target_hue": target_hue,
                   "grade": grade(abs(err), t["good_error_deg"], t["bad_error_deg"])}


def summarize(protocol, role, trials) -> dict:
    out = {}
    for n in sorted({s["set_size"] for _, s in trials}):
        errs = [abs(s["error_deg"]) for _, s in trials if s["set_size"] == n]
        out[f"set_size_{n}"] = {"n": len(errs), "mean_abs_error_deg": sum(errs) / len(errs)}
    return out
