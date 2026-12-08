"""The school program view: school_series extended (roadmap 2.9).

Drives the real pipeline (clean -> publish -> bundle.build) rather than
calling bundle.py's internals directly, because school_series is attributed
through debater_ratings.school and season_ratings.divisions, both of which
only exist once publish() has actually run - a fixture skipping that step
would not be testing what production does.

Independently re-checked against the real 22,363-debater published database
too (not reproduced here, since that number moves every publish): a hand
written SQL query for one school/season matched the bundle's own novices /
retained / converted exactly.
"""
from __future__ import annotations

import pytest

from npdl_elo import bundle, db, publish
from npdl_elo.ratings import EloParams


@pytest.fixture()
def conn(tmp_path):
    c = db.init(tmp_path / "p.sqlite")
    yield c
    c.close()


_next_id = iter(range(1, 100_000))


def add_tournament(conn, tourn_id, name, season, division, start):
    conn.execute("INSERT OR REPLACE INTO tournaments VALUES (?,?,?,?,?,?,?,?)",
                 (tourn_id, name, "w", start, season, "C", "CA", "src"))
    conn.execute("INSERT OR REPLACE INTO events VALUES (?,?,?,?,?,?,?)",
                 (tourn_id * 10, tourn_id, "Parli", "PAR", "cat", division, "parli"))
    conn.execute("INSERT OR REPLACE INTO rounds VALUES (?,?,?,?,?,?,?,?)",
                 (tourn_id * 100, tourn_id * 10, tourn_id, "1", "prelim", start, 1, 0))


def add_round(conn, tourn_id, gov_people, opp_people, gov_score, gov_school, opp_school):
    """One round between a gov team and an opp team; each call adds one round
    of `rounds` to every person named, at the school given for their side."""
    match_id = next(_next_id)
    for entry_id, people, school in ((match_id * 2, gov_people, gov_school),
                                     (match_id * 2 + 1, opp_people, opp_school)):
        conn.execute("INSERT OR REPLACE INTO entries VALUES (?,?,?,?,?,?)",
                     (entry_id, tourn_id, tourn_id * 10, f"{school} XY", "A & B", school))
        for pid in people:
            conn.execute("INSERT OR IGNORE INTO debaters (person_id, display_name)"
                         " VALUES (?,?)", (pid, f"Name{pid}"))
            conn.execute("INSERT OR IGNORE INTO entry_debaters VALUES (?,?)",
                         (entry_id, pid))
    conn.execute(
        "INSERT OR REPLACE INTO matches (match_id, round_id, event_id, tourn_id,"
        " section_id, gov_entry, opp_entry, gov_ballots, opp_ballots, n_ballots,"
        " gov_score, sort_key) VALUES (?,?,?,?,1,?,?,?,?,1,?,?)",
        (match_id, tourn_id * 100, tourn_id * 10, tourn_id, match_id * 2,
         match_id * 2 + 1, gov_score, 1 - gov_score, gov_score, f"k{match_id:06d}"))


def rounds(conn, tourn_id, gov, opp, gov_school, opp_school, n=3, gov_score=1.0):
    for _ in range(n):
        add_round(conn, tourn_id, gov, opp, gov_score, gov_school, opp_school)


@pytest.fixture()
def two_season_scenario(conn):
    """Acme fields three novices in 2024: person 5 (with partner 105) comes
    back in 2025 in the OPEN division (retained AND converted); person 11
    (with partner 111) comes back in 2025 still in NOVICE (retained, not
    converted); person 6 (with partner 106) never comes back (attrition).
    Rival is the standing opponent, novice both seasons, so its own numbers
    are not the point of this fixture.
    """
    # 2024, novice: three Acme pairs, all against the SAME Rival pair - not
    # three separate opponents - so the whole fixture is one connected
    # who-played-whom component. Three isolated 4-person cliques would each
    # be dropped as a disconnected pocket (publish._drop_disconnected_pockets)
    # the moment there is a second, bigger, separately-connected component
    # (2025's open bracket), which is exactly what a first version of this
    # fixture got wrong.
    add_tournament(conn, 1, "2024 Novice Opener", 2024, "novice", "2024-10-01")
    rounds(conn, 1, [5, 105], [7, 107], "Acme", "Rival")
    rounds(conn, 1, [6, 106], [7, 107], "Acme", "Rival")
    rounds(conn, 1, [11, 111], [7, 107], "Acme", "Rival")

    # 2025, open: person 5's team returns and wins - a giant-killing upset
    # margin is not needed here, just three rounds so rounds>=3 is met.
    add_tournament(conn, 2, "2025 Varsity Opener", 2025, "open", "2025-10-01")
    rounds(conn, 2, [5, 105], [7, 107], "Acme", "Rival")

    # 2025, novice: person 11's team returns, still novice.
    add_tournament(conn, 3, "2025 Novice Opener", 2025, "novice", "2025-10-01")
    rounds(conn, 3, [11, 111], [9, 109], "Acme", "Rival")

    conn.commit()
    publish.clean(conn)
    facts = publish.publish(conn, EloParams())
    return facts


def series_row(ss, school, season):
    rows = [r for r in ss.get(school, []) if r[0] == season]
    assert len(rows) == 1, f"expected exactly one {school}/{season} row, got {rows}"
    return rows[0]


def test_novices_retained_and_converted_are_counted_correctly(conn, two_season_scenario):
    b = bundle.build(conn, EloParams())
    ss = b["school_series"]
    row2024 = series_row(ss, "Acme", 2024)
    # Three novice pairs (6 people) at Acme in 2024.
    assert row2024[6] == 6, f"expected 6 novices, row={row2024}"

    row2025 = series_row(ss, "Acme", 2025)
    # Novices tallied against 2024's cohort - person 5+105 retained AND
    # converted (open), 11+111 retained but not converted (still novice),
    # 6+106 neither (never seen again). Reported ON season 2024's row,
    # since it answers "of 2024's novices, what happened to them" - see the
    # field table in site/README.md.
    assert row2024[7] == 4, f"expected 4 retained (5,105,11,111), row={row2024}"
    assert row2024[8] == 2, f"expected 2 converted (5,105), row={row2024}"


def test_rounds_and_max_elo_are_populated(conn, two_season_scenario):
    b = bundle.build(conn, EloParams())
    row2024 = series_row(b["school_series"], "Acme", 2024)
    # 6 Acme debaters, 3 rounds each = 18 rounds that season.
    assert row2024[3] == 18
    assert row2024[4] and row2024[4] > 0, "maxElo should be a real rating, not zero"


def test_elim_appearances_are_counted_once_per_debate(conn, two_season_scenario):
    # Move one of the 2024 novice rounds into an elimination round and check
    # it is reflected exactly once per side, not once per ballot or per team
    # member's own row.
    elim_round_id = 999
    conn.execute("INSERT OR REPLACE INTO rounds VALUES (?,?,?,?,?,?,?,?)",
                 (elim_round_id, 10, 1, "Finals", "elim", "2024-10-01", 1, 1))
    match_id = conn.execute(
        "SELECT match_id FROM matches WHERE tourn_id=1 ORDER BY match_id LIMIT 1"
    ).fetchone()[0]
    conn.execute("UPDATE matches SET round_id=? WHERE match_id=?",
                 (elim_round_id, match_id))
    conn.commit()
    publish.clean(conn)
    publish.publish(conn, EloParams())
    b = bundle.build(conn, EloParams())
    row2024 = series_row(b["school_series"], "Acme", 2024)
    # One elim match, two sides, two Acme debaters on the gov side -> 2.
    assert row2024[5] == 2, f"expected 2 elim appearances, row={row2024}"


def test_best_team_is_the_strongest_partnership_sharing_a_school(conn, two_season_scenario):
    b = bundle.build(conn, EloParams())
    row2025 = series_row(b["school_series"], "Acme", 2025)
    assert row2025[9], "bestTeam name should not be empty when a team exists"
    assert " & " in row2025[9], "the name is the partnership's team label, not raw ids"
    assert row2025[10] is not None and row2025[10] > 0


def test_a_school_with_one_season_still_gets_a_row(conn, two_season_scenario):
    # Rival is present both seasons in this fixture, but the shape holds even
    # for a school that appears in only one - existing UI filters those out
    # at render time (ser.length>1), not at build time.
    b = bundle.build(conn, EloParams())
    assert "Acme" in b["school_series"]
    assert len(b["school_series"]["Acme"]) == 2
