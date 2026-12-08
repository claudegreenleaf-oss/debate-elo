"""Scouting export (2.3) and tournament recap (2.2): bundle.py's new fields.

Builds a small synthetic tournament directly against the schema, the same way
tests/test_publish.py does, rather than importing its helpers - each test file
here stays self-contained.
"""
from __future__ import annotations

import pytest

from npdl_elo import bundle, db, enrich, publish
from npdl_elo.ratings import EloParams


@pytest.fixture()
def conn(tmp_path):
    c = db.init(tmp_path / "recap.sqlite")
    yield c
    c.close()


def add_tournament(conn, tourn_id, name, season=2024, start="2024-10-01"):
    conn.execute("INSERT OR REPLACE INTO tournaments VALUES (?,?,?,?,?,?,?,?)",
                 (tourn_id, name, "w", start, season, "C", "CA", "src"))
    conn.execute("INSERT OR REPLACE INTO events VALUES (?,?,?,?,?,?,?)",
                 (tourn_id * 10, tourn_id, "Open Parli", "PAR", "cat", "open", "parli"))
    conn.execute("INSERT OR REPLACE INTO rounds VALUES (?,?,?,?,?,?,?,?)",
                 (tourn_id * 100, tourn_id * 10, tourn_id, "1", "prelim", start, 1, 0))


def add_match(conn, tourn_id, match_id, gov_people, opp_people, gov_score=1.0,
             gov_school="Nueva", opp_school="Menlo", round_id=None, entry_base=None):
    entry_base = entry_base if entry_base is not None else match_id * 2
    for entry, people, school in ((entry_base, gov_people, gov_school),
                                  (entry_base + 1, opp_people, opp_school)):
        conn.execute("INSERT OR REPLACE INTO entries VALUES (?,?,?,?,?,?)",
                     (entry, tourn_id, tourn_id * 10, f"{school} XY", "A & B", school))
        for pid in people:
            conn.execute("INSERT OR IGNORE INTO debaters (person_id, display_name)"
                         " VALUES (?,?)", (pid, f"Name{pid}"))
            conn.execute("INSERT OR IGNORE INTO entry_debaters VALUES (?,?)", (entry, pid))
    conn.execute(
        "INSERT OR REPLACE INTO matches (match_id, round_id, event_id, tourn_id,"
        " section_id, gov_entry, opp_entry, gov_ballots, opp_ballots, n_ballots,"
        " gov_score, sort_key) VALUES (?,?,?,?,1,?,?,?,?,1,?,?)",
        (match_id, round_id or tourn_id * 100, tourn_id * 10, tourn_id, entry_base,
         entry_base + 1, gov_score, 1 - gov_score, gov_score, f"k{match_id:04d}"),
    )


def add_elim_round(conn, tourn_id, round_id, label, seq):
    conn.execute("INSERT OR REPLACE INTO rounds VALUES (?,?,?,?,?,?,?,?)",
                 (round_id, tourn_id * 10, tourn_id, label, "elim",
                  "2024-10-02", seq, 1))


def test_history_already_carries_person_ids_on_both_sides_of_a_match(conn):
    """Deliverable 1(d): a head-to-head lookup needs the OPPONENT's person ids
    on every round, not just the debater's own. enrich.replay's history row 8
    is exactly that - it should not need to be added, only checked."""
    add_tournament(conn, 1, "Cal Parli")
    add_match(conn, 1, 1, [1, 2], [3, 4])
    conn.commit()
    replay = enrich.replay(conn, EloParams())
    assert set(replay["history"][1][0][8]) == {3, 4}
    assert set(replay["history"][3][0][8]) == {1, 2}


def test_gov_and_opp_records_split_correctly(conn):
    add_tournament(conn, 1, "Cal Parli")
    # Debater 1 sits gov twice (one win, one loss) and never sits opp.
    add_match(conn, 1, 1, [1, 2], [3, 4], gov_score=1.0)
    add_match(conn, 1, 2, [1, 5], [6, 7], gov_score=0.0,
             round_id=1 * 100, entry_base=100)
    conn.commit()
    publish.publish(conn, EloParams())
    data = bundle.build(conn, EloParams(), min_rounds=0)
    fields = data["debaters"]["fields"]
    i_pid, i_gw, i_gl, i_ow, i_ol = (fields.index("person_id"), fields.index("gov_w"),
                                    fields.index("gov_l"), fields.index("opp_w"),
                                    fields.index("opp_l"))
    row = next(r for r in data["debaters"]["rows"] if r[i_pid] == 1)
    assert (row[i_gw], row[i_gl], row[i_ow], row[i_ol]) == (1.0, 1.0, 0.0, 0.0)


def test_season_ranks_now_carries_wins(conn):
    add_tournament(conn, 1, "Cal Parli", season=2024)
    add_match(conn, 1, 1, [1, 2], [3, 4], gov_score=1.0)
    conn.commit()
    publish.publish(conn, EloParams())
    data = bundle.build(conn, EloParams())
    assert "wins" in data["season_ranks"]["fields"]


def test_champions_reads_the_winner_of_the_deepest_elim_round(conn):
    add_tournament(conn, 1, "Cal Parli")
    add_elim_round(conn, 1, 9001, "final", seq=1)
    add_match(conn, 1, 1, [1, 2], [3, 4], gov_score=1.0, round_id=9001, entry_base=200)
    conn.commit()
    champs = bundle._champions(conn)
    assert len(champs[1]) == 1
    division, label, school, pids = champs[1][0]
    assert set(pids) == {1, 2}


def test_a_split_final_crowns_nobody(conn):
    add_tournament(conn, 1, "Cal Parli")
    add_elim_round(conn, 1, 9001, "final", seq=1)
    add_match(conn, 1, 1, [1, 2], [3, 4], gov_score=0.5, round_id=9001, entry_base=200)
    conn.commit()
    champs = bundle._champions(conn)
    assert champs.get(1, []) == []


def test_recap_finds_the_biggest_upset_by_the_engines_own_forecast(conn):
    """A newcomer (BASE_RATING) beating an established, clearly-stronger side
    is the upset; a coin-flip round between two newcomers is not."""
    add_tournament(conn, 1, "Cal Parli", start="2024-10-01")
    # Build up debaters 10/11 as strong before the upset round, then have the
    # newcomers (1, 2) beat them.
    for i, mid in enumerate(range(1, 9)):
        add_match(conn, 1, mid, [10, 11], [20 + i, 21 + i], gov_score=1.0,
                 round_id=1 * 100, entry_base=mid * 2)
    add_match(conn, 1, 100, [1, 2], [10, 11], gov_score=1.0,
             round_id=1 * 100, entry_base=9000)
    conn.commit()
    replay = enrich.replay(conn, EloParams())
    results = bundle._results(conn)
    recap = bundle._recap(conn, replay, results)
    upset_rows = recap["1"]["upsets"]
    assert upset_rows, "expected at least one scored upset"
    top = upset_rows[0]
    assert set(top[3]) == {1, 2}   # winners
    assert set(top[4]) == {10, 11}  # losers
    assert top[0] < 0.5             # the engine did not favour the winners


def test_recap_debut_with_winning_record(conn):
    add_tournament(conn, 1, "Cal Parli")
    add_match(conn, 1, 1, [1, 2], [3, 4], gov_score=1.0,
             round_id=1 * 100, entry_base=10)
    add_match(conn, 1, 2, [1, 2], [5, 6], gov_score=1.0,
             round_id=1 * 100, entry_base=20)
    add_match(conn, 1, 3, [1, 2], [7, 8], gov_score=0.0,
             round_id=1 * 100, entry_base=30)
    conn.commit()
    replay = enrich.replay(conn, EloParams())
    results = bundle._results(conn)
    recap = bundle._recap(conn, replay, results)
    debut_ids = {row[0] for row in recap["1"]["debuts"]}
    assert 1 in debut_ids and 2 in debut_ids   # 2-1 at their first tournament


def test_recap_is_deterministic(conn):
    add_tournament(conn, 1, "Cal Parli")
    add_elim_round(conn, 1, 9001, "final", seq=1)
    add_match(conn, 1, 1, [1, 2], [3, 4], gov_score=1.0, round_id=9001, entry_base=200)
    add_match(conn, 1, 2, [5, 6], [7, 8], gov_score=0.0,
             round_id=1 * 100, entry_base=300)
    conn.commit()
    replay = enrich.replay(conn, EloParams())
    results = bundle._results(conn)
    a = bundle._recap(conn, replay, results)
    b = bundle._recap(conn, replay, results)
    assert a == b
