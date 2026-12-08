"""The evaluation protocol in `tools/model_protocol.py`.

These are the rules every candidate model was judged under, so a bug here is a
bug in every number in `docs/MODELING.md`.
"""
from __future__ import annotations

import numpy as np
import pytest

from tools.model_protocol import (GATE_MIN_DELTA, Scored, accuracy,
                                  bootstrap_delta, brier, by_experience, ece,
                                  entropy_floor, log_loss, per_round_loss,
                                  reliability, summarise)
from tools import model_protocol


def mk(name, prob, actual, tourn=None, min_games=None) -> Scored:
    prob = np.asarray(prob, dtype=float)
    actual = np.asarray(actual, dtype=float)
    n = len(prob)
    return Scored(name, tuple(range(n)), prob, actual,
                  np.asarray(tourn if tourn is not None else [0] * n, dtype=np.int64),
                  np.asarray(min_games if min_games is not None else [10] * n,
                             dtype=np.int64))


def test_log_loss_of_a_perfect_forecast_is_zero():
    assert log_loss(np.array([1.0, 0.0]), np.array([1.0, 0.0])) == pytest.approx(0.0,
                                                                                abs=1e-9)


def test_log_loss_of_a_coin_flip_is_log_two():
    assert log_loss(np.full(4, 0.5), np.array([1.0, 0, 1, 0])) == pytest.approx(
        np.log(2))


def test_log_loss_is_finite_on_a_confident_mistake():
    # Clipping is what keeps one wrong certainty from swallowing the whole
    # comparison; without it a single 0.0 makes every model's score infinite.
    assert np.isfinite(log_loss(np.array([0.0]), np.array([1.0])))


def test_accuracy_ignores_split_ballots():
    # A tied ballot has no right answer, and counting it as half a hit would
    # let a model raise the figure by predicting 0.5 everywhere.
    a = accuracy(np.array([0.9, 0.9]), np.array([1.0, 0.5]))
    assert a == pytest.approx(1.0)


def test_brier_matches_the_hand_computation():
    assert brier(np.array([0.8]), np.array([1.0])) == pytest.approx(0.04)


def test_ece_is_zero_for_a_perfectly_calibrated_forecast():
    rng = np.random.default_rng(3)
    p = rng.uniform(0.05, 0.95, 200_000)
    y = (rng.uniform(size=p.size) < p).astype(float)
    assert ece(p, y) < 0.005


def test_reliability_bins_partition_the_forecasts():
    rng = np.random.default_rng(4)
    p = rng.uniform(0, 1, 5000)
    y = (rng.uniform(size=5000) < p).astype(float)
    assert sum(b["n"] for b in reliability(p, y)) == 5000


def test_per_round_loss_averages_to_the_log_loss():
    rng = np.random.default_rng(5)
    p = rng.uniform(0.05, 0.95, 500)
    y = (rng.uniform(size=500) < p).astype(float)
    assert per_round_loss(p, y).mean() == pytest.approx(log_loss(p, y))


def test_the_bootstrap_interval_contains_zero_when_two_models_are_the_same():
    rng = np.random.default_rng(6)
    n = 4000
    p = rng.uniform(0.2, 0.8, n)
    y = (rng.uniform(size=n) < p).astype(float)
    t = rng.integers(0, 60, n)
    d = bootstrap_delta(p, p, y, t, n_boot=200)
    assert d["delta"] == pytest.approx(0.0)
    assert not d["excludes_zero"]


def test_the_bootstrap_interval_excludes_zero_for_a_clearly_worse_model():
    rng = np.random.default_rng(7)
    n = 6000
    p = rng.uniform(0.2, 0.8, n)
    y = (rng.uniform(size=n) < p).astype(float)
    t = rng.integers(0, 80, n)
    worse = np.full(n, 0.5)
    d = bootstrap_delta(worse, p, y, t, n_boot=400)
    assert d["delta"] > 0
    assert d["excludes_zero"]


def test_the_bootstrap_resamples_tournaments_not_rounds():
    # Two models that differ only inside one tournament must produce an
    # interval wide enough to contain zero, because that tournament can be
    # resampled away. A round-level bootstrap would call it significant.
    rng = np.random.default_rng(8)
    n = 3000
    t = np.repeat(np.arange(30), n // 30)
    p = np.full(n, 0.5)
    y = (rng.uniform(size=n) < 0.5).astype(float)
    q = p.copy()
    q[t == 0] = np.where(y[t == 0] > 0.5, 0.95, 0.05)
    d = bootstrap_delta(q, p, y, t, n_boot=500)
    assert d["delta"] < 0
    assert not d["excludes_zero"]


def test_the_bootstrap_counts_its_clusters():
    rng = np.random.default_rng(9)
    n = 1000
    t = rng.integers(0, 17, n)
    p = rng.uniform(0.2, 0.8, n)
    y = (rng.uniform(size=n) < p).astype(float)
    assert bootstrap_delta(p, p, y, t, n_boot=50)["clusters"] == len(np.unique(t))


def test_align_restricts_every_model_to_the_rounds_they_all_scored():
    a = Scored("a", (1, 2, 3), np.array([0.5, 0.6, 0.7]), np.array([1.0, 0, 1]),
               np.array([1, 1, 2]), np.array([5, 5, 5]))
    b = Scored("b", (2, 3, 4), np.array([0.4, 0.3, 0.2]), np.array([0.0, 1, 0]),
               np.array([1, 2, 2]), np.array([5, 5, 5]))
    out = model_protocol.align([a, b])
    assert out[0].keys == (2, 3) == out[1].keys
    assert out[0].prob.tolist() == [0.6, 0.7]
    assert out[1].prob.tolist() == [0.4, 0.3]


def test_align_refuses_models_that_disagree_about_what_happened():
    a = Scored("a", (1,), np.array([0.5]), np.array([1.0]), np.array([1]),
               np.array([5]))
    b = Scored("b", (1,), np.array([0.5]), np.array([0.0]), np.array([1]),
               np.array([5]))
    with pytest.raises(ValueError):
        model_protocol.align([a, b])


def test_align_tolerates_a_float32_round_trip_of_a_split_ballot():
    # A 2-1 is two thirds, and a matrix stored as float32 carries a different
    # last bit of it. That is not a misalignment.
    a = Scored("a", (1,), np.array([0.5]), np.array([2 / 3]), np.array([1]),
               np.array([5]))
    b = Scored("b", (1,), np.array([0.5]),
               np.array([np.float32(2 / 3)], dtype=np.float64), np.array([1]),
               np.array([5]))
    assert model_protocol.align([a, b])[0].keys == (1,)


def test_align_refuses_models_with_no_rounds_in_common():
    a = mk("a", [0.5], [1.0])
    b = Scored("b", (99,), np.array([0.5]), np.array([1.0]), np.array([1]),
               np.array([5]))
    with pytest.raises(ValueError):
        model_protocol.align([a, b])


def test_by_experience_reports_every_cut_it_can_fill():
    s = mk("s", [0.6] * 40, [1.0] * 40, min_games=list(range(40)))
    out = by_experience(s)
    assert set(out) == {"min_games_0", "min_games_3", "min_games_10", "min_games_25"}
    assert out["min_games_0"]["n"] == 40
    assert out["min_games_25"]["n"] == 15


def test_summarise_reports_the_four_metrics_and_the_count():
    s = summarise(np.array([0.6, 0.4]), np.array([1.0, 0.0]))
    assert set(s) == {"n", "log_loss", "brier", "accuracy", "ece"}
    assert s["n"] == 2


def test_the_entropy_floor_of_a_coin_flip_is_log_two():
    assert entropy_floor(0.5) == pytest.approx(np.log(2))


def test_the_integration_gate_is_a_real_threshold_not_zero():
    # A gate of zero would ship anything that measured a hair better, which is
    # how a project accumulates models that are not worth their maintenance.
    assert GATE_MIN_DELTA > 0.001
