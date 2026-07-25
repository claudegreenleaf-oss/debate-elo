"""Scoring metrics and the evaluation protocol."""
from __future__ import annotations

import math

import pytest

from npdl_elo import evaluate
from npdl_elo.ratings import Match, Pred


def mk(mid=1, date="2024-10-01"):
    return Match(mid, 1, 1, mid, 2024, date, "open", 0, 1, 32, None, 30.0, 15.0, 1.0, (1,), (2,), f"k{mid}")


def P(exp, actual, games=10, mid=1, date="2024-10-01"):
    return Pred(exp, actual, mk(mid, date), games)


def test_perfect_predictions_score_zero_log_loss():
    m = evaluate.metrics([P(1.0 - 1e-9, 1.0), P(1e-9, 0.0)])
    assert m["log_loss"] < 1e-6
    assert m["accuracy"] == 1.0


def test_coinflip_log_loss_is_ln2():
    m = evaluate.metrics([P(0.5, 1.0), P(0.5, 0.0)])
    assert m["log_loss"] == pytest.approx(math.log(2))
    assert m["brier"] == pytest.approx(0.25)


def test_confident_and_wrong_is_punished():
    good = evaluate.metrics([P(0.9, 1.0)])
    bad = evaluate.metrics([P(0.9, 0.0)])
    assert bad["log_loss"] > good["log_loss"]


def test_accuracy_ignores_tied_ballot_splits():
    m = evaluate.metrics([P(0.8, 1.0), P(0.8, 0.5)])
    assert m["decisive"] == 1
    assert m["accuracy"] == 1.0


def test_min_games_filter():
    preds = [P(0.9, 1.0, games=0), P(0.9, 1.0, games=20)]
    assert evaluate.metrics(preds)["n"] == 2
    assert evaluate.metrics(preds, min_games=10)["n"] == 1


def test_empty_selection_is_safe():
    assert evaluate.metrics([], min_games=5) == {"n": 0}
    assert evaluate.metrics([P(0.5, 1.0, games=0)], min_games=99) == {"n": 0}


def test_skill_is_positive_when_better_than_base_rate():
    # Base rate is 50%, and the model calls both correctly with confidence.
    m = evaluate.metrics([P(0.9, 1.0), P(0.1, 0.0)])
    assert m["skill"] > 0


def test_skill_is_negative_when_worse_than_base_rate():
    m = evaluate.metrics([P(0.1, 1.0), P(0.9, 0.0)])
    assert m["skill"] < 0


def test_calibration_buckets_group_by_confidence():
    preds = [P(0.15, 0.0), P(0.15, 0.0), P(0.85, 1.0), P(0.85, 1.0)]
    rows = evaluate.calibration(preds, bins=10)
    assert len(rows) == 2
    for row in rows:
        assert row["predicted"] == pytest.approx(row["observed"], abs=0.2)


def test_calibration_includes_probability_one():
    rows = evaluate.calibration([P(1.0, 1.0)], bins=10)
    assert sum(r["n"] for r in rows) == 1


def test_split_eras_is_chronological():
    matches = [mk(i, f"2024-10-{i:02d}") for i in range(1, 21)]
    val, test = evaluate.split_eras(matches, val_frac=0.25, test_frac=0.25)
    assert val < test
    assert any(m.date < val for m in matches)
    assert any(m.date >= test for m in matches)


def test_split_eras_needs_history():
    assert evaluate.split_eras([mk(1, "2024-10-01")]) == (None, None)
