"""Whole-History Rating mechanics."""
from __future__ import annotations

import math

import pytest

from npdl_elo.ratings import BASE_RATING, Match
from npdl_elo.whr import SCALE, WHR, WHRParams, _days, _solve_tridiagonal


def mk(mid, gov, opp, score, date="2024-10-01", n_ballots=1, season=2024):
    return Match(
        match_id=mid, tourn_id=mid, event_id=1, round_id=mid, season=season,
        date=date, division="open", is_elim=0, n_ballots=n_ballots,
        field_size=32, margin_z=None, judge_exp=30.0, judge_exp_format=15.0, gov_score=score, gov=tuple(gov), opp=tuple(opp),
        sort_key=f"{date}|{mid:05d}",
    )


def fit(matches, params=None, iterations=200):
    w = WHR(params or WHRParams())
    w.add(matches)
    w.fit(iterations=iterations)
    return w


# --- linear algebra ----------------------------------------------------------

def test_tridiagonal_solves_a_known_system():
    # [[2,1],[1,2]] x = [3,3]  ->  x = [1,1]
    x = _solve_tridiagonal([2.0, 2.0], [1.0], [3.0, 3.0])
    assert x == [pytest.approx(1.0), pytest.approx(1.0)]


def test_tridiagonal_handles_single_element():
    assert _solve_tridiagonal([4.0], [], [8.0]) == [pytest.approx(2.0)]


def test_tridiagonal_empty():
    assert _solve_tridiagonal([], [], []) == []


def test_day_conversion_is_calendar_correct():
    assert _days("2000-01-01") == 0.0
    assert _days("2000-01-02") - _days("2000-01-01") == 1.0
    assert _days("2001-01-01") - _days("2000-01-01") == 366.0   # 2000 was a leap year
    assert _days("2024-03-01") - _days("2024-02-28") == 2.0     # 2024 leap


# --- basic fitting -----------------------------------------------------------

def test_consistent_winner_rates_higher():
    matches = [mk(i, [1, 2], [3, 4], 1.0, date=f"2024-10-{i:02d}") for i in range(1, 11)]
    w = fit(matches)
    assert w.rating(1) > w.rating(3)
    assert w.rating(2) > w.rating(4)


def test_partners_share_the_credit():
    matches = [mk(i, [1, 2], [3, 4], 1.0, date=f"2024-10-{i:02d}") for i in range(1, 11)]
    w = fit(matches)
    assert w.rating(1) == pytest.approx(w.rating(2), abs=1.0)


def test_even_record_stays_near_the_mean():
    matches = []
    for i in range(1, 11):
        matches.append(mk(i, [1, 2], [3, 4], 1.0 if i % 2 else 0.0,
                          date=f"2024-10-{i:02d}"))
    w = fit(matches)
    assert w.rating(1) == pytest.approx(BASE_RATING, abs=25)


def test_split_ballots_count_less_than_sweeps():
    sweep = fit([mk(i, [1, 2], [3, 4], 1.0, date=f"2024-10-{i:02d}", n_ballots=3)
                 for i in range(1, 9)])
    split = fit([mk(i, [1, 2], [3, 4], 2 / 3, date=f"2024-10-{i:02d}", n_ballots=3)
                 for i in range(1, 9)])
    assert split.rating(1) < sweep.rating(1)
    assert split.rating(1) > BASE_RATING


def test_side_advantage_is_applied():
    matches = [mk(i, [1, 2], [3, 4], 1.0, date=f"2024-10-{i:02d}") for i in range(1, 9)]
    plain = fit(matches, WHRParams())
    # If government is credited with a large built-in edge, winning on
    # government proves less, so the rating gap should narrow.
    tilted = fit(matches, WHRParams(side_adv=200.0))
    assert (tilted.rating(1) - tilted.rating(3)) < (plain.rating(1) - plain.rating(3))


def test_prediction_is_a_probability():
    matches = [mk(i, [1, 2], [3, 4], 1.0, date=f"2024-10-{i:02d}") for i in range(1, 9)]
    w = fit(matches)
    p = w.predict((1, 2), (3, 4))
    assert 0.5 < p < 1.0
    assert w.predict((3, 4), (1, 2)) == pytest.approx(1 - p, abs=1e-6)


# --- the property that motivates WHR -----------------------------------------

def test_evidence_flows_backwards_in_time():
    """The whole point: a later result revises an earlier rating.

    Player 5 loses to player 1 in October and is never seen again. Whether that
    October loss was impressive depends on how good player 1 turns out to be,
    which is only revealed by results in November and December. An incremental
    system can never revisit it; WHR must.
    """
    early = [mk(1, [5, 6], [1, 2], 0.0, date="2024-10-01")]
    later = [mk(i, [1, 2], [3, 4], 1.0, date=f"2024-11-{i:02d}") for i in range(1, 13)]

    without = fit(early)
    with_later = fit(early + later)
    # Player 1 proved strong later, so 5's single loss to them is less damning.
    assert with_later.rating(5) > without.rating(5)


def test_early_rating_is_revised_not_frozen():
    """A debater's October rating itself changes once March is known."""
    params = WHRParams(w2=0.00005)   # slow drift: strength is nearly constant
    early = [mk(i, [1, 2], [3, 4], 1.0, date="2024-10-01") for i in range(1, 4)]
    late = [mk(10 + i, [1, 2], [5, 6], 1.0, date="2025-03-01") for i in range(1, 12)]
    w = fit(early + late, params)
    oct_rating = w.rating(1, at=_days("2024-10-02"))
    assert oct_rating > BASE_RATING + 30


def test_drift_lets_strength_change_over_time():
    """A debater who improves should end higher than they started."""
    params = WHRParams(w2=0.01)   # permissive drift
    losses = [mk(i, [1, 2], [3, 4], 0.0, date=f"2023-10-{i:02d}") for i in range(1, 10)]
    wins = [mk(50 + i, [1, 2], [3, 4], 1.0, date=f"2025-10-{i:02d}") for i in range(1, 10)]
    w = fit(losses + wins, params)
    assert w.rating(1, at=_days("2025-10-09")) > w.rating(1, at=_days("2023-10-09"))


def test_low_drift_resists_change():
    stiff = WHRParams(w2=1e-7)
    loose = WHRParams(w2=0.05)
    losses = [mk(i, [1, 2], [3, 4], 0.0, date=f"2023-10-{i:02d}") for i in range(1, 10)]
    wins = [mk(50 + i, [1, 2], [3, 4], 1.0, date=f"2025-10-{i:02d}") for i in range(1, 10)]
    a = fit(losses + wins, stiff)
    b = fit(losses + wins, loose)
    span = lambda w: w.rating(1, at=_days("2025-10-09")) - w.rating(1, at=_days("2023-10-09"))  # noqa: E731
    assert span(a) < span(b)


# --- numerical behaviour -----------------------------------------------------

def test_fit_converges():
    matches = [mk(i, [1, 2], [3, 4], 1.0 if i % 3 else 0.0, date=f"2024-10-{i:02d}")
               for i in range(1, 21)]
    w = WHR(WHRParams(tolerance=1e-4))
    w.add(matches)
    used = w.fit(iterations=500)
    assert used < 500      # stopped early, i.e. actually converged


def test_ratings_stay_finite_with_an_undefeated_player():
    """An unbeaten record must not send the rating to infinity."""
    matches = [mk(i, [1, 2], [3 + i, 4 + i], 1.0, date=f"2024-10-{i:02d}")
               for i in range(1, 15)]
    w = fit(matches)
    assert all(math.isfinite(v) for v in w.ratings().values())
    assert w.rating(1) < 3000


def test_warm_start_preserves_previous_estimates():
    first = [mk(i, [1, 2], [3, 4], 1.0, date=f"2024-10-{i:02d}") for i in range(1, 9)]
    w = WHR(WHRParams())
    w.add(first)
    w.fit(iterations=200)
    before = w.rating(1)
    w.add([mk(99, [1, 2], [3, 4], 1.0, date="2024-11-01")])
    assert w.rating(1, at=_days("2024-10-08")) == pytest.approx(before, abs=1e-9)


def test_scale_constant_matches_elo_convention():
    assert SCALE == pytest.approx(173.7178, abs=1e-3)
