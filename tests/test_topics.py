"""Topic calendar parsing, attribution, and skew statistics.

Covers the calendar boundary rules (which window a date falls in, including
the residual Nationals window and a tournament that straddles a boundary), the
Wilson interval against an independently-coded formula, determinism of the
bundle rows, and the missing-caselist path.
"""
from __future__ import annotations

import json
import math
import sqlite3

import pytest

from npdl_elo import db, topics
from npdl_elo.ratings import EloParams


def _toggle_html(title: str, body: str) -> str:
    """A minimal page fragment shaped like the real NSDA markup for one toggle.

    `_toggle_block` finds a toggle's end by searching for the NEXT toggle
    title heading, so concatenating a few of these with no filler between them
    is enough to test that boundary - no placeholder heading needed.
    """
    return (f'<h5 class="et_pb_toggle_title">{title}</h5>\n'
            f'<div class="et_pb_toggle_content clearfix">{body}</div>\n')


def _page(ld_body: str, pf_body: str, policy_body: str) -> str:
    return (_toggle_html(topics._TOGGLE_TITLES["ld"], ld_body)
            + _toggle_html(topics._TOGGLE_TITLES["pf"], pf_body)
            + _toggle_html(topics._TOGGLE_TITLES["policy"], policy_body))


_LD_BODY = (
    "<h5>2025-2026</h5><ul>"
    "<li>September/October &#8211; Resolved: Aff resolution one.</li>"
    "<li>November/December &#8211; Resolved: Aff resolution two.</li>"
    "<li>January/February &#8211; Resolved: Aff resolution three.</li>"
    "<li>March/April &#8211; Resolved: Aff resolution four.</li>"
    "<li>Nationals 2026 &#8211; Resolved: Aff resolution five.</li>"
    "</ul>"
)
_PF_BODY = (
    "<h5>2024-2025</h5><ul>"
    "<li>September/October &#8211; Resolved: PF topic one.</li>"
    "<li>Nationals 2025 &#8211; Resolved: PF topic two.</li>"
    "</ul>"
)
_POLICY_BODY = "<h5>2024-2025</h5><p>Resolved: Policy resolution text.</p>"


def _minimal_page():
    return _page(_LD_BODY, _PF_BODY, _POLICY_BODY)


# --- month-label parsing -----------------------------------------------------

def test_a_two_month_label_spans_the_first_day_to_the_last_day():
    start, end, code = topics._parse_period_label("September/October", 2025)
    assert (start, end, code) == ("2025-09-01", "2025-10-31", "sepoct")


def test_a_three_month_label_crossing_the_calendar_year_resolves_each_year():
    # "December/January/February" of season 2025 (2025-2026): December is
    # still calendar 2025, January and February roll into 2026.
    start, end, code = topics._parse_period_label("December/January/February", 2025)
    assert start == "2025-12-01"
    assert end == "2026-02-28"
    assert code == "decjanfeb"


def test_a_single_month_label_uses_the_season_relative_calendar_year():
    start, end, _ = topics._parse_period_label("January", 2025)
    assert start == "2026-01-01" and end == "2026-01-31"
    start, end, _ = topics._parse_period_label("October", 2025)
    assert start == "2025-10-01" and end == "2025-10-31"


def test_a_label_with_no_month_name_is_not_a_period_label():
    assert topics._parse_period_label("Nationals 2026", 2025) is None


# --- calendar assembly --------------------------------------------------------

def test_nationals_fills_the_gap_after_the_last_named_window():
    cal = topics.parse_calendar(_minimal_page(), "test")
    ld = {w.topic_id: w for w in cal["windows"] if w.format == "ld"}
    marapr = ld["ld-2025-marapr"]
    nationals = ld["ld-2025-nationals"]
    assert nationals.start == "2026-05-01"   # day after March/April's end
    assert nationals.end == "2026-07-31"     # season end (Aug-Jul)
    assert marapr.end < nationals.start


def test_nationals_spans_the_whole_season_when_no_named_window_precedes_it():
    body = "<h5>2024-2025</h5><ul><li>Nationals 2025 &#8211; Resolved: Only topic.</li></ul>"
    windows, _, _ = topics.parse_ld_pf(body, "ld", "test")
    assert len(windows) == 1
    w = windows[0]
    assert (w.start, w.end) == ("2024-08-01", "2025-07-31")


def test_ncfl_entries_are_excluded_from_the_calendar_not_windowed():
    body = ("<h5>2024-2025</h5><ul>"
            "<li>Nationals 2025 &#8211; Resolved: NSDA topic.</li>"
            "<li>2025 NCFL Nationals&#176; &#8211; Resolved: NCFL topic.</li>"
            "</ul>")
    windows, excluded, unparsed = topics.parse_ld_pf(body, "ld", "test")
    assert [w.topic_text for w in windows] == ["NSDA topic."]
    assert len(excluded) == 1
    assert excluded[0]["reason"] == "NCFL sets its own topic"
    assert not unparsed


def test_a_nationals_row_with_no_resolved_word_still_parses():
    # A handful of real rows on the page skip the word "Resolved" entirely and
    # go straight from the tournament name to the text - matches the real
    # 2015-2016 LD Nationals row this is modelled on.
    body = ("<h5>2024-2025</h5><ul>"
            "<li>2025 National Speech &amp; Debate Tournament &#8211; "
            "Immigration ought to be recognized as a human right.</li></ul>")
    windows, _, unparsed = topics.parse_ld_pf(body, "ld", "test")
    assert not unparsed
    assert len(windows) == 1
    assert windows[0].topic_text == "Immigration ought to be recognized as a human right."


def test_policy_is_one_resolution_for_the_whole_season():
    windows, unparsed = topics.parse_policy(_POLICY_BODY, "test")
    assert not unparsed
    assert len(windows) == 1
    w = windows[0]
    assert (w.start, w.end) == ("2024-08-01", "2025-07-31")
    assert w.topic_text == "Policy resolution text."


def test_a_stray_empty_list_item_is_skipped_without_becoming_a_topic():
    # The real NSDA page has three of these (blank <li> artifacts); they carry
    # no label and no text, so there is nothing to flag - they are simply not
    # a topic, unlike a non-empty row that fails to parse.
    body = "<h5>2024-2025</h5><ul><li></li><li>Nationals 2025 &#8211; Resolved: X.</li></ul>"
    windows, _, unparsed = topics.parse_ld_pf(body, "ld", "test")
    assert len(windows) == 1
    assert not unparsed


def test_parse_calendar_raises_if_a_whole_format_parses_to_zero_windows():
    empty_ld = _toggle_html(topics._TOGGLE_TITLES["ld"],
                             "<h5>2024-2025</h5><ul><li></li></ul>")
    page = empty_ld + _toggle_html(topics._TOGGLE_TITLES["pf"], _PF_BODY) \
        + _toggle_html(topics._TOGGLE_TITLES["policy"], _POLICY_BODY)
    with pytest.raises(ValueError, match="zero windows"):
        topics.parse_calendar(page, "test")


def test_overlapping_windows_are_rejected_as_a_parsing_bug():
    a = topics.TopicWindow("x-2025-a", "x", 2025, "a", "2025-09-01", "2025-10-15", "t")
    b = topics.TopicWindow("x-2025-b", "x", 2025, "b", "2025-10-01", "2025-11-30", "t")
    with pytest.raises(ValueError, match="overlapping"):
        topics._check_no_overlaps([a, b])


# --- attribution ---------------------------------------------------------

def _sample_windows():
    return sorted([
        topics.TopicWindow("ld-2025-sepoct", "ld", 2025, "one", "2025-09-01", "2025-10-31", "t"),
        topics.TopicWindow("ld-2025-novdec", "ld", 2025, "two", "2025-11-01", "2025-12-31", "t"),
    ], key=lambda w: w.start)


def test_a_date_inside_a_window_is_attributed_to_it():
    windows = _sample_windows()
    assert topics.assign_topic("2025-09-15", windows) == ("ld-2025-sepoct", False)
    assert topics.assign_topic("2025-11-15", windows) == ("ld-2025-novdec", False)


def test_the_boundary_dates_belong_to_the_window_that_contains_them():
    windows = _sample_windows()
    assert topics.assign_topic("2025-10-31", windows) == ("ld-2025-sepoct", False)
    assert topics.assign_topic("2025-11-01", windows) == ("ld-2025-novdec", False)


def test_a_date_outside_every_window_is_unattributed():
    windows = _sample_windows()
    assert topics.assign_topic("2026-01-15", windows) == (None, False)


def test_an_empty_date_is_unattributed_not_a_crash():
    assert topics.assign_topic("", _sample_windows()) == (None, False)


def test_a_genuinely_overlapping_pair_is_reported_ambiguous_not_guessed():
    overlapping = sorted([
        topics.TopicWindow("a", "x", 2025, "a", "2025-09-01", "2025-10-15", "t"),
        topics.TopicWindow("b", "x", 2025, "b", "2025-10-01", "2025-11-30", "t"),
    ], key=lambda w: w.start)
    assert topics.assign_topic("2025-10-10", overlapping) == (None, True)


def test_a_tournament_straddling_a_boundary_splits_by_each_rounds_own_date():
    """The attribution rule reads the round's own date, not the tournament's -
    so a tournament whose rounds fall on both sides of a boundary is split.
    """
    conn = db.init(":memory:", fmt="ld")
    conn.execute("INSERT INTO tournaments VALUES (1,'T','w','2025-10-30',2025,'C','CA','s')")
    conn.execute("INSERT INTO events VALUES (10,1,'LD','LD','cat','open','ld')")
    # Round 1 on the last day of Sept/Oct; round 2 the next day, in Nov/Dec.
    conn.execute("INSERT INTO rounds VALUES (100,10,1,'1','prelim','2025-10-31 09:00:00',1,0)")
    conn.execute("INSERT INTO rounds VALUES (101,10,1,'2','prelim','2025-11-01 09:00:00',2,0)")
    for i, (a, b) in enumerate([(1, 2), (3, 4)]):
        conn.execute("INSERT INTO entries VALUES (?,1,10,?,?,?)", (a, f"E{a}", f"E{a}", "S"))
        conn.execute("INSERT INTO entries VALUES (?,1,10,?,?,?)", (b, f"E{b}", f"E{b}", "S"))
        for pid in (a, b):
            conn.execute("INSERT OR IGNORE INTO debaters (person_id, display_name) VALUES (?,?)",
                         (pid, f"P{pid}"))
            conn.execute("INSERT OR IGNORE INTO entry_debaters VALUES (?,?)",
                         (a if pid == a else b, pid))
    conn.execute("INSERT INTO matches (match_id, round_id, event_id, tourn_id, section_id,"
                " gov_entry, opp_entry, gov_ballots, opp_ballots, n_ballots, gov_score, sort_key)"
                " VALUES (1,100,10,1,1,1,2,1,0,1,1.0,'k1')")
    conn.execute("INSERT INTO matches (match_id, round_id, event_id, tourn_id, section_id,"
                " gov_entry, opp_entry, gov_ballots, opp_ballots, n_ballots, gov_score, sort_key)"
                " VALUES (2,101,10,1,3,3,4,1,0,1,1.0,'k2')")
    conn.commit()

    windows = _sample_windows()
    # No timezone map here: start_time is treated as already-local, same as
    # the naive reading before UTC conversion existed - see the timezone
    # tests below for the corrected path.
    dates, counts = topics.match_dates(conn, tz_map={})
    assert dates[1] == "2025-10-31"
    assert dates[2] == "2025-11-01"
    assert topics.assign_topic(dates[1], windows) == ("ld-2025-sepoct", False)
    assert topics.assign_topic(dates[2], windows) == ("ld-2025-novdec", False)
    assert counts["round_no_tz"] == 2


def test_match_dates_falls_back_to_the_tournament_start_when_a_round_has_none():
    conn = db.init(":memory:", fmt="ld")
    conn.execute("INSERT INTO tournaments VALUES (1,'T','w','2025-09-05',2025,'C','CA','s')")
    conn.execute("INSERT INTO events VALUES (10,1,'LD','LD','cat','open','ld')")
    conn.execute("INSERT INTO rounds VALUES (100,10,1,'1','prelim',NULL,1,0)")
    conn.execute("INSERT INTO matches (match_id, round_id, event_id, tourn_id, section_id,"
                " gov_entry, opp_entry, gov_ballots, opp_ballots, n_ballots, gov_score, sort_key)"
                " VALUES (1,100,10,1,1,1,2,1,0,1,1.0,'k1')")
    conn.commit()
    dates, counts = topics.match_dates(conn, tz_map={})
    assert dates[1] == "2025-09-05"
    assert counts["tournament_no_tz"] == 1


# --- timezone conversion (round times are stored as UTC) ------------------

def test_to_local_date_converts_a_utc_timestamp_with_a_known_timezone():
    # Confirmed against a real dump: a New York tournament's round 1 is
    # stored as 13:00:00 on a day that was EDT (UTC-4) - 09:00 local.
    assert topics._to_local_date("2022-11-05 13:00:00", "America/New_York") == "2022-11-05"


def test_to_local_date_rolls_the_date_back_for_a_late_pacific_evening_round():
    # A Friday-evening Pacific round can carry Saturday's date in UTC. Stored
    # as 05:30:00 UTC (Saturday), which is 21:30 PDT the PREVIOUS evening
    # (Friday) - the exact case that misattributes a round across a topic
    # boundary that falls on that Friday/Saturday line.
    assert topics._to_local_date("2025-10-04 05:30:00", "America/Los_Angeles") == "2025-10-03"


def test_to_local_date_falls_back_to_the_naive_date_when_the_timezone_is_unknown():
    assert topics._to_local_date("2025-10-04 05:30:00", None) == "2025-10-04"
    assert topics._to_local_date("2025-10-04 05:30:00", "Not/AZone") == "2025-10-04"


def test_a_friday_evening_pacific_round_attributes_to_fridays_topic_not_saturdays():
    """The boundary case w2-formats flagged: a topic window ending Friday
    Oct 3 and the next starting Saturday Oct 4, with a Pacific round stored as
    Saturday 05:30 UTC (Friday 21:30 PDT). Naive (UTC-as-local) attribution
    puts it in Saturday's topic; converting to the tournament's own timezone
    puts it back in Friday's, which is where it was actually debated.
    """
    conn = db.init(":memory:", fmt="ld")
    conn.execute("INSERT INTO tournaments VALUES (1,'T','w','2025-10-03',2025,'LA','CA','s')")
    conn.execute("INSERT INTO events VALUES (10,1,'LD','LD','cat','open','ld')")
    conn.execute("INSERT INTO rounds VALUES (100,10,1,'6','prelim','2025-10-04 05:30:00',6,0)")
    conn.execute("INSERT INTO matches (match_id, round_id, event_id, tourn_id, section_id,"
                " gov_entry, opp_entry, gov_ballots, opp_ballots, n_ballots, gov_score, sort_key)"
                " VALUES (1,100,10,1,1,1,2,1,0,1,1.0,'k1')")
    conn.commit()

    windows = sorted([
        topics.TopicWindow("ld-2025-a", "ld", 2025, "a", "2025-09-01", "2025-10-03", "t"),
        topics.TopicWindow("ld-2025-b", "ld", 2025, "b", "2025-10-04", "2025-10-31", "t"),
    ], key=lambda w: w.start)

    naive_dates, _ = topics.match_dates(conn, tz_map={})
    assert naive_dates[1] == "2025-10-04"
    assert topics.assign_topic(naive_dates[1], windows) == ("ld-2025-b", False)

    converted_dates, counts = topics.match_dates(conn, tz_map={"1": "America/Los_Angeles"})
    assert converted_dates[1] == "2025-10-03"
    assert topics.assign_topic(converted_dates[1], windows) == ("ld-2025-a", False)
    assert counts["round_converted"] == 1


# --- Wilson interval -----------------------------------------------------

def _wilson_by_quadratic(successes: float, n: float, z: float) -> tuple[float, float]:
    """The same interval, solved as the quadratic in p that Wilson's derivation
    actually is: |phat - p| = z*sqrt(p(1-p)/n), squared and rearranged into
    (n+z^2) p^2 - (2 n phat + z^2) p + n phat^2 = 0. Written from the algebra
    directly rather than transcribing topics.wilson_interval's formula, so it
    is a genuine independent check.
    """
    phat = successes / n
    a = n + z * z
    b = -(2 * n * phat + z * z)
    c = n * phat * phat
    disc = b * b - 4 * a * c
    root = math.sqrt(disc)
    lo = (-b - root) / (2 * a)
    hi = (-b + root) / (2 * a)
    return lo, hi


@pytest.mark.parametrize("successes,n", [(60, 100), (1, 7), (49, 50), (0, 20)])
def test_wilson_interval_matches_an_independently_derived_quadratic_solution(successes, n):
    z = 1.959963984540054
    got = topics.wilson_interval(successes, n, z=z)
    want = _wilson_by_quadratic(successes, n, z)
    assert got[0] == pytest.approx(want[0], abs=1e-9)
    assert got[1] == pytest.approx(want[1], abs=1e-9)


def test_wilson_interval_on_a_textbook_case():
    # n=100, 60 successes, 95%: the commonly-cited approximate bounds are
    # about 0.50 to 0.69 (e.g. Wilson 1927; Newcombe 1998 Table II).
    lo, hi = topics.wilson_interval(60, 100)
    assert 0.49 < lo < 0.51
    assert 0.68 < hi < 0.70


def test_wilson_interval_on_zero_trials_is_the_widest_possible_interval():
    assert topics.wilson_interval(0, 0) == (0.0, 1.0)


# --- skew computation, bundle rows, determinism -------------------------

def _skew_db():
    conn = db.init(":memory:", fmt="ld")
    conn.execute("INSERT INTO tournaments VALUES (1,'T','w','2025-09-15',2025,'C','CA','s')")
    conn.execute("INSERT INTO events VALUES (10,1,'LD','LD','cat','open','ld')")
    conn.execute("INSERT INTO rounds VALUES (100,10,1,'1','prelim','2025-09-15 09:00:00',1,0)")
    conn.execute("INSERT INTO rounds VALUES (101,10,1,'2','final','2025-09-16 09:00:00',2,1)")
    mid = 1
    for gov_score, round_id, is_elim in [(1.0, 100, 0), (1.0, 100, 0), (0.0, 100, 0), (1.0, 101, 1)]:
        a, b = mid * 10, mid * 10 + 1
        conn.execute("INSERT INTO entries VALUES (?,1,10,?,?,?)", (a, f"E{a}", f"E{a}", "S"))
        conn.execute("INSERT INTO entries VALUES (?,1,10,?,?,?)", (b, f"E{b}", f"E{b}", "S"))
        for pid in (a, b):
            conn.execute("INSERT OR IGNORE INTO debaters (person_id, display_name) VALUES (?,?)",
                         (pid, f"P{pid}"))
        conn.execute("INSERT OR IGNORE INTO entry_debaters VALUES (?,?)", (a, a))
        conn.execute("INSERT OR IGNORE INTO entry_debaters VALUES (?,?)", (b, b))
        conn.execute("INSERT INTO matches (match_id, round_id, event_id, tourn_id, section_id,"
                    " gov_entry, opp_entry, gov_ballots, opp_ballots, n_ballots, gov_score,"
                    " sort_key) VALUES (?,?,10,1,?,?,?,?,?,1,?,?)",
                    (mid, round_id, mid, a, b, gov_score, 1 - gov_score, gov_score,
                     f"k{mid:04d}"))
        mid += 1
    conn.commit()
    return conn


def test_compute_stats_matches_an_independent_raw_sql_recount():
    conn = _skew_db()
    windows = [topics.TopicWindow("ld-2025-sepoct", "ld", 2025, "t",
                                   "2025-09-01", "2025-10-31", "test")]
    result = topics.compute_stats(conn, "ld", EloParams(), windows=windows)
    st = result["stats"]["ld-2025-sepoct"]

    # Written independently of compute_stats: joins matches straight to
    # rounds and tournaments and sums gov_score by hand, with no reference to
    # topics.py's own attribution code path.
    row = conn.execute("""
        SELECT COUNT(*) AS n, SUM(gov_score) AS aff_wins
        FROM matches m
        JOIN rounds r ON r.round_id = m.round_id
        WHERE substr(COALESCE(NULLIF(r.start_time, ''), '2025-09-15'), 1, 10)
              BETWEEN '2025-09-01' AND '2025-10-31'
    """).fetchone()
    assert st.n == row["n"] == 4
    assert st.aff_wins == pytest.approx(row["aff_wins"])
    assert st.aff_wins == pytest.approx(3.0)


def test_prelim_and_elim_are_split_correctly():
    conn = _skew_db()
    windows = [topics.TopicWindow("ld-2025-sepoct", "ld", 2025, "t",
                                   "2025-09-01", "2025-10-31", "test")]
    result = topics.compute_stats(conn, "ld", EloParams(), windows=windows)
    st = result["stats"]["ld-2025-sepoct"]
    assert st.prelim_n == 3
    assert st.elim_n == 1


def test_topic_rows_output_is_deterministic_across_two_runs():
    conn = _skew_db()
    windows = [
        topics.TopicWindow("ld-2025-novdec", "ld", 2025, "b", "2025-11-01", "2025-12-31", "t"),
        topics.TopicWindow("ld-2025-sepoct", "ld", 2025, "a", "2025-09-01", "2025-10-31", "t"),
    ]
    result = topics.compute_stats(conn, "ld", EloParams(), windows=windows)
    table_a = topics.topic_rows(result["stats"])
    table_b = topics.topic_rows(topics.compute_stats(conn, "ld", EloParams(), windows=windows)["stats"])
    assert json.dumps(table_a, sort_keys=True) == json.dumps(table_b, sort_keys=True)
    # Sorted by topic_id, not by insertion or window-start order.
    assert [r[0] for r in table_a["rows"]] == ["ld-2025-novdec", "ld-2025-sepoct"]


def test_bundle_topics_is_a_cheap_no_op_for_a_format_with_no_nsda_resolution():
    conn = db.init(":memory:", fmt="parli")
    out = topics.bundle_topics(conn, "parli", EloParams())
    assert out["rows"] == []
    assert out["meta"] == {"applicable": False}


def test_bundle_topics_reports_when_the_table_has_not_been_materialised_yet():
    conn = db.init(":memory:", fmt="ld")
    out = topics.bundle_topics(conn, "ld", EloParams())
    assert out["rows"] == []
    assert out["meta"]["applicable"] is True
    assert out["meta"]["materialized"] is False


def test_materialize_then_load_windows_round_trips():
    conn = db.init(":memory:", fmt="ld")
    windows = [topics.TopicWindow("ld-2025-sepoct", "ld", 2025, "t",
                                   "2025-09-01", "2025-10-31", "test-source")]
    topics.materialize(conn, "ld", windows)
    got = topics.load_windows(conn, "ld")
    assert got == windows


def test_materialize_only_replaces_its_own_format():
    conn = db.init(":memory:", fmt="ld")
    topics.ensure_schema(conn)
    conn.execute("INSERT INTO topics VALUES ('pf-x','pf',2025,'t','2025-01-01','2025-01-31','s')")
    conn.commit()
    topics.materialize(conn, "ld", [
        topics.TopicWindow("ld-2025-sepoct", "ld", 2025, "t",
                           "2025-09-01", "2025-10-31", "test")])
    assert len(topics.load_windows(conn, "pf")) == 1
    assert len(topics.load_windows(conn, "ld")) == 1


# --- side_adv recalibration -----------------------------------------------

def test_recalibrate_expected_is_a_no_op_at_delta_zero():
    for e in (0.1, 0.3, 0.5, 0.7, 0.9):
        assert topics._recalibrate_expected(e, 0.0) == pytest.approx(e, abs=1e-9)


def test_recalibrate_expected_raising_delta_raises_the_probability():
    e = 0.4
    assert topics._recalibrate_expected(e, 50.0) > e
    assert topics._recalibrate_expected(e, -50.0) < e


def test_recalibrate_expected_round_trips_through_ratings_expected():
    # _recalibrate_expected is the closed-form version of re-running
    # ratings.expected with a shifted side_adv on the SAME rating gap - so it
    # must agree with actually doing that the slow way.
    from npdl_elo.ratings import expected as engine_expected
    r_gov, r_opp, side_adv0, delta = 1550.0, 1480.0, -10.0, 25.0
    orig = engine_expected(r_gov, r_opp, side_adv0)
    direct = engine_expected(r_gov, r_opp, side_adv0 + delta)
    via_closed_form = topics._recalibrate_expected(orig, delta)
    assert via_closed_form == pytest.approx(direct, abs=1e-9)


class _FakePred:
    def __init__(self, expected, actual):
        self.expected = expected
        self.actual = actual


def test_calibrate_side_adv_finds_the_shift_that_zeroes_the_aggregate_gap():
    # Every match predicted 0.45, every match actually went the other way at
    # a rate of 0.60 - a uniform miscalibration, the exact failure mode
    # w2-formats flagged for LD.
    preds = [_FakePred(0.45, 0.60) for _ in range(200)]
    delta = topics.calibrate_side_adv(preds)
    recalibrated_mean = sum(topics._recalibrate_expected(p.expected, delta) for p in preds) / len(preds)
    assert recalibrated_mean == pytest.approx(0.60, abs=1e-4)


def test_calibrate_side_adv_is_near_zero_when_already_calibrated():
    import random
    rng = random.Random(7)
    preds = []
    for _ in range(2000):
        e = rng.uniform(0.2, 0.8)
        preds.append(_FakePred(e, 1.0 if rng.random() < e else 0.0))
    delta = topics.calibrate_side_adv(preds)
    assert abs(delta) < 15.0   # noise only (2000 draws), nowhere near LD's real ~20-point shift


def test_compute_stats_reports_the_calibration_it_applied():
    conn = _skew_db()
    windows = [topics.TopicWindow("ld-2025-sepoct", "ld", 2025, "t",
                                   "2025-09-01", "2025-10-31", "test")]
    result = topics.compute_stats(conn, "ld", EloParams(), windows=windows)
    cal = result["calibration"]
    assert set(cal) == {"side_adv_shipped", "side_adv_delta", "mean_expected_before",
                        "mean_expected_after", "mean_observed"}
    # After calibration, the recalibrated mean expected must equal the mean
    # observed to within the bisection's own tolerance.
    assert cal["mean_expected_after"] == pytest.approx(cal["mean_observed"], abs=1e-3)


# --- multiple comparisons -------------------------------------------------

def test_multiple_comparison_expected_by_chance_is_alpha_times_tested_count():
    stats = {}
    for i in range(40):
        st = topics.TopicStats(window=topics.TopicWindow(
            f"t{i}", "ld", 2025, "x", "2025-01-01", "2025-01-31", "s"))
        st.n = 20
        st.aff_wins = 10
        st.expected_aff = 10
        stats[f"t{i}"] = st
    mc = topics.multiple_comparison_note(stats)
    assert mc["tested"] == 40
    assert mc["alpha"] == pytest.approx(0.05, abs=1e-3)
    assert mc["expected_by_chance"] == pytest.approx(40 * 0.05, abs=0.1)


def test_multiple_comparison_ignores_topics_with_too_few_matches():
    st = topics.TopicStats(window=topics.TopicWindow(
        "t", "ld", 2025, "x", "2025-01-01", "2025-01-31", "s"))
    st.n = 2
    st.aff_wins = 2
    st.expected_aff = 1
    mc = topics.multiple_comparison_note({"t": st})
    assert mc["tested"] == 0


# --- caselist positions (optional) ---------------------------------------

def test_load_positions_reports_unavailable_when_caselist_is_missing(tmp_path, monkeypatch):
    monkeypatch.setattr(topics, "caselist_path", lambda: tmp_path / "does_not_exist.sqlite")
    positions, disclosed_n, available = topics.load_positions([], {}, "ld")
    assert positions == {}
    assert disclosed_n == {}
    assert available is False


def test_load_positions_degrades_gracefully_on_an_unexpected_schema(tmp_path, monkeypatch):
    path = tmp_path / "caselist.sqlite"
    c = sqlite3.connect(str(path))
    c.execute("CREATE TABLE something_else (x INTEGER)")
    c.commit()
    c.close()
    monkeypatch.setattr(topics, "caselist_path", lambda: path)
    positions, disclosed_n, available = topics.load_positions([], {}, "ld")
    assert positions == {}
    assert disclosed_n == {}
    assert available is False


def _real_caselist_schema(conn: sqlite3.Connection) -> None:
    """The subset of formats-2's real caselist.sqlite schema load_positions reads."""
    conn.executescript("""
        CREATE TABLE caselist_matches (
            round_id INTEGER PRIMARY KEY, format TEXT, match_id INTEGER, tier TEXT
        );
        CREATE TABLE positions (
            round_id INTEGER, seq INTEGER, side TEXT, position_norm TEXT,
            PRIMARY KEY (round_id, seq)
        );
    """)


def test_load_positions_reads_the_real_caselist_schema_and_counts_disclosure(tmp_path, monkeypatch):
    path = tmp_path / "caselist.sqlite"
    c = sqlite3.connect(str(path))
    _real_caselist_schema(c)
    # Two disclosed rounds matched to Tabroom matches 1 and 2, both on the
    # same topic; a third row is 'side_disagreement' and must be excluded.
    c.executemany("INSERT INTO caselist_matches VALUES (?,?,?,?)", [
        (901, "ld", 1, "full"),
        (902, "ld", 2, "no_opponent_check"),
        (903, "ld", 3, "side_disagreement"),
    ])
    c.executemany("INSERT INTO positions VALUES (?,?,?,?)", [
        (901, 1, "gov", "Case A"),
        (902, 1, "gov", "Case A"),
        (903, 1, "gov", "Case B"),
    ])
    c.commit()
    c.close()
    monkeypatch.setattr(topics, "caselist_path", lambda: path)

    windows = [topics.TopicWindow("ld-2025-a", "ld", 2025, "t", "2025-09-01", "2025-10-31", "s")]
    dates = {1: "2025-09-10", 2: "2025-09-11", 3: "2025-09-12"}
    positions, disclosed_n, available = topics.load_positions(windows, dates, "ld")
    assert available is True
    assert positions["ld-2025-a"] == [["gov: Case A", 2]]
    assert disclosed_n["ld-2025-a"] == 2   # matches 1 and 2 only, not the disagreement
