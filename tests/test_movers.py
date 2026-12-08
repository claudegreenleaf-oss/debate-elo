"""Rising-team tracker (roadmap 2.14): shrinkage, windows, and the shipped table."""
from __future__ import annotations

from npdl_elo import movers


def test_velocity_shrinks_toward_zero_as_rounds_go_up():
    # Same total gain, more rounds behind it: velocity should be SMALLER, not
    # bigger, because the shrinkage term in the denominator grows with rounds.
    hot_streak = movers.velocity(150.0, 3)
    long_climb = movers.velocity(150.0, 60)
    assert hot_streak > long_climb > 0


def test_shrinkage_discounts_a_thin_sample_far_more_than_a_deep_one():
    """This is what "so that 3-round jumps do not top the list" actually means
    for this metric: shrinkage does not reverse a ranking outright - a huge
    enough 3-round swing can still out-rank a modest season - but it discounts
    the THIN sample's rate proportionally much harder than the deep one's, so a
    typical few-round swing (bounded by K, not extreme) stops dominating the
    list the way the raw per-round rate (delta / rounds, no shrinkage) would.
    """
    same_total = 150.0
    raw_thin, raw_deep = same_total / 3, same_total / 60
    shrunk_thin = movers.velocity(same_total, 3)
    shrunk_deep = movers.velocity(same_total, 60)
    thin_discount = 1.0 - shrunk_thin / raw_thin
    deep_discount = 1.0 - shrunk_deep / raw_deep
    assert thin_discount > deep_discount > 0


def test_windows_only_count_rounds_in_that_season_and_within_the_lookback():
    import datetime as dt
    ref = dt.date(2025, 3, 1)
    rows = [
        ("2025-01-01", 2024, 50.0),   # wrong season, excluded everywhere
        ("2025-02-15", 2025, 10.0),   # 14 days back: inside 30/60/90 and season
        ("2025-01-01", 2025, 20.0),   # 59 days back: inside 60/90, outside 30
        ("2024-11-01", 2025, 5.0),    # 120 days back: inside season only
    ]
    d30, n30, d60, n60, d90, n90, d_season, n_season = movers._windows(rows, 2025, ref)
    assert (d30, n30) == (10.0, 1)
    assert (d60, n60) == (30.0, 2)
    assert (d90, n90) == (30.0, 2)          # the 120-day-old round is outside 90 too
    assert (d_season, n_season) == (35.0, 3)  # season total excludes the 2024 row


def test_build_movers_ranks_risers_and_fallers_and_caps_at_top_n():
    hist = {}
    # 250 debaters this season, at least MIN_SEASON_ROUNDS rounds each, with
    # steadily increasing gains - so both the ranking and the truncation to
    # TOP_N get exercised.
    for pid in range(250):
        hist[pid] = [("2025-10-01", 2025, float(pid)), ("2025-10-08", 2025, 1.0),
                    ("2025-10-15", 2025, 1.0)]
    out = movers.build_movers(hist, {}, [2025])
    fields = out["debaters"]["fields"]
    rows = out["debaters"]["rows"]
    i_kind = fields.index("kind")
    i_pid = fields.index("person_id")
    risers = [r for r in rows if r[i_kind] == "riser"]
    fallers = [r for r in rows if r[i_kind] == "faller"]
    assert len(risers) == movers.TOP_N
    assert len(fallers) == movers.TOP_N
    # Highest-pid debaters gained the most, so they should be the risers.
    assert min(r[i_pid] for r in risers) >= 250 - movers.TOP_N
    assert max(r[i_pid] for r in fallers) < movers.TOP_N


def test_partnerships_use_their_own_two_id_key():
    hist = {(1, 2): [("2025-10-01", 2025, 40.0), ("2025-10-08", 2025, 5.0),
                     ("2025-10-15", 2025, 5.0)],
           (3, 4): [("2025-10-01", 2025, -10.0), ("2025-10-08", 2025, -5.0),
                    ("2025-10-15", 2025, -5.0)]}
    out = movers.build_movers({}, hist, [2025])
    fields = out["partnerships"]["fields"]
    assert fields[:4] == ["season", "kind", "person_a", "person_b"]
    rows = out["partnerships"]["rows"]
    assert any(r[2:4] == [1, 2] and r[1] == "riser" for r in rows)
    assert any(r[2:4] == [3, 4] and r[1] == "faller" for r in rows)


def test_entities_below_the_minimum_rounds_do_not_appear_at_all():
    hist = {1: [("2025-10-01", 2025, 500.0)]}   # one round, huge jump
    out = movers.build_movers(hist, {}, [2025])
    assert out["debaters"]["rows"] == []


def test_season_reference_dates_take_the_latest_date_seen_per_season():
    hist_a = {1: [("2025-01-01", 2025, 1.0), ("2025-03-01", 2025, 1.0)]}
    hist_b = {2: [("2025-02-15", 2025, 1.0), ("2024-12-01", 2024, 1.0)]}
    refs = movers.season_reference_dates(hist_a, hist_b)
    assert refs == {2025: "2025-03-01", 2024: "2024-12-01"}


def test_output_is_deterministic_across_rebuilds():
    hist = {pid: [("2025-10-01", 2025, float(pid % 7)),
                 ("2025-10-15", 2025, float(pid % 5))]
           for pid in range(40)}
    a = movers.build_movers(hist, {}, [2025])
    b = movers.build_movers(hist, {}, [2025])
    assert a == b
