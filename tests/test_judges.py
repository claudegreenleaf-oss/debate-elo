"""Judge profiles (roadmap 2.4): workload, rating-adjusted lean, panel
agreement and points-scale generosity, built from small hand-made fixtures
where the right answer is known in advance.
"""
from __future__ import annotations

import pytest

from npdl_elo import db, judges, publish
from npdl_elo.ratings import EloParams


@pytest.fixture()
def conn(tmp_path):
    c = db.init(tmp_path / "j.sqlite")
    c.executescript(publish.CLEAN_SCHEMA)
    c.execute("INSERT INTO tournaments VALUES (1,'T','t','2024-10-01',2024,'C','CA','x')")
    c.execute("INSERT INTO events VALUES (10,1,'Open Parli','PAR','cat','open','parli')")
    yield c
    c.close()


def add_round(conn, round_id, match_id, judge_id, judge_name, side_won,
              gov_school="Alpha", opp_school="Beta", is_elim=0, n_ballots=1,
              gov_score=None, gov_entry=None, opp_entry=None):
    """One round: a gov entry, an opp entry, and one judge's ballot on it.

    ``side_won`` is 1 if gov won this judge's ballot, 0 if opp did.
    """
    gov_entry = gov_entry if gov_entry is not None else match_id * 10 + 1
    opp_entry = opp_entry if opp_entry is not None else match_id * 10 + 2
    conn.execute("INSERT OR IGNORE INTO rounds VALUES (?,10,1,'1','prelim','2024-10-01',1,?)",
                 (round_id, is_elim))
    if gov_score is None:
        gov_score = 1.0 if side_won else 0.0
    conn.execute(
        "INSERT OR REPLACE INTO matches (match_id, round_id, event_id, tourn_id,"
        " section_id, gov_entry, opp_entry, gov_ballots, opp_ballots, n_ballots,"
        " gov_score, sort_key) VALUES (?,?,10,1,1,?,?,?,?,?,?,'k')",
        (match_id, round_id, gov_entry, opp_entry,
         gov_score * n_ballots, (1 - gov_score) * n_ballots, n_ballots, gov_score))
    conn.execute("INSERT OR IGNORE INTO entries VALUES (?,1,10,'GOV','Gov Team',?)",
                 (gov_entry, gov_school))
    conn.execute("INSERT OR IGNORE INTO entries VALUES (?,1,10,'OPP','Opp Team',?)",
                 (opp_entry, opp_school))
    conn.execute(
        "INSERT INTO ballots (ballot_id, match_id, entry_id, judge_id,"
        " judge_name, side, won) VALUES (?,?,?,?,?,1,?)",
        (match_id * 10 + 1, match_id, gov_entry, judge_id, judge_name, 1 if side_won else 0))
    conn.execute(
        "INSERT INTO ballots (ballot_id, match_id, entry_id, judge_id,"
        " judge_name, side, won) VALUES (?,?,?,?,?,2,?)",
        (match_id * 10 + 2, match_id, opp_entry, judge_id, judge_name, 0 if side_won else 1))


PARAMS = EloParams()


def test_below_min_rounds_reports_counts_only(conn):
    for i in range(5):
        add_round(conn, round_id=i, match_id=i, judge_id=900, judge_name="J", side_won=True)
    profiles = judges.build_judge_profiles(conn, PARAMS, min_rounds=15)
    p = profiles[0]
    assert p["rounds"] == 5
    assert p["gov_actual"] is None
    assert p["panel_agreement"] is None
    assert p["schools_top5"] is None


def test_rounds_counts_matches_not_ballot_rows(conn):
    # 2 ballot rows per round (one per side) must count as one round judged.
    for i in range(16):
        add_round(conn, round_id=i, match_id=i, judge_id=900, judge_name="J", side_won=True)
    profiles = judges.build_judge_profiles(conn, PARAMS, min_rounds=15)
    assert profiles[0]["rounds"] == 16


def test_gov_lean_is_rating_adjusted_not_raw(conn):
    # Two equally rated teams (both default to BASE_RATING, no debater_ratings
    # rows at all) and a judge who votes gov every single time. Ratings expect
    # a coin flip (side_adv=0), so the whole gap between 1.0 and 0.5 is lean,
    # not something the ratings already explained.
    for i in range(16):
        add_round(conn, round_id=i, match_id=i, judge_id=900, judge_name="J", side_won=True)
        gov_entry, opp_entry = i * 10 + 1, i * 10 + 2
        conn.execute("INSERT OR IGNORE INTO debaters (person_id) VALUES (?)", (1000 + i,))
        conn.execute("INSERT OR IGNORE INTO debaters (person_id) VALUES (?)", (2000 + i,))
        conn.execute("INSERT OR IGNORE INTO entry_debaters VALUES (?,?)", (gov_entry, 1000 + i))
        conn.execute("INSERT OR IGNORE INTO entry_debaters VALUES (?,?)", (opp_entry, 2000 + i))
    profiles = judges.build_judge_profiles(conn, PARAMS, min_rounds=15)
    p = profiles[0]
    assert p["gov_actual"] == 1.0
    assert p["gov_expected"] == pytest.approx(0.5, abs=1e-6)
    assert p["gov_lean"] == pytest.approx(0.5, abs=1e-6)


def test_gov_lean_near_zero_when_ratings_already_explain_the_split(conn):
    # A strong gov team should win most of the time on the RATINGS alone; a
    # neutral judge who just calls it straight should show near-zero lean.
    conn.execute("INSERT INTO debaters (person_id) VALUES (101)")
    conn.execute("INSERT INTO debaters (person_id) VALUES (201)")
    conn.execute("INSERT INTO debater_ratings (person_id, elo) VALUES (101, 1900)")
    conn.execute("INSERT INTO debater_ratings (person_id, elo) VALUES (201, 1100)")
    for i in range(16):
        gov_entry, opp_entry = i * 10 + 1, i * 10 + 2
        add_round(conn, round_id=i, match_id=i, judge_id=900, judge_name="J",
                  side_won=True, gov_entry=gov_entry, opp_entry=opp_entry)
        conn.execute("INSERT OR IGNORE INTO entry_debaters VALUES (?,101)", (gov_entry,))
        conn.execute("INSERT OR IGNORE INTO entry_debaters VALUES (?,201)", (opp_entry,))
    profiles = judges.build_judge_profiles(conn, PARAMS, min_rounds=15)
    p = profiles[0]
    assert p["gov_expected"] > 0.9   # the ratings already call this a near-lock for gov
    assert abs(p["gov_lean"]) < 0.1  # so a judge who just calls it straight has no lean


def test_panel_agreement_excludes_ties_and_counts_dissent(conn):
    # 3-judge panel, 2-1 for gov: the two gov voters agree with the majority,
    # the one opp voter does not.
    for i in range(8):
        rid = 100 + i
        conn.execute("INSERT OR IGNORE INTO rounds VALUES (?,10,1,'1','prelim','2024-10-01',1,0)", (rid,))
        gov_entry, opp_entry = i * 10 + 1, i * 10 + 2
        conn.execute(
            "INSERT OR REPLACE INTO matches (match_id, round_id, event_id, tourn_id,"
            " section_id, gov_entry, opp_entry, gov_ballots, opp_ballots, n_ballots,"
            " gov_score, sort_key) VALUES (?,?,10,1,1,?,?,2,1,3,0.6667,'k')",
            (i, rid, gov_entry, opp_entry))
        conn.execute("INSERT OR IGNORE INTO entries VALUES (?,1,10,'GOV','Gov',?)", (gov_entry, "Alpha"))
        conn.execute("INSERT OR IGNORE INTO entries VALUES (?,1,10,'OPP','Opp',?)", (opp_entry, "Beta"))
        for j, (jid, won_gov) in enumerate([(901, True), (902, True), (903, False)]):
            b = i * 100 + j
            conn.execute(
                "INSERT INTO ballots VALUES (?,?,?,?,?,1,?)",
                (b * 2, i, gov_entry, jid, f"J{jid}", 1 if won_gov else 0))
            conn.execute(
                "INSERT INTO ballots VALUES (?,?,?,?,?,2,?)",
                (b * 2 + 1, i, opp_entry, jid, f"J{jid}", 0 if won_gov else 1))
    # Pad each judge to the 15-round minimum with easy solo-judged rounds so
    # the panel-agreement figure is the thing under test, not the gate.
    for jid in (901, 902, 903):
        for k in range(8):
            add_round(conn, round_id=1000 + jid * 100 + k, match_id=1000 + jid * 100 + k,
                      judge_id=jid, judge_name=f"J{jid}", side_won=True)
    profiles = {p["judge_id"]: p for p in judges.build_judge_profiles(conn, PARAMS, min_rounds=15)}
    assert profiles[901]["panel_agreement"] == pytest.approx(1.0)
    assert profiles[902]["panel_agreement"] == pytest.approx(1.0)
    assert profiles[903]["panel_agreement"] == pytest.approx(0.0)
    assert profiles[901]["panel_n"] == 8


def test_schools_seen_counts_both_sides(conn):
    for i in range(16):
        add_round(conn, round_id=i, match_id=i, judge_id=900, judge_name="J",
                  side_won=True, gov_school="Alpha", opp_school="Beta")
    profiles = judges.build_judge_profiles(conn, PARAMS, min_rounds=15)
    top5 = dict(profiles[0]["schools_top5"])
    assert top5["Alpha"] == 16
    assert top5["Beta"] == 16


def test_elim_share(conn):
    for i in range(12):
        add_round(conn, round_id=i, match_id=i, judge_id=900, judge_name="J",
                  side_won=True, is_elim=0)
    for i in range(12, 16):
        add_round(conn, round_id=i, match_id=i, judge_id=900, judge_name="J",
                  side_won=True, is_elim=1)
    profiles = judges.build_judge_profiles(conn, PARAMS, min_rounds=15)
    assert profiles[0]["elim_share"] == pytest.approx(4 / 16)


def test_speaks_generosity_is_in_points_not_z(conn):
    from npdl_elo import speaks
    # Two judges see the same 15-round event; judge A always gives 2 points
    # more than judge B for an otherwise identical field, so A's generosity
    # should land close to +1 (half the pooled gap) in raw points.
    for i in range(15):
        add_round(conn, round_id=i, match_id=i, judge_id=901, judge_name="A", side_won=True)
        add_round(conn, round_id=100 + i, match_id=100 + i, judge_id=902, judge_name="B", side_won=True)
        # add_round's gov ballot for match_id m is ballot_id m*10+1, credited
        # to entry m*10+1 - award the speaker points to that same entry id, as
        # if it were a lone debater, so the join actually finds them.
        for match_id, pts in ((i, 28.0), (100 + i, 26.0)):
            entry = match_id * 10 + 1
            conn.execute("INSERT OR IGNORE INTO debaters (person_id) VALUES (?)", (entry,))
            conn.execute("INSERT INTO speaker_points VALUES (?,?,?)",
                         (match_id * 10 + 1, entry, pts))
    profiles = {p["judge_id"]: p for p in judges.build_judge_profiles(conn, PARAMS, min_rounds=15)}
    assert profiles[901]["speaks_mean"] == pytest.approx(28.0)
    assert profiles[902]["speaks_mean"] == pytest.approx(26.0)
    assert profiles[901]["speaks_generosity"] > 0
    assert profiles[902]["speaks_generosity"] < 0


def test_build_judge_profiles_is_deterministic(conn):
    for i in range(16):
        add_round(conn, round_id=i, match_id=i, judge_id=900, judge_name="J", side_won=i % 2 == 0)
    a = judges.build_judge_profiles(conn, PARAMS, min_rounds=15)
    b = judges.build_judge_profiles(conn, PARAMS, min_rounds=15)
    assert a == b
