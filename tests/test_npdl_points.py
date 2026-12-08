"""Reproduce the NPDL calculator's own arithmetic (docs/npdl/calculator.js)
and the rules it stands in for (docs/npdl/article-xxi-xxii.txt).

Every hand-built case below was worked out by hand against the calculator's
own formulas, the same way a human filling in parliamentarydebate.org/calculator
would. Where a test exercises `calc_tournament_points` directly, the inputs
are exactly the calculator's own input boxes (see that function's docstring).
"""
from __future__ import annotations

import pytest

from npdl_elo.npdl_points import (
    CHSSA_LEAGUE_RECORD_POINTS,
    ELIM_POINTS_TABLE,
    ELIM_SIZE,
    EligibilityFacts,
    Walkovers,
    break_percentage_penalty,
    calc_tournament_points,
    chssa_league_points,
    classify_tournament_kind,
    compute_points_floor,
    eligible_field_count,
    elim_points_row,
    hidden_elim_kind,
    in_offseason,
    invitational_eligible,
    invitational_points,
    is_chssa_league,
    prelim_adjustment,
    prelim_record_points,
    qualifier_points,
    rank_by_score,
    same_school,
    school_points,
    season_total,
    toc_points,
    walkover_adjustment,
)


# =============================================================================
# XXI.2.B: every row of the Elim Points Table.
# =============================================================================

@pytest.mark.parametrize("field_size, expected_min", [
    (0, 0), (9, 0), (10, 10), (11, 10), (12, 12), (13, 12), (14, 14),
    (16, 14), (17, 17), (19, 17), (20, 20), (22, 20), (23, 23), (27, 23),
    (28, 28), (32, 28), (33, 33), (38, 33), (39, 39), (45, 39), (46, 46),
    (54, 46), (55, 55), (64, 55), (65, 65), (77, 65), (78, 78), (91, 78),
    (92, 92), (109, 92), (110, 110), (129, 110), (130, 130), (154, 130),
    (155, 155), (183, 155), (184, 184), (218, 184), (219, 219), (500, 219),
])
def test_elim_points_row_picks_the_right_bracket(field_size, expected_min):
    """Every boundary of the 19-row table, both edges of every band."""
    assert elim_points_row(field_size)[0] == expected_min


def test_elim_points_table_champion_column_is_monotonic():
    """Sanity check on the table itself: more teams always means more points
    for winning it, per XXI.2.B."""
    champion_points = [row[7] for row in ELIM_POINTS_TABLE]
    assert champion_points == sorted(champion_points)


# =============================================================================
# XXI.2.D: every band of the break-percentage penalty.
# =============================================================================

@pytest.mark.parametrize("pct, penalty", [
    (0.0, 6), (4.7, 6), (4.8, 5), (6.6, 5), (6.7, 4), (9.4, 4), (9.5, 3),
    (13.4, 3), (13.5, 2), (18.9, 2), (19.0, 1), (26.8, 1), (26.9, 0), (100.0, 0),
])
def test_break_percentage_penalty_bands(pct, penalty):
    assert break_percentage_penalty(pct) == penalty


# =============================================================================
# XXI.2.E: the number-of-prelims adjustment.
# =============================================================================

@pytest.mark.parametrize("num_prelims, adjustment", [
    (3, -6), (4, -3), (5, 0), (6, 1), (7, 3), (8, 3), (12, 3), (2, 0),
])
def test_prelim_adjustment_bands(num_prelims, adjustment):
    assert prelim_adjustment(num_prelims) == adjustment


# =============================================================================
# XXI.3.A: non-breaking prelim record points.
# =============================================================================

@pytest.mark.parametrize("wins, losses, points", [
    (2, 1, 4), (3, 0, 8), (3, 1, 7), (4, 0, 11), (3, 2, 4), (4, 1, 10),
    (5, 0, 14), (4, 2, 6), (5, 1, 12), (6, 0, 16),
    # Not in the article's table: losing, even, or unlisted records score 0.
    (1, 0, 0), (2, 0, 0), (0, 1, 0), (2, 2, 0), (1, 3, 0), (7, 0, 0),
])
def test_prelim_record_points_table(wins, losses, points):
    assert prelim_record_points(wins, losses) == points


# =============================================================================
# calc_tournament_points: literal calculator.js reproductions.
# =============================================================================

def test_calc_basic_break_no_penalties():
    """Open 30 + novice 10 = 40 -> row(39); quarters; break% 53% -> no
    penalty; 5 prelims -> no adjustment; no walkovers."""
    r = calc_tournament_points(
        open_field_size=30, novice_field_size=10, first_elim_size=16,
        elim_reached=4, number_of_prelims_adjustment=0, prelim_record_value=4,
        lowest_breaking=0,
    )
    assert r.unadjusted_elim_points == 11
    assert r.combined_field_size == 40
    assert r.break_percentage_penalty == 0
    assert r.points == 11
    assert r.top_third == "N/A"          # non-zero prelim_record_value
    assert r.zeroed_reason is None


def test_calc_did_not_break_uses_prelim_record_value():
    r = calc_tournament_points(
        open_field_size=50, novice_field_size=0, first_elim_size=0,
        elim_reached=8, number_of_prelims_adjustment=99, prelim_record_value=8,
        lowest_breaking=0, got_walked_over=2, walked_over_others=-2, closeout=-3,
    )
    assert r.points == 8   # DNB overrides every adjustment, per calculator.js


def test_calc_top_third_yes_keeps_points():
    """Open 90, octos (bracket 16) with a losing/even record; the first elim
    (16 teams) is inside the top third of 90 (30), so points stand."""
    r = calc_tournament_points(
        open_field_size=90, novice_field_size=0, first_elim_size=16,
        elim_reached=3, number_of_prelims_adjustment=0, prelim_record_value=0,
        lowest_breaking=0,
    )
    assert ELIM_SIZE[3] == 16
    assert r.top_third == "Yes"
    assert r.unadjusted_elim_points == 11        # row(78) octos column
    assert r.break_percentage_penalty == 2       # 16/90=17.8% -> band [13.5,19)
    assert r.points == 9
    assert r.zeroed_reason is None


def test_calc_top_third_no_zeroes_points():
    """Open 20, quarters (bracket 8) with a losing/even record; the first
    elim (8 teams) is NOT inside the top third of 20 (6.67), so it zeroes."""
    r = calc_tournament_points(
        open_field_size=20, novice_field_size=0, first_elim_size=8,
        elim_reached=4, number_of_prelims_adjustment=0, prelim_record_value=0,
        lowest_breaking=0,
    )
    assert r.top_third == "No"
    assert r.points == 0
    assert r.zeroed_reason == "XXI.2.C: broke outside the top third with a losing/even record"


def test_calc_floor_raises_a_bad_break():
    """Combined 50 -> row(46); doubles; 3 prelims (-6 penalty) drives raw
    points negative, and the floor (from XXI.3.B) pulls it back up."""
    r = calc_tournament_points(
        open_field_size=50, novice_field_size=0, first_elim_size=32,
        elim_reached=2, number_of_prelims_adjustment=-6, prelim_record_value=8,
        lowest_breaking=2,
    )
    assert r.unadjusted_elim_points == 4
    assert r.break_percentage_penalty == 0     # 32/50=64% -> band [26.9,] -> 0
    assert r.points == 2
    assert r.floored is True


def test_calc_walkovers_and_closeout_sum_directly():
    """Semis at a 30-team field; break 8/30=26.7% -> band [19,26.9) -> penalty
    1; one same-school walkover-received (+2), one walked-over (-2), and one
    closeout (-3) net -3."""
    r = calc_tournament_points(
        open_field_size=30, novice_field_size=0, first_elim_size=8,
        elim_reached=5, number_of_prelims_adjustment=0, prelim_record_value=8,
        lowest_breaking=0, got_walked_over=2, walked_over_others=-2, closeout=-3,
    )
    assert r.unadjusted_elim_points == 13
    assert r.break_percentage_penalty == 1
    assert r.points == 9


def test_calc_five_schools_no_zeroes_everything():
    r = calc_tournament_points(
        open_field_size=40, novice_field_size=0, first_elim_size=8,
        elim_reached=3, number_of_prelims_adjustment=3, prelim_record_value=8,
        lowest_breaking=0, five_schools=False,
    )
    assert r.points == 0
    assert r.zeroed_reason == "XXI.1.D: fewer than 5 schools"


def test_calc_small_open_field_zeroes_even_with_novice_added():
    r = calc_tournament_points(
        open_field_size=8, novice_field_size=20, first_elim_size=4,
        elim_reached=3, number_of_prelims_adjustment=0, prelim_record_value=8,
        lowest_breaking=0,
    )
    assert r.points == 0
    assert r.zeroed_reason == "XXI.1.D: open field under 10 teams"


# =============================================================================
# invitational_points: the rule-level API (real facts, not calculator boxes).
# =============================================================================

def test_invitational_points_matches_the_hand_calculation():
    result = invitational_points(
        open_field_size=30, novice_field_size=10, first_elim_size=16,
        elim_reached=4, num_prelims=5, prelim_wins=3, prelim_losses=2,
        points_floor=0,
    )
    assert result.points == 11
    assert result.rule_notes["prelim_adjustment_xxi_2_e"] == 0
    assert result.rule_notes["prelim_record_points_xxi_3_a"] == 4


def test_invitational_points_applies_walkovers_object():
    result = invitational_points(
        open_field_size=30, novice_field_size=0, first_elim_size=8,
        elim_reached=5, num_prelims=5, prelim_wins=3, prelim_losses=0,
        points_floor=0,
        walkovers=Walkovers(got_walked_over=2, walked_over_others_times=1, closeouts=1),
    )
    # XXI.5.C in points, not counts: +4 bonus, -2 penalty, -3 closeout = -1,
    # two more than the -3 a bare count of walkover bonuses would give.
    assert result.points == 11
    assert result.rule_notes["walkover_adjustment_xxi_5_c"] == -1


def test_walkovers_as_adjustment():
    """XXI.5.C: two bonuses (+4), one penalty (-2), one closeout (-3). The
    counts are turned into points here; `walkover_adjustment` itself takes
    the points already signed, as the calculator's three boxes do."""
    assert Walkovers(got_walked_over=2, walked_over_others_times=1,
                      closeouts=1).as_adjustment() == -1
    assert walkover_adjustment(4, -2, -3) == -1


# =============================================================================
# XXI.4.A: the NPDL Tournament of Champions.
# =============================================================================

def test_toc_points_full_run_to_champion():
    points = toc_points(
        prelim_ballots_won=10, broke=True, elim_wins=3, champion=True,
        open_field_size=40, first_elim_size=8,
    )
    # 2*10 + 2 (broke) - 1 (break% 20% -> band [19,26.9)) + 4*3 + 2 (champion)
    assert points == 35


def test_toc_points_never_negative():
    assert toc_points(
        prelim_ballots_won=0, broke=True, elim_wins=0, champion=False,
        open_field_size=100, first_elim_size=2,
    ) == 0


def test_toc_points_no_break_skips_the_bonus_but_still_pays_the_penalty():
    """XXI.4.A: "Break percentage penalties shall be the same as for
    invitationals (see 2.D)", and 2.D charges every team at the tournament.
    8 points of ballots, no break bonus, less the 1-point penalty for a
    20 percent break (8 of 40)."""
    assert toc_points(
        prelim_ballots_won=4, broke=False, elim_wins=0, champion=False,
        open_field_size=40, first_elim_size=8,
    ) == 7


# =============================================================================
# XXI.4.B: CHSSA member-league tournaments.
# =============================================================================

@pytest.mark.parametrize("wins, losses, points", [
    (2, 1, 2), (3, 0, 5), (3, 1, 4), (4, 0, 9), (1, 3, 0), (2, 2, 0),
])
def test_chssa_league_points(wins, losses, points):
    assert chssa_league_points(wins, losses) == points
    assert CHSSA_LEAGUE_RECORD_POINTS.get((wins, losses), 0) == points


@pytest.mark.parametrize("name, expected", [
    ("CFL Fall League Day #2", True),
    ("Golden Gate GGSA Qualifier", True),
    ("SVFL Kern Round 3", True),
    ("Cal Parli Invitational", False),
    ("NPDL Tournament of Champions", False),
])
def test_is_chssa_league(name, expected):
    assert is_chssa_league(name) is expected


# =============================================================================
# XXI.4.C: CHSSA state qualifiers / OSAA districts.
# =============================================================================

@pytest.mark.parametrize("role, entries, points, counts_toward_toc", [
    ("alternate", 20, 4, False), ("alternate", 19, 0, False),
    ("qualifier", 10, 8, False), ("qualifier", 9, 0, False),
    ("unknown", 100, 0, False),
])
def test_qualifier_points(role, entries, points, counts_toward_toc):
    assert qualifier_points(role, entries) == (points, counts_toward_toc)


# =============================================================================
# Tournament-kind classification (routes to XXI.4 vs the ordinary XXI.1 path).
# =============================================================================

@pytest.mark.parametrize("name, kind", [
    ("NPDL Tournament of Champions", "toc"),
    ("NPDL TOC 2026", "toc"),
    ("CHSSA State Qualifier - Southern Section", "qualifier"),
    ("OSAA District 4 Championships", "qualifier"),
    # A league name no longer routes to XXI.4.B on its own; see
    # classify_tournament_kind for the sheet evidence.
    ("CFL Fall League Day #1", "invitational"),
    ("Cal Parli Invitational", "invitational"),
    ("Jack Howe Memorial Invitational", "invitational"),
])
def test_classify_tournament_kind(name, kind):
    assert classify_tournament_kind(name) == kind


# =============================================================================
# XXI.1: eligibility.
# =============================================================================

@pytest.mark.parametrize("date_str, expected", [
    ("2026-07-04", True), ("2026-06-01", True), ("2026-08-31", True),
    ("2026-12-24", True), ("2026-12-31", True), ("2027-01-02", True),
    ("2026-12-23", False), ("2027-01-03", False), ("2026-09-15", False),
    (None, False), ("", False),
])
def test_in_offseason(date_str, expected):
    assert in_offseason(date_str) is expected


def _facts(**overrides):
    base = dict(
        division="open", is_invitational=True, open_schools=8, open_teams=16,
        num_prelims=5, team_size=2, start_date="2026-10-15", host_kind="school",
        announced_in_time=True,
    )
    base.update(overrides)
    return EligibilityFacts(**base)


@pytest.mark.parametrize("overrides, reason_prefix", [
    ({"division": "novice"}, "XXI.1.A"),
    ({"team_size": 1}, "XXI.1.G"),
    ({"start_date": "2026-07-01"}, "XXI.1.H"),
    ({"is_invitational": False}, "XXI.1.B/C"),
    ({"open_schools": 4}, "XXI.1.D"),
    ({"open_teams": 9}, "XXI.1.D"),
    ({"num_prelims": 2}, "XXI.1.D"),
    ({"announced_in_time": False}, "XXI.1.F"),
    ({"host_kind": None}, "XXI.1.I"),
])
def test_invitational_eligible_rejections(overrides, reason_prefix):
    eligible, reason = invitational_eligible(_facts(**overrides))
    assert eligible is False
    assert reason.startswith(reason_prefix)


def test_invitational_eligible_passes():
    eligible, reason = invitational_eligible(_facts())
    assert eligible is True
    assert reason == "eligible"


def test_eligible_field_count_drops_two_plus_forfeits():
    entries = [
        {"prelim_forfeits": 0}, {"prelim_forfeits": 2},
        {"prelim_forfeits": 1}, {"prelim_forfeits": 3},
    ]
    assert eligible_field_count(entries) == 2


def test_hidden_elim_kind():
    assert hidden_elim_kind(True) == "elim"
    assert hidden_elim_kind(False) == "prelim"


# =============================================================================
# XXI.5.G: same-school detection (walkovers/closeouts).
# =============================================================================

@pytest.mark.parametrize("a, b, expected", [
    (("Lynbrook", "Lynbrook"), ("Lynbrook", "Homestead"), True),
    (("Menlo-Atherton", "Menlo-Atherton"), ("Saratoga", "Saratoga"), False),
    ((None, "Mitty"), ("Mitty", None), True),
    ((None, None), ("Mitty", "Mitty"), False),
])
def test_same_school(a, b, expected):
    assert same_school(a, b) is expected


# =============================================================================
# XXI.3.B.2: the points floor.
# =============================================================================

def test_compute_points_floor_uses_worst_winning_breaking_record():
    # (2, 3) is a losing record and is excluded; (3, 0) -> 8, (4, 1) -> 10.
    assert compute_points_floor([(3, 0), (4, 1), (2, 3)]) == 8


def test_compute_points_floor_empty_is_zero():
    assert compute_points_floor([]) == 0


# =============================================================================
# XXI.7 / XXI.8: season totals and ranking.
# =============================================================================

def test_season_total_top_five_weighted():
    assert season_total([10, 8, 6, 4, 2]) == 22.2


def test_season_total_fewer_than_five_tournaments():
    assert season_total([5, 3, 1]) == 8.3


def test_season_total_drops_everything_past_the_best_five():
    assert season_total([10, 10, 10, 10, 10, 10, 10]) == season_total([10] * 5)


def test_rank_by_score_ties_share_and_skip():
    ranks = rank_by_score({"a": 10, "b": 10, "c": 5})
    assert ranks == {"a": 1, "b": 1, "c": 3}


def test_rank_by_score_strict_order():
    ranks = rank_by_score({"a": 30, "b": 20, "c": 10})
    assert ranks == {"a": 1, "b": 2, "c": 3}


# =============================================================================
# XXI.9: school points (unweighted, hybrids at half value).
# =============================================================================

def test_school_points_sums_unweighted_with_hybrid_half_value():
    assert school_points([(10, 1.0), (6, 0.5), (4, 1.0)]) == 17.0
