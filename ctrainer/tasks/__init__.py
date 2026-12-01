"""Secondary tasks sharing one engine (matching, delayed estimation, speeded search).

Each task module provides:

    NAME
    n_trials(protocol, role) -> int
    make_trial(ctx) -> (stimulus, client)   stimulus stays server-side
    score(ctx, stimulus, report) -> (reasons, score, feedback)
    summarize(protocol, role, trials) -> dict

``ctx`` is a TaskContext with the protocol, the role ('measure' or
'training'), a seeded RNG, the holdout-safe colour pool and the history of
valid trials used by the task's adaptive rule.

Colours are plain 8-bit sRGB. The achieved colour is the Lab of the exact
RGB that is drawn, and the page reports what it read back from the canvas.
"""

from __future__ import annotations

import random
from dataclasses import dataclass, field

from ctrainer.color import delta_e00, is_in_gamut, lab_to_srgb8, srgb8_to_lab
from ctrainer.protocol import Protocol, lch_to_lab


@dataclass
class TaskContext:
    protocol: Protocol
    role: str
    rng: random.Random
    holdout_labs: list[tuple[float, float, float]]
    history: list[tuple[dict, dict]] = field(default_factory=list)  # (stimulus, score) of valid trials
    index: int = 0          # 0-based trial index within the block
    block_seed: str = ""    # fixed per block, for balanced orders
    n_trials: int = 0

    def balanced(self, values: list) -> object:
        """Value for this trial from a shuffled, balanced sequence over the block."""
        seq = [values[i % len(values)] for i in range(max(self.n_trials, len(values)))]
        random.Random(f"{self.block_seed}:balanced").shuffle(seq)
        return seq[self.index % len(seq)]

    def safe(self, lab) -> bool:
        """Far enough from every holdout region (blind, server-side)."""
        limit = self.protocol.raw["tasks"]["holdout_exclusion_de00"]
        return all(delta_e00(lab, h) >= limit for h in self.holdout_labs)

    def pool(self) -> list[tuple[float, float, float]]:
        p = self.protocol.raw["tasks"]["pool"]
        out = []
        for l in p["lstar"]:
            for c in p["cstar"]:
                for h in range(0, 360, int(p["hue_step_deg"])):
                    lab = lch_to_lab(l, c, h)
                    if is_in_gamut(lab) and self.safe(lab):
                        out.append(lab)
        return out


def rgb_of(lab) -> list[int]:
    rgb = lab_to_srgb8(lab)
    if rgb is None:
        raise ValueError(f"out of gamut: {lab}")
    return list(rgb)


def lab_of(rgb) -> tuple[float, float, float]:
    return srgb8_to_lab(tuple(int(v) for v in rgb))


def common_reasons(protocol: Protocol, task_cfg: dict, report: dict, expected_capture: dict) -> list[str]:
    reasons = []
    rt = report.get("rt_ms")
    if report.get("response") is None or rt is None or not (0 <= float(rt) <= task_cfg["timeout_ms"]):
        reasons.append("timeout")
    if report.get("focus_lost"):
        reasons.append("focus_lost")
    cap = report.get("capture") or {}
    for key, rgb in expected_capture.items():
        if list(cap.get(key) or []) != list(rgb):
            reasons.append("capture_mismatch")
            break
    return reasons


def registry():
    from ctrainer.tasks import delayed, matching, speeded

    return {m.NAME: m for m in (matching, delayed, speeded)}


def grade(error: float, good: float, bad: float) -> str:
    """Feedback band for a graded error: "good" below good, "bad" above bad."""
    return "good" if error < good else ("bad" if error > bad else "ok")
