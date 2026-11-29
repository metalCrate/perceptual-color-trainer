"""Registered 3-down/1-up staircase.

Parameters come from the protocol file (see protocol/protocol_v1.json). The
controller is a pure value: its state is rebuilt by replaying the valid,
non-anchor responses of its block in order, so a crash, a duplicate submit or
a second browser tab can never leave it in a state that the trial log does not
explain.

Interpretations of the registered rules (documented in docs/staircase.md):

* A "reversal" is a change of direction between two consecutive level moves.
  Its recorded level is the level of the trial whose response caused the
  turning move (the peak or valley actually presented).
* Steps: the initial step applies until reversal 2; after reversals 2, 4 and 6
  the step becomes the next value in ``subsequent_steps``.
* A "bound hit" is a level move that ends on a bound (after clamping). Three
  consecutive moves ending on the same bound censor the run; a move ending
  anywhere else resets the count.
* The run ends when it is censored, when it has the target reversals and at
  least ``min_valid_trials`` valid trials, or at ``max_valid_trials``.
* The estimate is the median of the last six reversal levels. Censored runs
  and runs with fewer than ``min_reversals_for_estimate`` reversals return no
  number.
"""

from __future__ import annotations

import statistics
from dataclasses import dataclass, field


@dataclass(frozen=True)
class StaircaseParams:
    initial_level: float
    initial_step: float
    subsequent_steps: tuple[float, ...]
    step_change_after_reversals: tuple[int, ...]
    n_down: int
    n_up: int
    target_reversals: int
    min_valid_trials: int
    max_valid_trials: int
    min_reversals_for_estimate: int
    estimate_last_n_reversals: int
    lower_bound: float
    upper_bound: float
    censor_consecutive_bound_hits: int

    @classmethod
    def from_protocol(cls, cfg: dict) -> "StaircaseParams":
        return cls(
            initial_level=float(cfg["initial_level"]),
            initial_step=float(cfg["initial_step"]),
            subsequent_steps=tuple(float(s) for s in cfg["subsequent_steps"]),
            step_change_after_reversals=tuple(int(r) for r in cfg["step_change_after_reversals"]),
            n_down=int(cfg["n_down"]),
            n_up=int(cfg["n_up"]),
            target_reversals=int(cfg["target_reversals"]),
            min_valid_trials=int(cfg["min_valid_trials"]),
            max_valid_trials=int(cfg["max_valid_trials"]),
            min_reversals_for_estimate=int(cfg["min_reversals_for_estimate"]),
            estimate_last_n_reversals=int(cfg["estimate_last_n_reversals"]),
            lower_bound=float(cfg["lower_bound"]),
            upper_bound=float(cfg["upper_bound"]),
            censor_consecutive_bound_hits=int(cfg["censor_consecutive_bound_hits"]),
        )


@dataclass
class Staircase:
    params: StaircaseParams
    level: float = field(init=False)
    step: float = field(init=False)
    n_valid: int = 0
    correct_run: int = 0
    wrong_run: int = 0
    last_direction: int = 0  # -1 down, +1 up, 0 none yet
    reversal_levels: list[float] = field(default_factory=list)
    bound_hits: int = 0
    bound_hit_side: int = 0
    censored: str | None = None  # "lower" or "upper"
    history: list[dict] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.level = self.params.initial_level
        self.step = self.params.initial_step

    # ----------------------------------------------------------------- state
    @property
    def finished(self) -> bool:
        p = self.params
        if self.censored:
            return True
        if self.n_valid >= p.max_valid_trials:
            return True
        return len(self.reversal_levels) >= p.target_reversals and self.n_valid >= p.min_valid_trials

    def snapshot(self) -> dict:
        return {
            "level": round(self.level, 6),
            "step": self.step,
            "n_valid": self.n_valid,
            "correct_run": self.correct_run,
            "wrong_run": self.wrong_run,
            "last_direction": self.last_direction,
            "reversals": list(self.reversal_levels),
            "bound_hits": self.bound_hits,
            "censored": self.censored,
            "finished": self.finished,
        }

    # ---------------------------------------------------------------- update
    def _step_for_reversals(self, n_rev: int) -> float:
        step = self.params.initial_step
        for i, after in enumerate(self.params.step_change_after_reversals):
            if n_rev >= after:
                step = self.params.subsequent_steps[i]
        return step

    def update(self, correct: bool) -> dict:
        """Apply one valid, non-anchor response. Returns the move record."""
        if self.finished:
            raise RuntimeError("staircase already finished")
        p = self.params
        presented = self.level
        self.n_valid += 1
        direction = 0
        if correct:
            self.correct_run += 1
            self.wrong_run = 0
            if self.correct_run >= p.n_down:
                direction = -1
                self.correct_run = 0
        else:
            self.wrong_run += 1
            self.correct_run = 0
            if self.wrong_run >= p.n_up:
                direction = +1
                self.wrong_run = 0

        reversal = False
        if direction != 0:
            if self.last_direction != 0 and direction != self.last_direction:
                reversal = True
                self.reversal_levels.append(presented)
                self.step = self._step_for_reversals(len(self.reversal_levels))
            self.last_direction = direction
            new_level = presented + direction * self.step
            new_level = min(p.upper_bound, max(p.lower_bound, new_level))
            self.level = round(new_level, 6)
            on_bound = 0
            if self.level <= p.lower_bound:
                on_bound = -1
            elif self.level >= p.upper_bound:
                on_bound = +1
            if on_bound and on_bound == self.bound_hit_side:
                self.bound_hits += 1
            elif on_bound:
                self.bound_hit_side = on_bound
                self.bound_hits = 1
            else:
                self.bound_hit_side = 0
                self.bound_hits = 0
            if self.bound_hits >= p.censor_consecutive_bound_hits:
                self.censored = "lower" if on_bound < 0 else "upper"

        record = {
            "presented": presented,
            "correct": bool(correct),
            "move": direction,
            "reversal": reversal,
            "level_after": self.level,
            "step_after": self.step,
        }
        self.history.append(record)
        return record

    # -------------------------------------------------------------- estimate
    def estimate(self) -> dict:
        """Registered threshold estimate, or a status with no number."""
        p = self.params
        n_rev = len(self.reversal_levels)
        if self.censored:
            return {"status": f"censored_{self.censored}", "threshold": None, "n_reversals": n_rev, "n_valid": self.n_valid}
        if n_rev < p.min_reversals_for_estimate:
            return {"status": "insufficient_reversals", "threshold": None, "n_reversals": n_rev, "n_valid": self.n_valid}
        last = self.reversal_levels[-p.estimate_last_n_reversals:]
        return {
            "status": "ok" if self.finished else "provisional",
            "threshold": statistics.median(last),
            "n_reversals": n_rev,
            "n_valid": self.n_valid,
        }

    @classmethod
    def replay(cls, params: StaircaseParams, responses) -> "Staircase":
        sc = cls(params)
        for correct in responses:
            sc.update(bool(correct))
        return sc
