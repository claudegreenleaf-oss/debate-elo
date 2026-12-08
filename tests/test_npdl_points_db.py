"""Building npdl_points.py's inputs from the database, and materialising
npdl_points / npdl_season_points end to end on a small hand-built tournament.

`scope_mod.resolve` is monkeypatched everywhere here to avoid any network
access (it otherwise fetches the NPDL's rankings sheets); a mode of 'none'
means the scope gate in `materialise` is a no-op, which is what every one of
these tournaments needs since none of them exist on a real published sheet.
`fetch.tournament_dump` is likewise stubbed to `None` by default (these
tourn_ids are fictional, so a real fetch would either hit the network or a
false "known miss") - build_event_facts then falls back to the DB-only path,
same as a season with no cached dump at all. Tests that need dump-based
behaviour (round width from raw ballots, phantom same-school pairs) override
it per-test.
"""
from __future__ import annotations

import json

import pytest

from npdl_elo import db
from npdl_elo import npdl_points as pts
from npdl_elo import npdl_points_db as db2


@pytest.fixture()
def conn(tmp_path, monkeypatch):
    c = db.init(tmp_path / "p.sqlite")
    monkeypatch.setattr(db2.fetch, "tournament_dump", lambda tid, refresh=False: None)
    monkeypatch.setattr(
        db2, "scope_mod",
        type("S", (), {"resolve": staticmethod(
            lambda conn, refresh=False: {"keep": set(), "seasons": {}})})(),
    )
    yield c
    c.close()


def add_open_event(conn, tourn_id, event_id, name, season=2025, start="2025-10-04"):
    conn.execute("INSERT OR REPLACE INTO tournaments VALUES (?,?,?,?,?,?,?,?)",
                 (tourn_id, name, "w", start, season, "C", "CA", "src"))
    conn.execute("INSERT OR REPLACE INTO events VALUES (?,?,?,?,?,?,?)",
                 (event_id, tourn_id, "Open Parli", "PAR", "cat", "open", "parli"))


def add_prelim_round(conn, event_id, tourn_id, round_id, seq, start):
    conn.execute("INSERT OR REPLACE INTO rounds VALUES (?,?,?,?,?,?,?,?)",
                 (round_id, event_id, tourn_id, str(seq), "prelim", start, seq, 0))


def add_elim_round(conn, event_id, tourn_id, round_id, seq, start):
    conn.execute("INSERT OR REPLACE INTO rounds VALUES (?,?,?,?,?,?,?,?)",
                 (round_id, event_id, tourn_id, "elim", "elim", start, seq, 1))


def add_entry(conn, entry_id, tourn_id, event_id, school, persons):
    conn.execute("INSERT OR REPLACE INTO entries VALUES (?,?,?,?,?,?)",
                 (entry_id, tourn_id, event_id, f"{school} XY", "A & B", school))
    for pid in persons:
        conn.execute("INSERT OR IGNORE INTO debaters (person_id, display_name, last_name)"
                     " VALUES (?,?,?)", (pid, f"Name{pid}", f"Last{pid}"))
        conn.execute("INSERT OR IGNORE INTO entry_debaters VALUES (?,?)", (entry_id, pid))


def add_match(conn, match_id, round_id, event_id, tourn_id, gov_entry, opp_entry,
              gov_score, n_ballots=3):
    conn.execute(
        "INSERT OR REPLACE INTO matches (match_id, round_id, event_id, tourn_id,"
        " section_id, gov_entry, opp_entry, gov_ballots, opp_ballots, n_ballots,"
        " gov_score, sort_key) VALUES (?,?,?,?,1,?,?,?,?,?,?,?)",
        (match_id, round_id, event_id, tourn_id, gov_entry, opp_entry,
         gov_score * n_ballots, (1 - gov_score) * n_ballots, n_ballots,
         gov_score, f"k{match_id:04d}"),
    )


def _build_16_team_invitational(conn, tourn_id=1, event_id=10, name="Cal Parli Invitational"):
    """16 two-person teams, 5 schools+, 5 prelims, breaks top 4 to semis+finals.

    Entry 1 wins every prelim (5-0) and wins the final -> champion.
    Entry 2 loses the final -> finals (runner-up).
    Entries 3,4 lose in semis.
    Entries 5..16 do not break, with assorted prelim records.
    """
    add_open_event(conn, tourn_id, event_id, name)
    for seq in range(1, 6):
        add_prelim_round(conn, event_id, tourn_id, round_id=100 + seq, seq=seq, start="2025-10-04")
    add_elim_round(conn, event_id, tourn_id, round_id=200, seq=6, start="2025-10-05")  # semis, 2 rooms
    add_elim_round(conn, event_id, tourn_id, round_id=201, seq=7, start="2025-10-05")  # final, 1 room

    schools = [f"School{i}" for i in range(1, 9)]  # 8 distinct schools, 16 entries (2 each)
    for i in range(1, 17):
        add_entry(conn, i, tourn_id, event_id, schools[(i - 1) % 8], (1000 + i, 2000 + i))

    # Prelims: entry 1 goes 5-0 (beats 2..6 in order); everyone else split
    # so nobody but 1 has a clean record, keeping the hand-count simple.
    mid = 300
    opponents = [2, 3, 4, 5, 6]
    for opp in opponents:
        add_match(conn, mid, 100 + opponents.index(opp) + 1, event_id, tourn_id, 1, opp, 1.0)
        mid += 1
    # entry 2: loses to 1 (round1), then wins its other 4 prelims (7,8,9,10) -> 4-1
    for seq, opp in zip((2, 3, 4, 5), (7, 8, 9, 10)):
        add_match(conn, mid, 100 + seq, event_id, tourn_id, 2, opp, 1.0)
        mid += 1
    # entries 3,4: one prelim win/loss vs each other, rest filler byes are
    # skipped (untracked prelims are fine - only records used in assertions matter)
    add_match(conn, mid, 105, event_id, tourn_id, 3, 4, 1.0)
    mid += 1
    # entries 5..16: filler prelims so all 16 clear the field-size threshold
    # (XXI.1.D needs 10+ teams) - the exact record does not matter here.
    fillers = [(5, 6), (7, 8), (9, 10), (11, 12), (13, 14), (15, 16)]
    for seq in range(1, 6):
        for a, b in fillers:
            add_match(conn, mid, 100 + seq, event_id, tourn_id, a, b, 1.0 if seq % 2 else 0.0)
            mid += 1

    # Elims: semis (round 200) - 1 beats 3, 2 beats 4. Final (round 201) - 1 beats 2.
    add_match(conn, mid, 200, event_id, tourn_id, 1, 3, 1.0); mid += 1
    add_match(conn, mid, 200, event_id, tourn_id, 2, 4, 1.0); mid += 1
    add_match(conn, mid, 201, event_id, tourn_id, 1, 2, 1.0); mid += 1
    conn.commit()


def test_entry_elim_results_champion_and_finals(conn):
    _build_16_team_invitational(conn)
    results = db2.entry_elim_results(conn, 10)
    assert results[1].value == pts.ELIM_VALUE["champion"]
    assert results[2].value == pts.ELIM_VALUE["finals"]
    assert results[3].value == pts.ELIM_VALUE["semis"]
    assert results[4].value == pts.ELIM_VALUE["semis"]
    assert results[1].wins == 2   # beat 3 in semis, beat 2 in final
    assert results[2].wins == 1   # beat 4 in semis, lost the final


def test_first_elim_size_counts_the_semis_round(conn):
    _build_16_team_invitational(conn)
    assert db2.first_elim_size(conn, 10) == 4    # entries 1,2,3,4 in the semis


def test_eligible_entries_excludes_two_plus_forfeits(conn):
    _build_16_team_invitational(conn)
    # 1, 2 and the 5..16 fillers all play every one of the 5 prelim rounds;
    # 3 and 4 play only one recorded prelim (all their other rounds are
    # missing from this fixture), which is 2+ short and drops them out.
    eligible = db2.eligible_entries(conn, 10, num_prelims=5)
    assert 1 in eligible and 2 in eligible and 9 in eligible
    assert 3 not in eligible and 4 not in eligible


def test_build_event_facts_and_score_event_end_to_end(conn):
    _build_16_team_invitational(conn)
    fact = db2.build_event_facts(conn, 1, 10, "Cal Parli Invitational", 2025, "2025-10-04")
    assert fact.first_elim_size == 4
    scored, unscored = db2.score_event(fact)
    by_entry = {row["entry_id"]: row for row in scored}
    assert by_entry[1]["rule"] == "invitational"
    assert by_entry[1]["eligible"] is True
    # Entry 1: 5-0 prelims, champion of a small field. Exact number depends on
    # the field-size table; what matters here is it beats entry 2's (runner-up).
    assert by_entry[1]["points"] >= by_entry[2]["points"] > 0
    assert not unscored   # every entry in this fixture has a decidable elim_reached


def test_toc_tournament_routes_to_toc_points(conn):
    add_open_event(conn, 2, 20, "National Parliamentary Debate League NPDL TOC")
    add_prelim_round(conn, 20, 2, 300, 1, "2025-11-01")
    add_elim_round(conn, 20, 2, 400, 2, "2025-11-02")
    add_entry(conn, 1, 2, 20, "SchoolA", (1, 2))
    add_entry(conn, 2, 2, 20, "SchoolB", (3, 4))
    add_match(conn, 900, 300, 20, 2, 1, 2, 1.0, n_ballots=3)   # entry 1 wins 3-0 prelim
    add_match(conn, 901, 400, 20, 2, 1, 2, 1.0, n_ballots=3)   # entry 1 wins the final
    conn.commit()
    fact = db2.build_event_facts(conn, 2, 20, "National Parliamentary Debate League NPDL TOC",
                                  2025, "2025-11-01")
    scored, unscored = db2.score_event(fact)
    by_entry = {row["entry_id"]: row for row in scored}
    assert by_entry[1]["rule"] == "toc"
    # 2*3 (prelim ballots) + 2 (broke) - penalty(break% 100%->0) + 4*1 (elim win) + 2 (champion)
    assert by_entry[1]["points"] == 14


def test_a_league_named_tournament_is_scored_as_an_invitational(conn):
    """The NPDL's own per-team tab scores every CHSSA member-league
    tournament on XXI.3.A's invitational record table, never XXI.4.B's: all
    191 W-L rows across the 2024 and 2025 tabs, at 24 league tournaments, use
    4/7/8 for 2-1/3-1/3-0 rather than 2/4/5. XXI.4.B only ever applies to a
    league's first three tournaments of the season, which a Tabroom title
    does not say, so the name alone must not route here."""
    add_open_event(conn, 3, 30, "CFL Fall League Day 1")
    for seq in range(1, 5):
        add_prelim_round(conn, 30, 3, 500 + seq, seq, "2025-09-15")
    add_entry(conn, 1, 3, 30, "SchoolA", (1, 2))
    add_entry(conn, 2, 3, 30, "SchoolB", (3, 4))
    for seq in range(1, 5):
        add_match(conn, 700 + seq, 500 + seq, 30, 3, 1, 2, 1.0)   # entry 1 goes 4-0
    conn.commit()
    fact = db2.build_event_facts(conn, 3, 30, "CFL Fall League Day 1", 2025, "2025-09-15")
    scored, _ = db2.score_event(fact)
    by_entry = {row["entry_id"]: row for row in scored}
    assert by_entry[1]["rule"] == "invitational"
    # Two teams is under XXI.1.D's floor, so the invitational gate zeroes it
    # rather than paying XXI.4.B's 9 for a 4-0.
    assert by_entry[1]["points"] == 0
    assert pts.chssa_league_points(4, 0) == 9   # the rule itself is unchanged


def test_qualifier_tournament_is_reported_unscored(conn):
    add_open_event(conn, 4, 40, "CHSSA State Qualifier - Southern Section")
    add_prelim_round(conn, 40, 4, 800, 1, "2025-04-01")
    add_entry(conn, 1, 4, 40, "SchoolA", (1, 2))
    add_entry(conn, 2, 4, 40, "SchoolB", (3, 4))
    add_match(conn, 950, 800, 40, 4, 1, 2, 1.0)
    conn.commit()
    fact = db2.build_event_facts(conn, 4, 40, "CHSSA State Qualifier - Southern Section",
                                  2025, "2025-04-01")
    assert fact.unscored_reason is None    # real rounds exist; only the routing is unscored
    scored, unscored = db2.score_event(fact)
    assert not scored
    reasons = {u["entry_id"]: u["reason"] for u in unscored}
    assert "XXI.4.C" in reasons[1] and "XXI.4.C" in reasons[2]


def test_no_elims_but_many_rounds_is_unscored(conn):
    add_open_event(conn, 5, 50, "Mystery Format Invitational")
    for seq in range(1, 8):
        add_prelim_round(conn, 50, 5, 600 + seq, seq, "2025-10-04")
    add_entry(conn, 1, 5, 50, "SchoolA", (1, 2))
    conn.commit()
    fact = db2.build_event_facts(conn, 5, 50, "Mystery Format Invitational", 2025, "2025-10-04")
    assert fact.unscored_reason and "XXI.6.A" in fact.unscored_reason


# =============================================================================
# XXI.5: walkovers/closeouts from a synthetic raw dump (no DB needed).
# =============================================================================

def _section(entries_and_flags):
    """entries_and_flags: list of (entry_id, won, bye, forfeit)."""
    ballots = []
    for entry, won, bye, forfeit in entries_and_flags:
        ballots.append({
            "entry": entry, "bye": bye, "forfeit": forfeit,
            "scores": [{"tag": "winloss", "value": 1 if won else 0}],
        })
    return {"ballots": ballots}


def _dump_with_elim_section(section):
    return {"categories": [{"events": [{"id": 99, "rounds": [
        {"type": "elim", "sections": [section]},
    ]}]}]}


def test_same_school_walkover_detected():
    """XXI.5.C gives the 2-point BONUS to the team being walked over (entry 2,
    which forfeited the room) and the 2-point PENALTY to the team that
    advanced without debating (entry 1)."""
    section = _section([(1, True, False, False), (2, False, False, True)])
    dump = _dump_with_elim_section(section)
    out = db2.detect_walkovers_and_closeouts(dump, 99, {1: "Lynbrook", 2: "Lynbrook"})
    assert out[2].got_walked_over == 1
    assert out[1].walked_over_others_times == 1
    assert out[2].as_adjustment() == 2
    assert out[1].as_adjustment() == -2


def test_different_school_forfeit_gets_no_walkover_bonus():
    section = _section([(1, True, False, False), (2, False, False, True)])
    dump = _dump_with_elim_section(section)
    out = db2.detect_walkovers_and_closeouts(dump, 99, {1: "Lynbrook", 2: "Saratoga"})
    assert 1 not in out or out[1].got_walked_over == 0
    assert 2 not in out or out[2].walked_over_others_times == 0


def test_same_school_closeout_detected():
    section = _section([(1, True, False, False), (2, True, False, False)])
    dump = _dump_with_elim_section(section)
    out = db2.detect_walkovers_and_closeouts(dump, 99, {1: "Lynbrook", 2: "Lynbrook"})
    assert out[1].closeouts == 1
    assert out[2].closeouts == 1


def test_pure_bye_with_no_opponent_gets_no_adjustment():
    section = _section([(1, True, True, False)])
    dump = _dump_with_elim_section(section)
    out = db2.detect_walkovers_and_closeouts(dump, 99, {1: "Lynbrook"})
    assert out.get(1, pts.Walkovers()).got_walked_over == 0
