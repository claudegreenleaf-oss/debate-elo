"""Development curves (roadmap 2.5): percentile bands by round count."""
from __future__ import annotations

from npdl_elo import curves


def _careers(n, base=1500.0, spread=1.0):
    """n careers, each MAX_ROUNDS long, ratings fanned out by career index so
    the percentile ordering is known in advance: career i's rating at every
    round is base + i * spread."""
    return [[base + i * spread] * curves.MAX_ROUNDS for i in range(n)]


def test_percentiles_are_monotone_in_the_percentile_index():
    trajectories = _careers(200)
    table = curves._curve_for(trajectories)
    assert table  # at least one round count qualifies
    for r, pts in table.items():
        assert pts == sorted(pts), f"round {r} percentiles not monotone: {pts}"


def test_a_point_needs_at_least_min_careers_or_it_is_omitted():
    # 29 careers reach round 10, one fewer than MIN_CAREERS - that round must
    # not appear at all, not appear with a smaller n silently.
    trajectories = [[1500.0] * 10 for _ in range(curves.MIN_CAREERS - 1)]
    table = curves._curve_for(trajectories)
    assert 10 not in table
    assert table == {}


def test_a_point_with_exactly_min_careers_is_shipped():
    trajectories = [[1500.0 + i] * 5 for i in range(curves.MIN_CAREERS)]
    table = curves._curve_for(trajectories)
    assert 5 in table
    assert len(table[5]) == len(curves.PERCENTILES)


def test_longer_careers_are_rarer_so_later_rounds_can_drop_out():
    # 40 careers reach round 1, but only 20 of them reach round 2.
    trajectories = [[1500.0, 1500.0] for _ in range(20)] + \
                   [[1500.0] for _ in range(20)]
    table = curves._curve_for(trajectories)
    assert 1 in table       # 40 careers
    assert 2 not in table   # only 20, below MIN_CAREERS


def test_build_curves_pools_across_seasons_and_drops_thin_seasons():
    by_season = {
        2024: _careers(100),                       # plenty - gets its own curve
        2025: [[1500.0] * 5 for _ in range(3)],     # far too thin on its own
    }
    out = curves.build_curves(by_season)
    assert 2024 in out["by_season"]
    assert 2025 not in out["by_season"]
    # Pooled has to see every career, including the thin season's three.
    assert out["pooled"]  # non-empty: 103 careers reach round 1


def test_percentile_of_interpolates_between_the_five_named_points():
    points = [1400.0, 1450.0, 1500.0, 1550.0, 1600.0]   # p10..p90
    assert curves.percentile_of(1500.0, points) == 50.0
    assert curves.percentile_of(1475.0, points) == 37.5   # halfway 25->50
    assert curves.percentile_of(1300.0, points) == 10.0   # clamped at the floor
    assert curves.percentile_of(1700.0, points) == 90.0   # clamped at the ceiling


def test_debater_percentile_prefers_the_debut_seasons_own_curve():
    seasoned = _careers(100, base=1500.0)   # season 2024: centred on 1500..1599
    other = _careers(100, base=1700.0)      # season 2025: centred on 1700..1799
    built = curves.build_curves({2024: seasoned, 2025: other})
    # A 2025 debut rated 1700 (the bottom of ITS OWN cohort) should read as low
    # in that cohort even though the same rating would be near the top of 2024's.
    p_own_cohort = curves.debater_percentile(1700.0, curves.MAX_ROUNDS, 2025, built)
    p_wrong_cohort = curves.debater_percentile(1700.0, curves.MAX_ROUNDS, 2024, built)
    assert p_own_cohort < p_wrong_cohort


def test_debater_percentile_falls_back_to_pooled_for_an_unknown_season():
    built = curves.build_curves({2024: _careers(100)})
    p = curves.debater_percentile(1500.0, curves.MAX_ROUNDS, 1999, built)
    assert p is not None


def test_debater_percentile_is_none_with_no_data_at_all():
    assert curves.debater_percentile(1500.0, 10, 2024, {"pooled": {}, "by_season": {}}) is None
