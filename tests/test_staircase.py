import math
import random
import statistics

import pytest

from ctrainer.protocol import Protocol
from ctrainer.staircase import Staircase

PARAMS = Protocol.load().staircase


def test_registered_parameters_loaded():
    p = PARAMS
    assert (p.n_down, p.n_up) == (3, 1)
    assert p.initial_level == 6.0 and p.initial_step == 2.0
    assert p.subsequent_steps == (1.0, 0.5, 0.25)
    assert p.step_change_after_reversals == (2, 4, 6)
    assert p.target_reversals == 8
    assert (p.min_valid_trials, p.max_valid_trials) == (24, 40)
    assert p.min_reversals_for_estimate == 6 and p.estimate_last_n_reversals == 6
    assert (p.lower_bound, p.upper_bound) == (0.5, 12.0)
    assert p.censor_consecutive_bound_hits == 3


def test_three_correct_step_down_one_wrong_step_up():
    sc = Staircase(PARAMS)
    sc.update(True); sc.update(True)
    assert sc.level == 6.0
    sc.update(True)
    assert sc.level == 4.0
    sc.update(False)          # first reversal (down -> up)
    assert sc.level == 6.0
    assert sc.reversal_levels == [4.0]


def test_step_sizes_shrink_after_reversals_2_4_6():
    sc = Staircase(PARAMS)
    seq = [True] * 3 + [False] + [True] * 3 + [False] + [True] * 3 + [False] + [True] * 3
    steps = []
    for c in seq:
        rec = sc.update(c)
        if rec["reversal"]:
            steps.append(rec["step_after"])
    # reversals 1..6 -> step 2, then 1 after #2, 0.5 after #4, 0.25 after #6
    assert steps == [2.0, 1.0, 1.0, 0.5, 0.5, 0.25]


def test_perfect_observer_is_censored_at_lower_bound_with_no_number():
    sc = Staircase(PARAMS)
    while not sc.finished:
        sc.update(True)
    assert sc.censored == "lower"
    est = sc.estimate()
    assert est["status"] == "censored_lower" and est["threshold"] is None


def test_blind_observer_is_censored_at_upper_bound_with_no_number():
    sc = Staircase(PARAMS)
    while not sc.finished:
        sc.update(False)
    assert sc.censored == "upper"
    assert sc.level == 12.0
    assert sc.estimate()["threshold"] is None


def test_never_exceeds_max_trials_or_bounds():
    rng = random.Random(1)
    for _ in range(200):
        sc = Staircase(PARAMS)
        while not sc.finished:
            sc.update(rng.random() < 0.75)
            assert PARAMS.lower_bound <= sc.level <= PARAMS.upper_bound
        assert sc.n_valid <= PARAMS.max_valid_trials


def test_estimate_is_median_of_last_six_reversals():
    sc = Staircase(PARAMS)
    sc.reversal_levels = [5, 4, 3.5, 3, 2.5, 3, 2.75, 3.25]
    assert sc.estimate()["threshold"] == statistics.median([3.5, 3, 2.5, 3, 2.75, 3.25])


def test_too_few_reversals_returns_no_number():
    sc = Staircase(PARAMS)
    sc.reversal_levels = [4, 3, 3.5]
    assert sc.estimate()["threshold"] is None


def test_replay_reproduces_state():
    rng = random.Random(7)
    seq = [rng.random() < 0.8 for _ in range(30)]
    a = Staircase.replay(PARAMS, seq)
    b = Staircase(PARAMS)
    for c in seq:
        if b.finished:
            break
        b.update(c)
    assert a.snapshot() == b.snapshot()


def _p_correct(x, alpha, beta=2.5, lapse=0.02):
    """2IFC Weibull with 50% guessing and a small lapse rate."""
    return 0.5 + (0.5 - lapse / 2) * (1 - math.exp(-((x / alpha) ** beta)))


def _x_at(p, alpha, beta=2.5, lapse=0.02):
    q = (p - 0.5) / (0.5 - lapse / 2)
    return alpha * (-math.log(1 - q)) ** (1 / beta)


@pytest.mark.parametrize("alpha", [1.0, 2.0, 4.0])
def test_simulated_observer_converges_near_79_percent_point(alpha):
    """3-down/1-up targets p = 0.794. Across many simulated runs the median
    estimate should land close to that point of the true function."""
    rng = random.Random(42)
    target = _x_at(0.5 ** (1 / 3), alpha)  # p(correct) = 0.794
    estimates = []
    for _ in range(400):
        sc = Staircase(PARAMS)
        while not sc.finished:
            sc.update(rng.random() < _p_correct(sc.level, alpha))
        e = sc.estimate()["threshold"]
        if e is not None:
            estimates.append(e)
    assert len(estimates) > 300
    med = statistics.median(estimates)
    assert abs(med - target) / target < 0.25, (med, target)
