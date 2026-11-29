"""Psi adaptive method (Kontsevich & Tyler, 1999) for 2IFC, for comparison only.

Not used in any session. It estimates the threshold and slope of a Weibull
psychometric function by choosing, on every trial, the stimulus level that
minimises the expected entropy of the posterior. To compare with the
registered 3-down/1-up staircase, the reported quantity is the level at
which p(correct) = 0.794 (the staircase's convergence point), computed as
the posterior mean over the grid.
"""

from __future__ import annotations

import numpy as np

GUESS = 0.5
TARGET_P = 0.5 ** (1 / 3)  # 0.7937, the 3-down/1-up point


def weibull(x, alpha, beta, lapse):
    return GUESS + (1 - GUESS - lapse) * (1 - np.exp(-((x / alpha) ** beta)))


def level_at(p, alpha, beta, lapse):
    q = (p - GUESS) / (1 - GUESS - lapse)
    return alpha * (-np.log(1 - q)) ** (1 / beta)


class Psi:
    def __init__(self, lapse: float = 0.02, x_min: float = 0.5, x_max: float = 12.0, n_x: int = 60,
                 alpha_range=(0.2, 15.0), n_alpha: int = 50, beta_range=(1.0, 6.0), n_beta: int = 20):
        self.lapse = lapse
        self.xs = np.geomspace(x_min, x_max, n_x)
        self.alphas = np.geomspace(*alpha_range, n_alpha)
        self.betas = np.geomspace(*beta_range, n_beta)
        A, B = np.meshgrid(self.alphas, self.betas, indexing="ij")
        self.A, self.B = A, B
        # p_correct[a, b, x]
        self.pc = weibull(self.xs[None, None, :], A[..., None], B[..., None], lapse)
        self.log_post = np.zeros_like(A)  # flat prior on the log grids
        self.n = 0

    def _post(self):
        p = np.exp(self.log_post - self.log_post.max())
        return p / p.sum()

    def next_level(self) -> float:
        post = self._post()[..., None]
        p_c = (post * self.pc).sum(axis=(0, 1))  # predictive p(correct) for each x
        ent = np.zeros_like(p_c)
        for outcome_p, like in ((p_c, self.pc), (1 - p_c, 1 - self.pc)):
            new = post * like
            new = new / new.sum(axis=(0, 1), keepdims=True)
            h = -(new * np.log(new + 1e-300)).sum(axis=(0, 1))
            ent += outcome_p * h
        return float(self.xs[int(np.argmin(ent))])

    def update(self, x: float, correct: bool) -> None:
        i = int(np.argmin(np.abs(self.xs - x)))
        like = self.pc[..., i] if correct else 1 - self.pc[..., i]
        self.log_post += np.log(like)
        self.n += 1

    def estimate(self) -> dict:
        post = self._post()
        x79 = level_at(TARGET_P, self.A, self.B, self.lapse)
        mean_log = float((post * np.log(x79)).sum())
        sd_log = float(np.sqrt((post * (np.log(x79) - mean_log) ** 2).sum()))
        return {"threshold": float(np.exp(mean_log)), "ci95": (float(np.exp(mean_log - 1.96 * sd_log)),
                                                              float(np.exp(mean_log + 1.96 * sd_log)))}


class PsiController:
    """Psi as a measurement controller with the staircase's interface.

    State is rebuilt by replaying the valid, non-anchor responses, exactly
    like the staircase. Each response is tied to the level that was shown,
    which Psi itself chose, so replaying the outcomes reproduces the run.
    """

    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.n_trials = int(cfg["trials"])
        self.psi = Psi(lapse=float(cfg["lapse"]), x_min=float(cfg["x_min"]), x_max=float(cfg["x_max"]),
                       n_x=int(cfg["n_x"]))
        self.n_valid = 0
        self._level = None

    @property
    def level(self) -> float:
        """Next level to show; computed only when asked (replays skip it)."""
        if self._level is None:
            self._level = self.psi.next_level()
        return self._level

    @property
    def finished(self) -> bool:
        return self.n_valid >= self.n_trials

    def update(self, correct: bool, level: float | None = None) -> None:
        """Apply a response. ``level`` is the level actually shown (stored with the trial)."""
        if self.finished:
            raise RuntimeError("Psi run already finished")
        self.psi.update(self.level if level is None else float(level), bool(correct))
        self.n_valid += 1
        self._level = None

    def estimate(self) -> dict:
        e = self.psi.estimate()
        return {"status": "ok" if self.finished else "provisional", "method": "psi",
                "threshold": e["threshold"], "ci95": list(e["ci95"]), "n_valid": self.n_valid, "n_reversals": 0}

    def snapshot(self) -> dict:
        return {"method": "psi", "level": round(self.level, 6), "n_valid": self.n_valid, "finished": self.finished}

    @classmethod
    def replay(cls, cfg: dict, trials) -> "PsiController":
        """``trials``: (level_shown, correct) pairs in order."""
        c = cls(cfg)
        for level, correct in trials:
            c.update(bool(correct), level)
        return c
