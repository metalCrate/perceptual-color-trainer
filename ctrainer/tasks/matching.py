"""Colour matching by adjustment, isolated (neutral surround) or on a coloured surround.

The target sits in the centre of a surround square on the left; the
participant adjusts a patch on the neutral background on the right, either
with L*, C*, h sliders or with a hue ring and saturation/value triangle (a
per-device preference; the response records which, as ``picker``). Error = CIEDE2000 between the drawn target and the drawn match.
Contexts alternate in a balanced, shuffled order. No adaptive rule: the
instrument stays fixed so errors are comparable across days.
"""

from __future__ import annotations

import math

from ctrainer.color import delta_e00
from ctrainer.protocol import lch_to_lab
from ctrainer.tasks import TaskContext, common_reasons, grade, lab_of, rgb_of

NAME = "matching"
# Response controls. Old responses carry no "picker" key and used the sliders.
PICKERS = ("sliders", "wheel")


def _cfg(protocol):
    return protocol.raw["tasks"][NAME]


def n_trials(protocol, role) -> int:
    return int(_cfg(protocol)[role]["trials"])


def make_trial(ctx: TaskContext):
    cfg = _cfg(ctx.protocol)
    target = ctx.rng.choice(ctx.pool())
    target_rgb = rgb_of(target)
    context = ctx.balanced(["isolated", "surround"])
    surrounds = [lch_to_lab(*s) for s in cfg["surrounds_lch"]]
    surrounds = [s for s in surrounds if ctx.safe(s)]
    if context == "surround" and surrounds:
        surround_rgb = rgb_of(ctx.rng.choice(surrounds))
    else:
        context = "isolated"
        surround_rgb = None
    start_h = ctx.rng.uniform(0, 360)
    stimulus = {
        "target_lab": list(lab_of(target_rgb)),
        "target_rgb": target_rgb,
        "context": context,
        "surround_rgb": surround_rgb,
        "start_lch": [cfg["start_lch"]["lstar"], cfg["start_lch"]["cstar"], round(start_h, 1)],
    }
    client = {
        "target_rgb": target_rgb,
        "surround_rgb": surround_rgb,
        "start_lch": stimulus["start_lch"],
        "patch_px": cfg["patch_px"],
        "surround_px": cfg["surround_px"],
        "timeout_ms": cfg["timeout_ms"],
        "feedback_ms": cfg["feedback_ms"],
    }
    return stimulus, client


# Colour-coded feedback bands, dE00: below the first is "good", above the
# second is "bad", in between "ok". Presentation only; nothing is analysed by it.
FEEDBACK_DE00 = (3.0, 6.0)


def score(ctx: TaskContext, stimulus: dict, report: dict):
    cfg = _cfg(ctx.protocol)
    expected = {"target": stimulus["target_rgb"]}
    if stimulus["surround_rgb"]:
        expected["surround"] = stimulus["surround_rgb"]
    reasons = common_reasons(ctx.protocol, cfg, report, expected)
    resp = report.get("response") or {}
    rgb = resp.get("rgb") if isinstance(resp, dict) else None
    if not reasons and (not isinstance(rgb, list) or len(rgb) != 3 or not all(isinstance(v, int) and 0 <= v <= 255 for v in rgb)):
        reasons.append("bad_response")
    if reasons:
        return reasons, {}, None
    if list((report.get("capture") or {}).get("match") or []) != rgb:
        return ["capture_mismatch"], {}, None
    picker = resp.get("picker", "sliders")
    if picker not in PICKERS:
        return ["bad_response"], {}, None
    t = stimulus["target_lab"]
    m = lab_of(rgb)
    tc, mc = math.hypot(t[1], t[2]), math.hypot(m[1], m[2])
    dh = (math.degrees(math.atan2(m[2], m[1]) - math.atan2(t[2], t[1])) + 180) % 360 - 180
    s = {"error_de00": delta_e00(t, m), "match_lab": list(m), "match_rgb": rgb,
         "d_lstar": m[0] - t[0], "d_cstar": mc - tc, "d_hue_deg": dh, "context": stimulus["context"],
         "picker": picker}
    return [], s, {"error_de00": round(s["error_de00"], 1), "target_rgb": stimulus["target_rgb"],
                   "grade": grade(s["error_de00"], *FEEDBACK_DE00)}


def summarize(protocol, role, trials) -> dict:
    out = {}
    for context in ("isolated", "surround"):
        errs = sorted(s["error_de00"] for _, s in trials if s.get("context") == context)
        if errs:
            out[context] = {"n": len(errs), "median_de00": errs[len(errs) // 2], "mean_de00": sum(errs) / len(errs)}
    return out
