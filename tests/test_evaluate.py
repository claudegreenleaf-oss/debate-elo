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


def test_search_space_contains_the_shipped_configuration():
    """A grid that excludes the live value cannot rediscover it.

    Four of these silently excluded the shipped value, so `tune` was searching
    a box the running engine does not sit in.
    """
    from npdl_elo.ratings import EloParams
    shipped = EloParams(k_init=72.0, k_final=32.0, k_tau=90.0, side_adv=-10.0,
                        panel_exp=1.0, season_carry=1.15, elim_weight=0.5,
                        partner_alpha=0.8, mismatch_damp=1.0, motion_shrink=50.0,
                        field_exp=0.25, prior_kappa=0.0, margin_weight=0.6)
    for name, values in evaluate.SEARCH_SPACE.items():
        assert getattr(shipped, name) in values, f"{name} not in its own grid"


def test_tuning_keeps_the_parameters_it_does_not_sweep():
    """Anything outside SEARCH_SPACE must survive the search.

    Without this, tuning starts from EloParams() and quietly switches off
    time_k, home_league_adj, elim_depth_exp, margin_ramp, monotone_result and
    the speaks fusion - and the caller writes the result back over the live
    params file.
    """
    from npdl_elo.ratings import EloParams, Match

    ms = [Match(i, 1, 1, i, 2024, f"2024-10-{i:02d}", "open", 0, 1, 32, None,
                0.0, 0.0, float(i % 2), (1, 2), (3, 4), f"k{i:03d}")
          for i in range(1, 21)]
    base = EloParams(time_k=0.15, home_league_adj=50.0, elim_depth_exp=0.3,
                     margin_ramp=20.0, monotone_result=True, speak_a=1.0,
                     speak_gamma=260.0, judge_parli_weight=3.0)
    best, _info, _top = evaluate.tune_elo(
        ms, "2024-10-01", "2024-10-21", n_samples=3, min_games=0, base=base)
    for name in ("time_k", "home_league_adj", "elim_depth_exp", "margin_ramp",
                 "monotone_result", "speak_a", "speak_gamma",
                 "judge_parli_weight"):
        assert getattr(best, name) == getattr(base, name), name
