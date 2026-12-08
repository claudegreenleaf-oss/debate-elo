"""Elo / Glicko mechanics."""
from __future__ import annotations

import dataclasses
import math

import pytest

from npdl_elo.ratings import (
    BASE_RATING,
    EloParams,
    GlickoParams,
    Match,
    _motion_offset,
    expected,
    glicko_rating,
    credit_weights,
    team_strength,
    run_elo,
    run_glicko,
)


def mk(mid, gov, opp, score, season=2024, date="2024-10-01", n_ballots=1, is_elim=0):
    return Match(
        match_id=mid, tourn_id=1, event_id=1, round_id=mid, season=season, date=date,
        division="open", is_elim=is_elim, n_ballots=n_ballots, field_size=32,
        margin_z=None, judge_exp=30.0, judge_exp_format=15.0, gov_score=score,
        gov=tuple(gov), opp=tuple(opp), sort_key=f"{date}|{mid:05d}",
    )


def test_expected_is_even_for_equal_ratings():
    assert expected(1500, 1500, 0.0) == pytest.approx(0.5)


def test_expected_matches_elo_definition():
    # 400 points of advantage is the classic 10:1 odds.
    assert expected(1900, 1500, 0.0) == pytest.approx(10 / 11)


def test_side_advantage_shifts_expectation():
    assert expected(1500, 1500, 100.0) > 0.5
    assert expected(1500, 1500, -100.0) < 0.5


def test_winner_gains_loser_loses():
    params = EloParams(k_init=32, k_final=32, k_tau=1)
    state, _ = run_elo([mk(1, [1, 2], [3, 4], 1.0)], params)
    assert state.get(1) > BASE_RATING and state.get(2) > BASE_RATING
    assert state.get(3) < BASE_RATING and state.get(4) < BASE_RATING


def test_updates_are_zero_sum():
    params = EloParams(k_init=32, k_final=32, k_tau=1)
    state, _ = run_elo([mk(1, [1, 2], [3, 4], 1.0)], params)
    total = sum(state.get(p) - BASE_RATING for p in (1, 2, 3, 4))
    assert total == pytest.approx(0.0)


def test_both_partners_move_together():
    params = EloParams(k_init=32, k_final=32, k_tau=1)
    state, _ = run_elo([mk(1, [1, 2], [3, 4], 1.0)], params)
    assert state.get(1) == pytest.approx(state.get(2))


def test_split_decision_moves_less_than_sweep():
    params = EloParams(k_init=32, k_final=32, k_tau=1)
    sweep, _ = run_elo([mk(1, [1, 2], [3, 4], 1.0, n_ballots=3)], params)
    split, _ = run_elo([mk(1, [1, 2], [3, 4], 2 / 3, n_ballots=3)], params)
    assert split.get(1) - BASE_RATING < sweep.get(1) - BASE_RATING
    assert split.get(1) > BASE_RATING


def test_draw_leaves_equal_opponents_unchanged():
    params = EloParams(k_init=32, k_final=32, k_tau=1)
    state, _ = run_elo([mk(1, [1, 2], [3, 4], 0.5, n_ballots=2)], params)
    assert state.get(1) == pytest.approx(BASE_RATING)


def test_k_decays_with_experience():
    params = EloParams(k_init=40, k_final=10, k_tau=5)
    state, _ = run_elo([], params)
    state.games[7] = 0
    first = state.k_for(7)
    state.games[7] = 100
    assert first > state.k_for(7)
    assert state.k_for(7) == pytest.approx(10, abs=0.5)


def test_beating_a_stronger_opponent_gains_more():
    params = EloParams(k_init=32, k_final=32, k_tau=1)
    # Give 3/4 a big rating first, then have 1/2 beat them.
    matches = [mk(i, [3, 4], [5, 6], 1.0, date="2024-10-01") for i in range(1, 12)]
    matches.append(mk(99, [1, 2], [3, 4], 1.0, date="2024-10-02"))
    strong, _ = run_elo(matches, params)
    weak, _ = run_elo([mk(99, [1, 2], [3, 4], 1.0)], params)
    assert strong.get(1) > weak.get(1)


def test_season_carry_regresses_a_returning_debater():
    params = EloParams(k_init=64, k_final=64, k_tau=1, season_carry=0.5)
    matches = [
        mk(1, [1, 2], [3, 4], 1.0, season=2023, date="2023-10-01"),
        mk(2, [1, 2], [3, 4], 1.0, season=2024, date="2024-10-01"),
    ]
    seen = {}
    run_elo(matches, params, predict_from="0000",
            on_predict=lambda m, g, o, st, lg: seen.setdefault(m.match_id, st.get(1)))
    solo, _ = run_elo(matches[:1], params)
    earned = solo.get(1) - BASE_RATING
    # They come back at half the rating they earned, as the carry says.
    assert seen[2] - BASE_RATING == pytest.approx(earned * 0.5)


def test_a_departed_debater_stops_moving():
    """A rating that nobody is earning any more must not drift.

    The regression used to be applied to every rating at every season boundary,
    including debaters who had graduated. With season_carry above 1 - which is
    what the fit wants, since debaters improve over a summer - their ratings
    then grew above the mean every year forever, and the all-time table filled
    up with people who last competed in 2017 sitting hundreds of points above
    their own peak.
    """
    params = EloParams(k_init=64, k_final=64, k_tau=1, season_carry=1.15)
    first = [mk(1, [1, 2], [3, 4], 1.0, season=2023, date="2023-10-01")]
    later = [mk(i + 1, [5, 6], [7, 8], 1.0, season=2023 + i, date=f"{2023+i}-10-01")
             for i in range(1, 6)]
    solo, _ = run_elo(first, params)
    state, _ = run_elo(first + later, params)
    assert state.get(1) == pytest.approx(solo.get(1))
    assert state.get(1) <= state.peak[1] + 1e-9


def test_peak_is_the_best_windowed_stretch_not_the_last_rating():
    """A career peak is never lifted to the final rating, and never sits below
    one of its own season peaks."""
    params = EloParams(k_init=64, k_final=64, k_tau=1, peak_window=4)
    # Debater 1 wins every round, so their instantaneous rating ends at its
    # highest point. The windowed peak must lag it, not be lifted to it.
    matches = [mk(i, [1, 2], [3, 4], 1.0, season=2023, date=f"2023-10-{i:02d}")
               for i in range(1, 7)]
    matches += [mk(10 + i, [1, 2], [3, 4], 1.0, season=2024, date=f"2024-10-{i:02d}")
                for i in range(1, 4)]
    state, _ = run_elo(matches, params)
    assert state.peak[1] < state.display(1)
    for (season, pid), sp in state.season_peak.items():
        assert state.peak[pid] >= sp - 1e-9, (season, pid)


def test_season_carry_of_one_preserves_ratings():
    params = EloParams(k_init=64, k_final=64, k_tau=1, season_carry=1.0)
    matches = [
        mk(1, [1, 2], [3, 4], 1.0, season=2023, date="2023-10-01"),
        mk(2, [5, 6], [7, 8], 1.0, season=2024, date="2024-10-01"),
    ]
    state, _ = run_elo(matches, params)
    solo, _ = run_elo(matches[:1], params)
    assert state.get(1) == pytest.approx(solo.get(1))


def test_predictions_are_made_before_updating():
    """The forecast for a round must not know that round's result."""
    params = EloParams(k_init=32, k_final=32, k_tau=1)
    _, preds = run_elo([mk(1, [1, 2], [3, 4], 1.0)], params)
    assert len(preds) == 1
    assert preds[0].expected == pytest.approx(0.5)  # nobody had a rating yet
    assert preds[0].min_games == 0


def test_predict_from_filters_by_date():
    params = EloParams()
    matches = [
        mk(1, [1, 2], [3, 4], 1.0, date="2023-10-01"),
        mk(2, [1, 2], [3, 4], 1.0, date="2025-10-01"),
    ]
    _, preds = run_elo(matches, params, predict_from="2025-01-01")
    assert [p.match.match_id for p in preds] == [2]


def test_min_games_tracks_least_experienced_debater():
    params = EloParams()
    matches = [
        mk(1, [1, 2], [3, 4], 1.0),
        mk(2, [1, 2], [5, 6], 1.0),   # 5 and 6 are new -> min_games 0
        mk(3, [1, 2], [3, 4], 1.0),   # 3 and 4 have one round each
    ]
    _, preds = run_elo(matches, params)
    assert [p.min_games for p in preds] == [0, 0, 1]


def test_elim_weight_scales_update():
    heavy = EloParams(k_init=32, k_final=32, k_tau=1, elim_weight=2.0)
    plain = EloParams(k_init=32, k_final=32, k_tau=1, elim_weight=1.0)
    h, _ = run_elo([mk(1, [1, 2], [3, 4], 1.0, is_elim=1)], heavy)
    p, _ = run_elo([mk(1, [1, 2], [3, 4], 1.0, is_elim=1)], plain)
    assert h.get(1) - BASE_RATING == pytest.approx(2 * (p.get(1) - BASE_RATING))


def test_panel_exp_weights_larger_panels():
    params = EloParams(k_init=32, k_final=32, k_tau=1, panel_exp=0.5)
    one, _ = run_elo([mk(1, [1, 2], [3, 4], 1.0, n_ballots=1)], params)
    three, _ = run_elo([mk(1, [1, 2], [3, 4], 1.0, n_ballots=3)], params)
    assert three.get(1) > one.get(1)


def test_maverick_single_debater_entry_supported():
    params = EloParams(k_init=32, k_final=32, k_tau=1)
    state, _ = run_elo([mk(1, [1], [3, 4], 1.0)], params)
    assert state.get(1) > BASE_RATING


# --- Glicko-2 ----------------------------------------------------------------

def test_glicko_rd_shrinks_with_games():
    params = GlickoParams()
    matches = [
        Match(i, tourn_id=i, event_id=1, round_id=i, season=2024, date="2024-10-01",
              division="open", is_elim=0, n_ballots=1, field_size=32, margin_z=None, judge_exp=30.0, judge_exp_format=15.0,
              gov_score=1.0,
              gov=(1, 2), opp=(3, 4), sort_key=f"k{i}")
        for i in range(1, 15)
    ]
    _, _, players, _ = run_glicko(matches, params)
    _, rd = glicko_rating(players[1])
    assert rd < params.rd_init


def test_glicko_winner_outranks_loser():
    params = GlickoParams()
    matches = [
        Match(i, tourn_id=i, event_id=1, round_id=i, season=2024, date="2024-10-01",
              division="open", is_elim=0, n_ballots=1, field_size=32, margin_z=None, judge_exp=30.0, judge_exp_format=15.0,
              gov_score=1.0,
              gov=(1, 2), opp=(3, 4), sort_key=f"k{i}")
        for i in range(1, 6)
    ]
    _, _, players, _ = run_glicko(matches, params)
    assert glicko_rating(players[1])[0] > glicko_rating(players[3])[0]


def test_glicko_predictions_are_probabilities():
    params = GlickoParams()
    matches = [
        Match(i, tourn_id=i, event_id=1, round_id=i, season=2024, date="2024-10-01",
              division="open", is_elim=0, n_ballots=1, field_size=32, margin_z=None, judge_exp=30.0, judge_exp_format=15.0,
              gov_score=1.0,
              gov=(1, 2), opp=(3, 4), sort_key=f"k{i}")
        for i in range(1, 6)
    ]
    _, preds, _, _ = run_glicko(matches, params)
    assert all(0.0 < p.expected < 1.0 for p in preds)
    assert all(math.isfinite(p.expected) for p in preds)


# --- unequal partners --------------------------------------------------------

def test_flat_mean_is_alpha_one_half():
    assert team_strength([1400.0, 1600.0], 0.5) == pytest.approx(1500.0)


def test_stronger_partner_carries_when_alpha_high():
    """A varsity-novice team is expected to beat the plain average of the pair."""
    flat = team_strength([1200.0, 1800.0], 0.5)
    carried = team_strength([1200.0, 1800.0], 0.8)
    assert carried > flat
    assert carried == pytest.approx(0.8 * 1800 + 0.2 * 1200)


def test_team_strength_ignores_partner_order():
    assert team_strength([1200.0, 1800.0], 0.8) == team_strength([1800.0, 1200.0], 0.8)


def test_maverick_strength_is_own_rating():
    assert team_strength([1600.0], 0.8) == 1600.0


def test_credit_damping_is_off_by_default():
    assert credit_weights([1200.0, 1800.0], 0.0) == [1.0, 1.0]


def test_stronger_partner_is_shielded_not_the_weaker():
    """The debater carrying a much weaker partner takes less of the result."""
    weak, strong = credit_weights([1200.0, 1800.0], 1.0)
    assert strong < weak
    assert weak == pytest.approx(1.0)


def test_damping_grows_with_the_rating_gap():
    small = credit_weights([1700.0, 1800.0], 1.0)[1]
    large = credit_weights([1200.0, 1800.0], 1.0)[1]
    assert large < small


def test_equal_partners_are_not_damped():
    assert credit_weights([1500.0, 1500.0], 2.0) == [1.0, 1.0]


def test_varsity_loses_less_rating_when_carrying_a_novice():
    """The headline requirement: no hammering for drawing a random novice."""
    shielded = EloParams(k_init=32, k_final=32, k_tau=1, mismatch_damp=2.0)
    plain = EloParams(k_init=32, k_final=32, k_tau=1, mismatch_damp=0.0)
    # Player 1 builds a strong rating, then loses paired with newcomer 2.
    setup = [mk(i, [1, 9], [3, 4], 1.0, date="2024-10-01") for i in range(1, 9)]
    loss = mk(50, [1, 2], [5, 6], 0.0, date="2024-10-02")
    a, _ = run_elo(setup + [loss], shielded)
    b, _ = run_elo(setup + [loss], plain)
    before, _ = run_elo(setup, shielded)
    assert a.get(1) > b.get(1)                 # shielded from the worst of it
    assert a.get(1) < before.get(1)            # but still penalised somewhat


def test_shielding_is_symmetric_across_wins_and_losses():
    """Damping only losses would let strong debaters farm weak partners."""
    params = EloParams(k_init=32, k_final=32, k_tau=1, mismatch_damp=2.0)
    setup = [mk(i, [1, 9], [3, 4], 1.0, date="2024-10-01") for i in range(1, 9)]
    base, _ = run_elo(setup, params)
    win, _ = run_elo(setup + [mk(50, [1, 2], [5, 6], 1.0, date="2024-10-02")], params)
    loss, _ = run_elo(setup + [mk(50, [1, 2], [5, 6], 0.0, date="2024-10-02")], params)
    gain = win.get(1) - base.get(1)
    drop = base.get(1) - loss.get(1)
    assert gain > 0 and drop > 0
    # Both sides are damped by the same factor, so neither dominates.
    plain = EloParams(k_init=32, k_final=32, k_tau=1)
    pw, _ = run_elo(setup + [mk(50, [1, 2], [5, 6], 1.0, date="2024-10-02")], plain)
    pl, _ = run_elo(setup + [mk(50, [1, 2], [5, 6], 0.0, date="2024-10-02")], plain)
    pbase, _ = run_elo(setup, plain)
    assert gain / (pw.get(1) - pbase.get(1)) == pytest.approx(
        drop / (pbase.get(1) - pl.get(1)), rel=1e-6)


def test_novice_still_absorbs_the_learning():
    params = EloParams(k_init=48, k_final=12, k_tau=6, mismatch_damp=2.0)
    setup = [mk(i, [1, 9], [3, 4], 1.0, date="2024-10-01") for i in range(1, 20)]
    state, _ = run_elo(setup + [mk(50, [1, 2], [5, 6], 0.0, date="2024-10-02")], params)
    moved_novice = abs(state.get(2) - BASE_RATING)
    before, _ = run_elo(setup, params)
    moved_varsity = abs(state.get(1) - before.get(1))
    assert moved_novice > moved_varsity


def test_maverick_update_is_not_inflated():
    """Team-size normalisation must not double a solo debater's K."""
    params = EloParams(k_init=32, k_final=32, k_tau=1)
    solo, _ = run_elo([mk(1, [1], [3, 4], 1.0)], params)
    assert solo.get(1) - BASE_RATING == pytest.approx(16.0)  # 32 * (1 - 0.5)


# --- topic / motion imbalance ------------------------------------------------

def test_motion_offset_is_zero_when_disabled():
    assert _motion_offset(0.9, 10, 0.5, 0.0) == 0.0


def test_motion_offset_signs_with_the_lean():
    assert _motion_offset(0.8, 20, 0.5, 2.0) > 0    # motion favoured government
    assert _motion_offset(0.2, 20, 0.5, 2.0) < 0
    assert _motion_offset(0.5, 20, 0.5, 2.0) == pytest.approx(0.0)


def test_motion_offset_shrinks_toward_prior_on_thin_evidence():
    heavy = _motion_offset(0.9, 2, 0.5, 20.0)
    light = _motion_offset(0.9, 2, 0.5, 1.0)
    assert abs(heavy) < abs(light)


def test_lopsided_motion_earns_less_credit():
    """Winning a round where almost everyone won on gov should count for less."""
    plain = EloParams(k_init=32, k_final=32, k_tau=1, motion_shrink=0.0)
    corrected = EloParams(k_init=32, k_final=32, k_tau=1, motion_shrink=1.0)
    # One round, eight rooms, government swept seven of them.
    matches = [mk(i, [i, i + 100], [i + 200, i + 300], 1.0) for i in range(1, 8)]
    matches.append(mk(8, [8, 108], [208, 308], 1.0))
    for m in matches:
        m.round_id = 77
    a, _ = run_elo(matches, plain)
    b, _ = run_elo(matches, corrected)
    assert b.get(1) - BASE_RATING < a.get(1) - BASE_RATING
    assert b.get(1) > BASE_RATING


def test_motion_correction_does_not_change_reported_forecast():
    """The scored prediction must stay ignorant of how the motion broke."""
    plain = EloParams(motion_shrink=0.0)
    corrected = EloParams(motion_shrink=5.0)
    matches = [mk(i, [i, i + 100], [i + 200, i + 300], 1.0) for i in range(1, 6)]
    for m in matches:
        m.round_id = 5
    _, pa = run_elo(matches, plain)
    _, pb = run_elo(matches, corrected)
    assert [p.expected for p in pa] == [pytest.approx(p.expected) for p in pb]


def test_motion_correction_is_leave_one_out():
    """A single-room round has no other evidence, so no correction applies."""
    params = EloParams(k_init=32, k_final=32, k_tau=1, motion_shrink=5.0)
    plain = EloParams(k_init=32, k_final=32, k_tau=1, motion_shrink=0.0)
    one = [mk(1, [1, 2], [3, 4], 1.0)]
    a, _ = run_elo(one, params)
    b, _ = run_elo(one, plain)
    assert a.get(1) == pytest.approx(b.get(1))


# --- per-season snapshots ----------------------------------------------------

def test_season_snapshot_freezes_end_of_season_rating():
    """A debater's 2023 standing is their rating when 2023 ended."""
    params = EloParams(k_init=32, k_final=32, k_tau=1, season_carry=1.0)
    matches = [
        mk(1, [1, 2], [3, 4], 1.0, season=2023, date="2023-10-01"),
        mk(2, [1, 2], [3, 4], 0.0, season=2024, date="2024-10-01"),
    ]
    state, _ = run_elo(matches, params)
    # Won in 2023, lost it back in 2024 - the 2023 snapshot must keep the gain.
    assert state.end_of_season[2023][1] > BASE_RATING
    assert state.end_of_season[2024][1] < state.end_of_season[2023][1]


def test_final_season_is_snapshotted():
    params = EloParams()
    state, _ = run_elo([mk(1, [1, 2], [3, 4], 1.0, season=2025)], params)
    assert 2025 in state.end_of_season


def test_start_of_season_is_recorded_after_regression():
    params = EloParams(k_init=64, k_final=64, k_tau=1, season_carry=0.5)
    matches = [
        mk(1, [1, 2], [3, 4], 1.0, season=2023, date="2023-10-01"),
        mk(2, [1, 2], [3, 4], 1.0, season=2024, date="2024-10-01"),
    ]
    state, _ = run_elo(matches, params)
    ended = state.end_of_season[2023][1]
    began = state.start_of_season[2024][1]
    assert began == pytest.approx(BASE_RATING + (ended - BASE_RATING) * 0.5)


def test_a_season_a_debater_sat_out_does_not_list_them():
    params = EloParams(season_carry=0.5)
    matches = [
        mk(1, [1, 2], [3, 4], 1.0, season=2023, date="2023-10-01"),
        mk(2, [5, 6], [7, 8], 1.0, season=2024, date="2024-10-01"),
    ]
    state, _ = run_elo(matches, params)
    assert 1 not in state.start_of_season.get(2024, {})


def test_season_record_counts_only_that_season():
    params = EloParams()
    matches = [
        mk(1, [1, 2], [3, 4], 1.0, season=2023, date="2023-10-01"),
        mk(2, [1, 2], [3, 4], 1.0, season=2024, date="2024-10-01"),
        mk(3, [1, 2], [3, 4], 0.0, season=2024, date="2024-10-02"),
    ]
    state, _ = run_elo(matches, params)
    assert state.season_games[(2023, 1)] == 1
    assert state.season_games[(2024, 1)] == 2
    assert state.season_wins[(2023, 1)] == pytest.approx(1.0)
    assert state.season_wins[(2024, 1)] == pytest.approx(1.0)


def test_every_season_gets_its_own_snapshot():
    params = EloParams()
    matches = [mk(i, [1, 2], [3, 4], 1.0, season=2020 + i, date=f"{2020+i}-10-01")
               for i in range(1, 5)]
    state, _ = run_elo(matches, params)
    assert sorted(state.end_of_season) == [2021, 2022, 2023, 2024]


# --- hierarchical prior and speaker-point margin ------------------------------

def test_school_prior_pulls_a_newcomer_toward_their_programme():
    """A debater with no record is predicted as their school, not as average."""
    pooled = EloParams(k_init=32, k_final=32, k_tau=1, prior_kappa=10.0)
    schools = {p: "Strong" for p in (1, 2, 3, 4, 5, 6)}
    # 1-4 establish a strong school; 5 & 6 are brand new members of it.
    setup = [mk(i, [1, 2], [7, 8], 1.0, date="2024-10-01") for i in range(1, 12)]
    setup += [mk(20 + i, [3, 4], [7, 8], 1.0, date="2024-10-02") for i in range(1, 12)]
    newbie = mk(99, [5, 6], [7, 8], 1.0, date="2024-10-03")
    _, preds = run_elo(setup + [newbie], pooled, schools=schools)
    _, flat = run_elo(setup + [newbie], EloParams(k_init=32, k_final=32, k_tau=1),
                      schools=schools)
    # The newcomers inherit their programme's standing, so they are expected to
    # win by more than a blank-slate model would say.
    assert preds[-1].expected > flat[-1].expected


def test_school_prior_fades_with_experience():
    params = EloParams(k_init=32, k_final=32, k_tau=1, prior_kappa=5.0)
    schools = {p: "S" for p in (1, 2, 3, 4)}
    many = [mk(i, [1, 2], [3, 4], 0.0, date=f"2024-10-{i:02d}") for i in range(1, 26)]
    state, _ = run_elo(many, params, schools=schools)
    # After 25 rounds their own record dominates any programme-level pull.
    assert state.get(1) < BASE_RATING


def test_prior_kappa_zero_is_a_no_op():
    schools = {1: "A", 2: "A", 3: "B", 4: "B"}
    ms = [mk(i, [1, 2], [3, 4], 1.0, date=f"2024-10-{i:02d}") for i in range(1, 8)]
    a, _ = run_elo(ms, EloParams(prior_kappa=0.0), schools=schools)
    b, _ = run_elo(ms, EloParams(prior_kappa=0.0))
    assert a.rating == b.rating


def test_speaker_margin_shifts_the_update():
    """Winning while being outspoken should count for less than a clean win."""
    params = EloParams(k_init=32, k_final=32, k_tau=1, margin_weight=0.5)
    good = mk(1, [1, 2], [3, 4], 1.0)
    good.margin_z = 2.0          # won the ballot and the speaks
    poor = mk(1, [1, 2], [3, 4], 1.0)
    poor.margin_z = -2.0         # won the ballot but was outspoken
    a, _ = run_elo([good], params)
    b, _ = run_elo([poor], params)
    assert a.get(1) > b.get(1)


def test_margin_does_not_alter_the_scored_forecast():
    """The margin informs the update, never the prediction being graded."""
    m1 = mk(1, [1, 2], [3, 4], 1.0); m1.margin_z = 3.0
    m2 = mk(1, [1, 2], [3, 4], 1.0); m2.margin_z = -3.0
    _, pa = run_elo([m1], EloParams(margin_weight=0.5))
    _, pb = run_elo([m2], EloParams(margin_weight=0.5))
    assert pa[0].expected == pytest.approx(pb[0].expected)
    assert pa[0].actual == pb[0].actual == 1.0


def test_missing_margin_falls_back_to_the_ballot():
    m = mk(1, [1, 2], [3, 4], 1.0)
    assert m.margin_z is None
    a, _ = run_elo([m], EloParams(k_init=32, k_final=32, k_tau=1, margin_weight=0.5))
    b, _ = run_elo([m], EloParams(k_init=32, k_final=32, k_tau=1, margin_weight=0.0))
    assert a.get(1) == pytest.approx(b.get(1))


# --- cold-start machinery ----------------------------------------------------
# Three hooks were added for the low-experience work: a debut seeding, a
# read-only prediction hook, and speaks fusion. Each must be exactly inert when
# switched off, or every before/after comparison built on them is worthless.


def _stream():
    """A plain twelve-round stream between two fixed partnerships.

    WARNING - read this before using it to test a parameter.

    This fixture is deliberately simple, and that makes it silently unable to
    exercise several mechanisms. A test that switches one of them on here will
    PASS while proving nothing, because the mechanism is inert for reasons that
    have nothing to do with the parameter:

      * The same two debaters partner every round, so their ratings never
        diverge and there is no gap for `mismatch_damp` to damp.
      * Every match gets its own `round_id`, so a round is never more than one
        room and the leave-one-out `motion_shrink` correction has no other
        section to learn from.
      * No match is an elimination round and `elim_sections` is 0, so
        `elim_weight` and `elim_depth_exp` never apply.
      * Every match is on the same date, so `time_k` sees no idle days.
      * One season throughout, so `season_carry` never fires.

    All of these were found the hard way: an "is it inert at zero?" test built
    on this stream passed for every parameter, including the ones that were
    genuinely broken. If you are testing a mechanism, build a fixture that can
    actually trigger it - see test_switched_off_mechanisms_are_exactly_inert
    for one of each.
    """
    return [mk(i, (1, 2), (3, 4), 1.0 if i % 3 else 0.0) for i in range(1, 13)]


def test_speaks_are_inert_when_the_fusion_is_off():
    ms = _stream()
    p = EloParams(k_init=40.0, k_final=16.0)
    z = {(m.match_id, pid): 1.5 for m in ms for pid in m.gov + m.opp}
    a, pa = run_elo(ms, p)
    b, pb = run_elo(ms, p, speaks=z)
    assert a.rating == b.rating
    assert [x.expected for x in pa] == [x.expected for x in pb]


def test_debut_hook_is_inert_when_it_returns_the_base_rating():
    ms = _stream()
    p = EloParams()
    a, pa = run_elo(ms, p)
    b, pb = run_elo(ms, p, debut=lambda pid, m, st: BASE_RATING)
    assert a.rating == b.rating
    assert [x.expected for x in pa] == [x.expected for x in pb]


def test_debut_hook_seeds_the_first_appearance():
    ms = _stream()
    seeded = run_elo(ms, EloParams(), debut=lambda pid, m, st: 1700.0 if pid == 1 else 1500.0)[0]
    plain = run_elo(ms, EloParams())[0]
    assert seeded.rating[1] > plain.rating[1]


def test_speaks_fusion_pulls_a_thin_record_toward_its_scores():
    ms = _stream()
    p = EloParams(speak_gamma=200.0, speak_a=1.0, speak_ke=12.0, speak_ks=0.0)
    st, _ = run_elo(ms, p, speaks={(m.match_id, pid): 1.0
                                   for m in ms for pid in m.gov + m.opp})
    # One round in, weight is ke/(1+ke); a debater scoring +1 sd is carried above
    # their raw rating, and a debater with no scores is carried unchanged.
    raw = st.rating[1]
    assert st.speak_adj(1, raw) > raw
    assert st.speak_adj(999, 1500.0) == 1500.0


def test_speaks_weight_decays_with_the_win_record():
    p = EloParams(speak_gamma=200.0, speak_a=1.0, speak_ke=10.0, speak_ks=0.0)
    ms = _stream()
    st, _ = run_elo(ms, p, speaks={(m.match_id, pid): 1.0
                                   for m in ms for pid in m.gov + m.opp})
    st.speak_sum[7], st.speak_n[7] = 1.0, 1
    st.games[7] = 0
    thin = st.speak_adj(7, 1500.0)
    st.games[7] = 100
    thick = st.speak_adj(7, 1500.0)
    assert thin > thick > 1500.0


def test_speak_max_games_confines_the_fusion_to_thin_records():
    p = EloParams(speak_gamma=200.0, speak_a=1.0, speak_ke=1e9, speak_ks=0.0,
                  speak_max_games=20)
    st, _ = run_elo(_stream(), p, speaks={})
    st.speak_sum[5], st.speak_n[5] = 2.0, 2
    st.games[5] = 19
    assert st.speak_adj(5, 1500.0) > 1500.0
    st.games[5] = 20
    assert st.speak_adj(5, 1500.0) == 1500.0


def test_on_predict_sees_state_before_the_update():
    ms = _stream()
    seen = []
    run_elo(ms, EloParams(), on_predict=lambda m, g, o, st, lg: seen.append(
        (m.match_id, st.games.get(1, 0))))
    # The first match is predicted with nobody having any rounds behind them.
    assert seen[0] == (1, 0)
    assert seen[1] == (2, 1)


def test_speak_split_is_zero_sum_between_partners():
    from npdl_elo.ratings import speak_split
    z = {(7, 1): 1.2, (7, 2): -0.4}
    a, b = speak_split((1, 2), z, 7, 0.05)
    assert a + b == pytest.approx(0.0)
    assert a > 0 > b            # the higher scorer moves toward their partner


def test_speak_split_is_silent_without_scores_for_both():
    from npdl_elo.ratings import speak_split
    assert speak_split((1, 2), {(7, 1): 1.0}, 7, 0.05) == [0.0, 0.0]
    assert speak_split((1, 2), {(7, 1): 1.0, (7, 2): 0.0}, 7, 0.0) == [0.0, 0.0]
    assert speak_split((1,), {}, 7, 0.05) == [0.0]


def test_own_z_reads_one_debater_and_bounds_it():
    """_own_z's contract, recorded rather than left accidental.

    Its sibling speak_split refuses the whole pair if EITHER partner is
    missing; _own_z acts on whoever it has. That is deliberate (skipping would
    zero the update instead of degrading to current behaviour) and it is the
    reason the two functions answer the same question differently.
    """
    from npdl_elo.ratings import _own_z
    assert _own_z(None, 7, 1) == 0.0            # no speaks map at all
    assert _own_z({}, 7, 1) == 0.0              # unrecorded round: multiplier 1
    assert _own_z({(7, 1): 0.8}, 7, 1) == 0.8   # bare float passed through
    # (z, weight) form, only produced when load_speaks gets judge_mult != 1.0.
    # The weight is DROPPED, on purpose: a z from a first-time judge scales the
    # update exactly like one from a 200-ballot judge.
    assert _own_z({(7, 1): (0.8, 4.0)}, 7, 1) == 0.8
    # Clamped both ways. The real distribution has a long left tail (min -16.97)
    # and a short right one (max +4.36).
    assert _own_z({(7, 1): 5.0}, 7, 1) == 2.0
    assert _own_z({(7, 1): -17.0}, 7, 1) == -2.0


def test_speak_credit_is_inert_at_zero_and_live_above_it():
    """Both halves, as test_switched_off_mechanisms_are_exactly_inert does.

    That loop cannot cover this one: it calls run_elo without a speaks map, and
    without speaks _own_z returns 0.0 unconditionally, so speak_credit would
    look inert at every value.
    """
    ms = _stream()
    base = EloParams(k_init=32, k_final=32, k_tau=1)
    z = {(m.match_id, pid): (1.5 if pid in (1, 3) else -0.5)
         for m in ms for pid in m.gov + m.opp}
    ref, ref_p = run_elo(ms, base, speaks=z)
    off, off_p = run_elo(ms, dataclasses.replace(base, speak_credit=0.0),
                         speaks=z)
    assert off.rating == ref.rating, "speak_credit=0 is not inert"
    assert [x.expected for x in off_p] == [x.expected for x in ref_p]
    live, _ = run_elo(ms, dataclasses.replace(base, speak_credit=0.25),
                      speaks=z)
    assert live.rating != ref.rating, "speak_credit=0.25 does nothing"


def test_speak_credit_amplifies_a_loss_for_the_better_speaker():
    """The sign question, pinned so the 'credit' story cannot come back.

    `delta` is signed by surprise, not by side, so the multiplier scales the
    MAGNITUDE of the move in whichever direction the result pushes it. The
    debater who spoke well and lost falls FURTHER than their partner. That is
    a confidence weight on the round, not a reward, and if anyone reimplements
    it as a reward this test is what should fail.
    """
    ms = [mk(1, (1, 2), (3, 4), 0.0)]          # gov loses
    z = {(1, 1): 2.0, (1, 2): 0.0, (1, 3): 0.0, (1, 4): 0.0}
    st, _ = run_elo(ms, EloParams(speak_credit=0.25), speaks=z)
    assert st.rating[1] < st.rating[2]
    won, _ = run_elo([mk(1, (1, 2), (3, 4), 1.0)],
                     EloParams(speak_credit=0.25), speaks=z)
    assert won.rating[1] > won.rating[2]       # and gains more on a win


def test_speak_credit_cannot_invert_the_update():
    """The floor at the call site, not the clamp on z, is what prevents this.

    1 + c*z is negative for |c| > 0.5 at a clamped z, which would pay a debater
    for losing. Nothing bounds speak_credit itself, so the guard has to hold at
    a value outside the swept grid.
    """
    ms = _stream()
    # Debater 1 speaks terribly every round; everyone else is average.
    z = {(m.match_id, pid): (-3.0 if pid == 1 else 0.0)
         for m in ms for pid in m.gov + m.opp}
    plain, _ = run_elo(ms, EloParams())
    wild, _ = run_elo(ms, EloParams(speak_credit=1.0), speaks=z)
    # With the floor, debater 1's rounds are discarded, so they sit exactly at
    # the base rating. Without it, 1 + 1.0*(-2) = -1 would move them the wrong
    # way on every round.
    assert wild.rating[1] == pytest.approx(BASE_RATING)
    assert plain.rating[1] != pytest.approx(BASE_RATING)


def test_partner_split_moves_partners_apart_without_moving_the_pair():
    ms = _stream()
    z = {(m.match_id, pid): (1.0 if pid in (1, 3) else -1.0)
         for m in ms for pid in m.gov + m.opp}
    plain, _ = run_elo(ms, EloParams())
    split, _ = run_elo(ms, EloParams(partner_split=0.05), speaks=z)
    # Debater 1 out-scored partner 2 every round, so 1 ends above 2 by more.
    assert (split.rating[1] - split.rating[2]) > (plain.rating[1] - plain.rating[2])
    # The partnership's combined rating is untouched by the split term.
    assert (split.rating[1] + split.rating[2]) == pytest.approx(
        plain.rating[1] + plain.rating[2], abs=1e-6)


def test_judge_weighted_speaks_count_for_more_evidence():
    ms = _stream()
    plain = {(m.match_id, pid): 1.0 for m in ms for pid in m.gov + m.opp}
    heavy = {(m.match_id, pid): (1.0, 2.0) for m in ms for pid in m.gov + m.opp}
    p = EloParams(speak_gamma=200.0, speak_a=1.0, speak_ke=12.0, speak_ks=4.0)
    a, _ = run_elo(ms, p, speaks=plain)
    b, _ = run_elo(ms, p, speaks=heavy)
    assert b.speak_n[1] == pytest.approx(2 * a.speak_n[1])
    # More evidence behind the same z means the fusion trusts it further.
    assert b.speak_adj(1, 1500.0) > a.speak_adj(1, 1500.0)


# --- what gets published -----------------------------------------------------


def test_display_is_the_raw_rating_when_the_fusion_is_off():
    ms = _stream()
    st, _ = run_elo(ms, EloParams())
    for pid in (1, 2, 3, 4):
        assert st.display(pid) == st.rating[pid]


def test_display_is_fused_and_the_carried_rating_is_not():
    ms = _stream()
    z = {(m.match_id, pid): 1.5 for m in ms for pid in m.gov + m.opp}
    p = EloParams(speak_gamma=260.0, speak_a=1.0, speak_ke=12.0, speak_ks=2.0)
    st, _ = run_elo(ms, p, speaks=z)
    # Everyone scored well above the field, so every published figure is lifted
    # while the result-driven number underneath is untouched.
    assert all(st.display(pid) > st.rating[pid] for pid in (1, 2, 3, 4))
    plain, _ = run_elo(ms, EloParams(**{**dataclasses.asdict(p), "speak_a": 0.0}),
                       speaks=z)
    assert st.rating == plain.rating


def test_season_snapshots_and_peak_hold_display_values():
    a = mk(1, (1, 2), (3, 4), 1.0, season=2023, date="2023-10-01")
    b = mk(2, (1, 2), (3, 4), 1.0, season=2024, date="2024-10-01")
    z = {(m.match_id, pid): 2.0 for m in (a, b) for pid in m.gov + m.opp}
    p = EloParams(speak_gamma=260.0, speak_a=1.0, speak_ke=12.0, speak_ks=0.5)
    st, _ = run_elo([a, b], p, speaks=z)
    # A season table showing raw numbers beside an all-time table showing fused
    # ones would disagree with itself for the same debater.
    assert st.end_of_season[2023][1] != pytest.approx(1500.0)
    assert st.end_of_season[2023][1] > 1500.0
    assert st.peak[1] >= st.display(1) - 1e-9


def test_sos_records_who_was_actually_faced():
    ms = [mk(1, (1, 2), (3, 4), 1.0)]
    st, _ = run_elo(ms, EloParams())
    # Everyone starts level, so one round against the base rating is recorded
    # for all four. publish.strength_of_schedule is the consumer.
    assert st.sos_n[1] == 1
    assert st.sos_sum[1] == pytest.approx(BASE_RATING)


def test_elim_depth_is_inert_at_zero():
    a = mk(1, (1, 2), (3, 4), 1.0, is_elim=1)
    a.elim_sections = 4
    b = mk(2, (1, 2), (3, 4), 1.0, is_elim=1)
    x, _ = run_elo([a], EloParams(elim_weight=0.5))
    y, _ = run_elo([b], EloParams(elim_weight=0.5, elim_depth_exp=0.0))
    assert x.rating == y.rating


def test_a_later_elim_counts_for_more_than_an_earlier_one():
    """Depth comes from rooms, so it works for any break size - triple octos
    through to a final - without relying on a round label."""
    def one(sections):
        m = mk(1, (1, 2), (3, 4), 1.0, is_elim=1)
        m.elim_sections = sections
        st, _ = run_elo([m], EloParams(elim_weight=1.0, elim_depth_exp=0.5))
        return st.rating[1] - BASE_RATING
    final, semis, octos, triple = one(1), one(2), one(8), one(32)
    assert final > semis > octos > triple > 0


def test_switched_off_mechanisms_are_exactly_inert():
    """Each shipped-off parameter must change nothing at 0, and still work above it.

    The hot loop short-circuits these rather than evaluating them against zero,
    so both halves need pinning: the off case must be bit-identical to the
    engine that never had the mechanism, and the on case must still move.
    """
    base = EloParams(k_init=32, k_final=32, k_tau=1)
    # _stream() keeps the same two partners together every round, so their
    # ratings never diverge and there is no gap for damping to act on. Mismatch
    # damping needs a stream that actually builds one: debater 1 earns a rating
    # alongside 9, then turns up with an untouched partner.
    mismatch = ([mk(i, [1, 9], [3, 4], 1.0, date="2024-10-01") for i in range(1, 9)]
                + [mk(50, [1, 2], [5, 6], 0.0, date="2024-10-02")])
    # The motion offset is leave-one-out across the sections of one round, and
    # _stream() gives every match its own round, so it needs a multi-room round.
    motion = [mk(i, [i, i + 100], [i + 200, i + 300], 1.0) for i in range(1, 8)]
    for _m in motion:
        _m.round_id = 77
    # Rust is measured in days idle, so the stream has to span some.
    rusty = [mk(i, (1, 2), (3, 4), 1.0 if i % 3 else 0.0,
                date=f"2024-{(i % 11) + 1:02d}-01") for i in range(1, 13)]
    # Depth is normalised at semis, so it only bites in a round that is both an
    # elim and not two rooms wide.
    elims = [mk(i, (1, 2), (3, 4), 1.0 if i % 3 else 0.0, is_elim=1)
             for i in range(1, 13)]
    for _m in elims:
        _m.elim_sections = 4
    for name, on, ms in (("mismatch_damp", 2.0, mismatch),
                         ("motion_shrink", 25.0, motion),
                         ("time_k", 0.3, rusty),
                         ("elim_depth_exp", 0.5, elims)):
        ref, ref_p = run_elo(ms, base)
        off, off_p = run_elo(ms, dataclasses.replace(base, **{name: 0.0}))
        assert off.rating == ref.rating, f"{name}=0 is not inert"
        assert [x.expected for x in off_p] == [x.expected for x in ref_p]
        live, _ = run_elo(ms, dataclasses.replace(base, **{name: on}))
        assert live.rating != ref.rating, f"{name}={on} does nothing"


def test_flat_partner_alpha_is_the_plain_mean():
    """At 0.5 team_strength must be the mean, and the fast path must not
    reorder the arithmetic away from alpha*hi + (1-alpha)*lo."""
    assert team_strength([1400.0, 1800.0], 0.5) == 0.5 * 1800.0 + 0.5 * 1400.0
    assert team_strength([1800.0, 1400.0], 0.5) == team_strength([1400.0, 1800.0], 0.5)
    # Above 0.5 the stronger partner is weighted up.
    assert team_strength([1400.0, 1800.0], 0.8) > team_strength([1400.0, 1800.0], 0.5)


def test_credit_weights_shortcut_matches_the_function():
    """The hot loop substitutes a shared ones-tuple when damping is off."""
    from npdl_elo.ratings import _ones
    for n in (1, 2):
        assert list(_ones(n)) == credit_weights([1500.0] * n, 0.0)


def test_the_ones_shortcut_survives_an_oversized_entry():
    """Tabroom links debaters to entries through speaker points, so a
    partnership that substituted a member arrives as a three- or four-person
    entry. Parli tops out at three; policy has four-person entries, and a
    fixed-length table indexed by team size raised IndexError on them.
    """
    from npdl_elo.ratings import _ones
    for n in (3, 4, 5, 12):
        assert list(_ones(n)) == credit_weights([1500.0] * n, 0.0) == [1.0] * n


# --- the per-round record ----------------------------------------------------

def test_round_records_sum_to_the_final_rating():
    """A career's rounds must add up to the rating shown at the top of it.

    This is the property that was broken: the profile page derived deltas from
    a second copy of the arithmetic, so the history and the headline rating
    disagreed by a mean of 7.4 points.
    """
    ms = [mk(i, (1, 2), (3, 4), 1.0 if i % 3 else 0.0,
             season=2023 + (i > 6), date=f"{2023 + (i > 6)}-10-{i:02d}")
          for i in range(1, 13)]
    params = EloParams(k_init=48, k_final=16, k_tau=8, season_carry=1.15,
                       margin_weight=0.0)
    st, _ = run_elo(ms, params, record_rounds=True)
    assert st.rounds
    acc = {}
    for r in st.rounds:
        acc[r.person_id] = acc.get(r.person_id, BASE_RATING) + r.carry + r.delta
    for pid, total in acc.items():
        assert total == pytest.approx(st.rating[pid], abs=1e-9), pid


def test_round_records_are_continuous_across_the_season_boundary():
    """Each round must start where the previous one left off, once the
    between-season regression is accounted for. season_carry above 1 moves a
    rating outside any round, so a record that omitted it would not add up."""
    ms = [mk(i, (1, 2), (3, 4), 1.0, season=2023 + (i > 3),
             date=f"{2023 + (i > 3)}-10-{i:02d}") for i in range(1, 7)]
    st, _ = run_elo(ms, EloParams(k_init=48, k_final=16, k_tau=8,
                                  season_carry=1.15), record_rounds=True)
    seen = {}
    carried = 0
    for r in st.rounds:
        prev = seen.get(r.person_id)
        if prev is not None:
            assert r.rating_before - r.carry == pytest.approx(prev, abs=1e-9)
        if r.carry:
            carried += 1
        seen[r.person_id] = r.rating_after
    assert carried, "no season regression was recorded, so this proves nothing"


def test_recording_rounds_does_not_change_the_ratings():
    """The record is an observation, not a participant."""
    ms = _stream()
    p = EloParams(k_init=32, k_final=32, k_tau=1, speak_gamma=260.0, speak_a=1.0)
    a, pa = run_elo(ms, p)
    b, pb = run_elo(ms, p, record_rounds=True)
    assert a.rating == b.rating
    assert [x.expected for x in pa] == [x.expected for x in pb]
    assert not a.rounds and b.rounds


def test_round_record_reports_the_side_and_opponents_faced():
    st, _ = run_elo([mk(1, (1, 2), (3, 4), 1.0)], EloParams(), record_rounds=True)
    by_pid = {r.person_id: r for r in st.rounds}
    assert by_pid[1].side == "G" and by_pid[3].side == "O"
    # Everyone starts level, so each side faced the base rating.
    assert by_pid[1].opp_mean == pytest.approx(BASE_RATING)
    # The winning side gained, the losing side lost.
    assert by_pid[1].delta > 0 and by_pid[3].delta < 0


def test_judge_parli_weight_does_nothing_while_its_gate_is_shut():
    """The shipped params set judge_parli_weight to 3.0, and it is unreachable.

    It is only read inside `if judge_exp_weight:`, which ships at 0.0, so the
    3.0 in elo_params.json has never moved a published number. Pinned so that
    the day someone opens the gate, they find out here that this value starts
    doing something.
    """
    ms = _stream()
    shut = EloParams(k_init=32, k_final=32, k_tau=1, judge_exp_weight=0.0)
    a, _ = run_elo(ms, shut)
    b, _ = run_elo(ms, dataclasses.replace(shut, judge_parli_weight=8.0))
    assert a.rating == b.rating, "judge_parli_weight moved a rating with its gate shut"

    # With the gate open it must actually bite, or the parameter is simply dead.
    # judge_exp / judge_exp_format are per-match, so the stream needs them set.
    live = [mk(i, (1, 2), (3, 4), 1.0 if i % 3 else 0.0) for i in range(1, 13)]
    for _m in live:
        _m.judge_exp, _m.judge_exp_format = 40.0, 30.0
    open_gate = dataclasses.replace(shut, judge_exp_weight=0.3)
    c, _ = run_elo(live, open_gate)
    d, _ = run_elo(live, dataclasses.replace(open_gate, judge_parli_weight=8.0))
    assert c.rating != d.rating, "gate open but judge_parli_weight still inert"


def test_expected_saturates_instead_of_overflowing():
    """A diverged rating must score badly, not crash the search.

    `10 ** (d / SCALE)` overflows float64 past d ~ 300*SCALE. A hyperparameter
    search visits divergent configurations, and an OverflowError there kills the
    whole run rather than scoring that one draw badly - which is exactly what
    happened on the first GPU verification run.
    """
    from npdl_elo.ratings import expected
    # expected() returns P(gov wins), so a diverged OPPONENT saturates to 0.
    assert expected(1500.0, 1e9, 0.0) == 0.0
    assert expected(1e9, 1500.0, 0.0) == 1.0
    assert expected(float("inf"), 1500.0, 0.0) == 1.0
    assert expected(1500.0, float("inf"), 0.0) == 0.0
    assert expected(1500.0, 1500.0, 1e9) == 1.0      # side_adv can diverge too
    # unchanged where it was already computable
    assert expected(1600.0, 1500.0, 0.0) == pytest.approx(0.6400649998)
    assert expected(1500.0, 1500.0, 0.0) == 0.5


def test_absence_does_not_inflate_an_amplifying_carry():
    """Nine years away must not multiply a rating by 1.3**9.

    season_carry above 1 amplifies the deviation from the mean, because debaters
    improve over a summer. Compounding that over seasons a debater did not
    compete produced the LD all-time number one: 1706.5 at the end of 2016, no
    rounds for nine seasons, back in 2025 rated 3690.3 on a 53.7% career win
    rate. Absence is not evidence of improvement.
    """
    params = EloParams(k_init=64, k_final=64, k_tau=1, season_carry=1.3)
    first = [mk(1, [1, 2], [3, 4], 1.0, season=2013, date="2013-10-01")]
    # Somebody else keeps the league running for nine seasons.
    filler = [mk(i + 10, [5, 6], [7, 8], 1.0, season=2013 + i, date=f"{2013+i}-10-01")
              for i in range(1, 10)]
    ret = [mk(99, [1, 2], [3, 4], 1.0, season=2022, date="2022-10-01")]
    seen = {}
    run_elo(first + filler + ret, params, predict_from="0000",
            on_predict=lambda m, g, o, st, lg: seen.setdefault(m.match_id, st.get(1)))
    solo, _ = run_elo(first, params)
    earned = solo.get(1) - BASE_RATING
    # One summer's worth of carry, not nine.
    assert seen[99] - BASE_RATING == pytest.approx(earned * 1.3, rel=1e-6)


def test_a_regressing_carry_still_compounds_over_an_absence():
    """Below 1 the carry decays toward the prior, and a longer gap should decay
    further - that direction is the whole point of regressing."""
    params = EloParams(k_init=64, k_final=64, k_tau=1, season_carry=0.5)
    first = [mk(1, [1, 2], [3, 4], 1.0, season=2013, date="2013-10-01")]
    filler = [mk(i + 10, [5, 6], [7, 8], 1.0, season=2013 + i, date=f"{2013+i}-10-01")
              for i in range(1, 4)]
    ret = [mk(99, [1, 2], [3, 4], 1.0, season=2016, date="2016-10-01")]
    seen = {}
    run_elo(first + filler + ret, params, predict_from="0000",
            on_predict=lambda m, g, o, st, lg: seen.setdefault(m.match_id, st.get(1)))
    solo, _ = run_elo(first, params)
    earned = solo.get(1) - BASE_RATING
    assert seen[99] - BASE_RATING == pytest.approx(earned * 0.5 ** 3, rel=1e-6)


# --- K shrinks as a rating gets high ----------------------------------------
#
# The round-count decay cannot tell a genuinely strong debater from one riding a
# short streak, because both are early in their career. A rating-linked damp
# acts only at the top of the scale, the way USCF and FIDE drop K in bands.
# Measured on parli it IMPROVES held-out log loss (0.63553 -> 0.63423) while
# cutting short records in the all-time top 50 from 25 to 17, so it is not a
# trade of accuracy for tidiness.

def _state_with(**kw):
    from npdl_elo.ratings import EloState, EloParams
    return EloState(EloParams(**kw))


def test_rating_damp_is_off_by_default():
    from npdl_elo.ratings import EloParams
    assert EloParams().k_rating_tau == 0.0


def test_no_damping_below_the_threshold():
    s = _state_with(k_init=100.0, k_final=100.0, k_rating_r0=1900.0,
                    k_rating_tau=250.0)
    s.rating[7] = 1500.0
    assert s.k_for(7) == pytest.approx(100.0)


def test_k_halves_one_tau_above_the_threshold():
    s = _state_with(k_init=100.0, k_final=100.0, k_rating_r0=1900.0,
                    k_rating_tau=250.0)
    s.rating[7] = 1900.0 + 250.0
    assert s.k_for(7) == pytest.approx(50.0)


def test_damping_is_monotone_in_rating():
    s = _state_with(k_init=100.0, k_final=100.0, k_rating_r0=1600.0,
                    k_rating_tau=250.0)
    seen = []
    for r in (1600.0, 1700.0, 1900.0, 2100.0, 2400.0):
        s.rating[7] = r
        seen.append(s.k_for(7))
    assert seen == sorted(seen, reverse=True)
    assert seen[0] > seen[-1]


def test_tau_zero_disables_it_entirely():
    s = _state_with(k_init=100.0, k_final=100.0, k_rating_r0=1600.0,
                    k_rating_tau=0.0)
    s.rating[7] = 2400.0
    assert s.k_for(7) == pytest.approx(100.0)


def _two_season_matches():
    """Debaters 1-2 compete only in 2024; 3-4 carry on into 2025."""
    out = []
    for i in range(1, 9):
        out.append(Match(i, tourn_id=i, event_id=1, round_id=i, season=2024,
                         date="2024-10-01", division="open", is_elim=0,
                         n_ballots=1, field_size=32, margin_z=None,
                         judge_exp=30.0, judge_exp_format=15.0, gov_score=1.0,
                         gov=(1, 2), opp=(3, 4), sort_key=f"a{i}"))
    for i in range(9, 17):
        out.append(Match(i, tourn_id=i, event_id=1, round_id=i, season=2025,
                         date="2025-10-01", division="open", is_elim=0,
                         n_ballots=1, field_size=32, margin_z=None,
                         judge_exp=30.0, judge_exp_format=15.0, gov_score=1.0,
                         gov=(3, 4), opp=(5, 6), sort_key=f"b{i}"))
    return out


def test_glicko_final_state_is_frozen_at_the_last_round():
    """rd must not keep inflating for a debater who stopped competing.

    The season bump raises rd for everyone who has ever played, every season, so
    the live state answers "would they still be this good today". A leaderboard
    asks "how good were they", and ranking on the aged value buried a 2018
    debater 2,456th. run_glicko therefore returns both.
    """
    from npdl_elo.ratings import run_glicko, GlickoParams
    matches = _two_season_matches()
    live, _, final, _ = run_glicko(matches, GlickoParams())
    quitter = 1          # only competes in the first season
    stayer = 3           # competes in both
    assert final[quitter].phi <= live[quitter].phi, (
        "the frozen rd must not exceed the aged one")
    assert final[quitter].phi < live[quitter].phi, (
        "a debater who stopped should have been aged, so freezing must differ")
    # Someone still active is unaffected by the freeze.
    assert final[stayer].phi == pytest.approx(live[stayer].phi)
