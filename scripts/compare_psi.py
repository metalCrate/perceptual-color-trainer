"""Compare the registered 3-down/1-up staircase with Psi on simulated observers.

    python scripts/compare_psi.py [--runs 300] [--out docs/psi-vs-staircase.md]

Observers are 2IFC Weibull functions with the stated threshold scale alpha,
slope beta and lapse rate. The quantity compared is the level giving 79.4%
correct, which is what the staircase converges on. Psi assumes a 2% lapse
rate; observers with 0% and 5% lapses test how much that assumption matters.
"""

from __future__ import annotations

import argparse
import math
import statistics
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ctrainer.protocol import Protocol  # noqa: E402
from ctrainer.psi import TARGET_P, Psi, level_at, weibull  # noqa: E402
from ctrainer.staircase import Staircase  # noqa: E402

OBSERVERS = [
    # (alpha, beta, lapse)
    (0.8, 2.5, 0.02), (1.5, 2.5, 0.02), (3.0, 2.5, 0.02),
    (1.5, 1.5, 0.02), (1.5, 4.0, 0.02),
    (1.5, 2.5, 0.0), (1.5, 2.5, 0.05),
]
PSI_TRIALS = (24, 32, 40)


def staircase_run(params, obs, rng):
    a, b, l = obs
    sc = Staircase(params)
    while not sc.finished:
        sc.update(rng.random() < weibull(sc.level, a, b, l))
    return sc.estimate()["threshold"], sc.n_valid


def psi_run(obs, rng, n_trials):
    a, b, l = obs
    psi = Psi()
    out = {}
    for t in range(1, max(n_trials) + 1):
        x = psi.next_level()
        psi.update(x, rng.random() < weibull(x, a, b, l))
        if t in n_trials:
            out[t] = psi.estimate()
    return out


def summarise(estimates, truth):
    vals = [e for e in estimates if e is not None]
    if not vals:
        return {"n_ok": 0}
    logs = [math.log(v / truth) for v in vals]
    return {
        "n_ok": len(vals),
        "bias_pct": 100 * (math.exp(statistics.median(logs)) - 1),
        "rmse_log": math.sqrt(sum(x * x for x in logs) / len(logs)),
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--runs", type=int, default=300)
    ap.add_argument("--out", default="docs/psi-vs-staircase.md")
    args = ap.parse_args()
    params = Protocol.load().staircase
    rng = np.random.default_rng(20261129)

    class R:
        def random(self):
            return rng.random()

    r = R()
    rows = []
    for obs in OBSERVERS:
        truth = float(level_at(TARGET_P, *obs))
        st, st_n = [], []
        ps = {n: [] for n in PSI_TRIALS}
        cover = {n: 0 for n in PSI_TRIALS}
        for _ in range(args.runs):
            e, n = staircase_run(params, obs, r)
            st.append(e)
            st_n.append(n)
            for n_t, est in psi_run(obs, r, PSI_TRIALS).items():
                ps[n_t].append(est["threshold"])
                lo, hi = est["ci95"]
                cover[n_t] += lo <= truth <= hi
        s = summarise(st, truth)
        row = {"obs": obs, "truth": truth, "stair": s, "stair_trials": statistics.mean(st_n),
               "stair_none_pct": 100 * (1 - s["n_ok"] / args.runs)}
        for n_t in PSI_TRIALS:
            row[f"psi{n_t}"] = summarise(ps[n_t], truth)
            row[f"cover{n_t}"] = 100 * cover[n_t] / args.runs
        rows.append(row)
        print(obs, f"stair rmse {s['rmse_log']:.3f}", " ".join(f"psi{n} {row[f'psi{n}']['rmse_log']:.3f}" for n in PSI_TRIALS),
              flush=True)

    lines = [
        "# Psi vs registered staircase: simulated observers",
        "",
        f"{args.runs} runs per observer. Error is the log ratio of estimate to the true 79.4%-correct level;",
        "RMSE 0.20 means a typical run is about 20% off. Psi assumes lapse 0.02.",
        "",
        "| Observer (alpha, beta, lapse) | True level dE00 | Staircase trials (mean) | Staircase bias % | Staircase RMSE | No estimate % "
        "| Psi-24 bias % | Psi-24 RMSE | Psi-32 RMSE | Psi-40 bias % | Psi-40 RMSE | Psi-40 CI coverage % |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for row in rows:
        s, p24, p32, p40 = row["stair"], row["psi24"], row["psi32"], row["psi40"]
        lines.append(
            f"| {row['obs']} | {row['truth']:.2f} | {row['stair_trials']:.1f} | {s['bias_pct']:+.1f} | {s['rmse_log']:.3f} "
            f"| {row['stair_none_pct']:.1f} | {p24['bias_pct']:+.1f} | {p24['rmse_log']:.3f} | {p32['rmse_log']:.3f} "
            f"| {p40['bias_pct']:+.1f} | {p40['rmse_log']:.3f} | {row['cover40']:.0f} |"
        )
    Path(args.out).write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"wrote {args.out}")


if __name__ == "__main__":
    main()
