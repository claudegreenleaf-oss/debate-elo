"""Cleaning pass and the materialised, queryable layer."""
from __future__ import annotations

import pytest

from npdl_elo import db, publish
from npdl_elo.ratings import EloParams


@pytest.fixture()
def conn(tmp_path):
    c = db.init(tmp_path / "p.sqlite")
    yield c
    c.close()


def add_tournament(conn, tourn_id, name, season=2024, start="2024-10-01"):
    conn.execute("INSERT OR REPLACE INTO tournaments VALUES (?,?,?,?,?,?,?,?)",
                 (tourn_id, name, "w", start, season, "C", "CA", "src"))
    conn.execute("INSERT OR REPLACE INTO events VALUES (?,?,?,?,?,?)",
                 (tourn_id * 10, tourn_id, "Open Parli", "PAR", "cat", "open"))
    conn.execute("INSERT OR REPLACE INTO rounds VALUES (?,?,?,?,?,?,?,?)",
                 (tourn_id * 100, tourn_id * 10, tourn_id, "1", "prelim", start, 1, 0))


def add_match(conn, tourn_id, match_id, gov_people, opp_people, gov_score=1.0,
              school="Nueva"):
    for entry, people in ((match_id * 2, gov_people), (match_id * 2 + 1, opp_people)):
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
        (match_id, tourn_id * 100, tourn_id * 10, tourn_id, match_id * 2,
         match_id * 2 + 1, gov_score, 1 - gov_score, gov_score, f"k{match_id:04d}"),
    )


def populated(conn):
    add_tournament(conn, 1, "Cal Parli Invitational")
    for i in range(1, 12):
        add_match(conn, 1, i, [1, 2], [3, 4], gov_score=1.0 if i % 2 else 0.0)
    conn.commit()


# --- cleaning ----------------------------------------------------------------

def test_practice_tournaments_are_removed(conn):
    populated(conn)
    add_tournament(conn, 2, "Test Tournament DO NOT USE")
    add_match(conn, 2, 500, [7, 8], [9, 10])
    conn.commit()
    stats = publish.clean(conn)
    assert stats["junk_tournaments_removed"] == 1
    names = [r[0] for r in conn.execute("SELECT name FROM tournaments")]
    assert names == ["Cal Parli Invitational"]


def test_real_tournaments_survive_cleaning(conn):
    populated(conn)
    publish.clean(conn)
    assert conn.execute("SELECT COUNT(*) FROM matches").fetchone()[0] == 11


def test_junk_tournament_matches_are_removed_too(conn):
    populated(conn)
    add_tournament(conn, 2, "Practice Scrimmage")
    add_match(conn, 2, 500, [7, 8], [9, 10])
    conn.commit()
    publish.clean(conn)
    assert conn.execute(
        "SELECT COUNT(*) FROM matches WHERE tourn_id=2").fetchone()[0] == 0


def test_empty_tournaments_are_dropped(conn):
    populated(conn)
    add_tournament(conn, 3, "Cancelled Invitational")
    conn.commit()
    stats = publish.clean(conn)
    assert stats["empty_tournaments_removed"] == 1


def test_school_whitespace_is_normalised(conn):
    populated(conn)
    conn.execute("UPDATE entries SET school='  Nueva   School  ' WHERE entry_id=2")
    conn.commit()
    publish.clean(conn)
    schools = {r[0] for r in conn.execute("SELECT DISTINCT school FROM entries")}
    assert "Nueva School" in schools


def test_blank_schools_become_null(conn):
    populated(conn)
    conn.execute("UPDATE entries SET school='   ' WHERE entry_id=2")
    conn.commit()
    publish.clean(conn)
    assert conn.execute(
        "SELECT COUNT(*) FROM entries WHERE school=''").fetchone()[0] == 0


def test_impossible_speaker_points_removed(conn):
    populated(conn)
    conn.execute("INSERT INTO ballots VALUES (1,1,2,900,'J',1,1)")
    conn.execute("INSERT INTO speaker_points VALUES (1,1,-4.0)")
    conn.execute("INSERT INTO speaker_points VALUES (1,2,850.0)")
    conn.execute("INSERT INTO speaker_points VALUES (1,3,28.0)")
    conn.commit()
    stats = publish.clean(conn)
    assert stats["impossible_speaks_removed"] == 2
    assert conn.execute("SELECT COUNT(*) FROM speaker_points").fetchone()[0] == 1


def test_cleaning_is_idempotent(conn):
    populated(conn)
    publish.clean(conn)
    before = conn.execute("SELECT COUNT(*) FROM matches").fetchone()[0]
    second = publish.clean(conn)
    assert conn.execute("SELECT COUNT(*) FROM matches").fetchone()[0] == before
    assert second["junk_tournaments_removed"] == 0


# --- materialisation ---------------------------------------------------------

def test_publish_materialises_ratings(conn):
    populated(conn)
    facts = publish.publish(conn, EloParams())
    assert facts["debaters"] == 4
    rows = conn.execute("SELECT * FROM debater_ratings ORDER BY elo DESC").fetchall()
    assert len(rows) == 4
    assert all(r["rounds"] == 11 for r in rows)


def test_ratings_are_queryable_by_sql(conn):
    populated(conn)
    publish.publish(conn, EloParams())
    row = conn.execute(
        "SELECT name, elo FROM v_debaters ORDER BY elo DESC LIMIT 1").fetchone()
    assert row["name"] is not None and row["elo"] is not None


def test_match_view_names_the_winner(conn):
    populated(conn)
    publish.publish(conn, EloParams())
    winners = {r["winner"] for r in conn.execute("SELECT winner FROM v_matches")}
    assert winners <= {"GOV", "OPP", "SPLIT"}
    assert "GOV" in winners and "OPP" in winners


def test_debater_rounds_view_covers_both_sides(conn):
    populated(conn)
    publish.publish(conn, EloParams())
    n = conn.execute(
        "SELECT COUNT(*) FROM v_debater_rounds WHERE person_id=1").fetchone()[0]
    assert n == 11
    sides = {r[0] for r in conn.execute("SELECT DISTINCT side FROM v_debater_rounds")}
    assert sides == {"GOV", "OPP"}


def test_partnerships_are_materialised(conn):
    populated(conn)
    publish.publish(conn, EloParams())
    row = conn.execute("SELECT * FROM partnerships").fetchone()
    assert row["rounds"] == 11
    assert row["person_a"] < row["person_b"]


def test_school_view_aggregates(conn):
    populated(conn)
    publish.publish(conn, EloParams())
    row = conn.execute("SELECT * FROM v_schools").fetchone()
    assert row["debaters"] == 4
    assert row["rounds"] == 44


def test_tournament_view_counts_matches(conn):
    populated(conn)
    publish.publish(conn, EloParams())
    row = conn.execute("SELECT * FROM v_tournaments").fetchone()
    assert row["matches"] == 11
    assert row["debaters"] == 4


def test_data_quality_table_written(conn):
    populated(conn)
    publish.publish(conn, EloParams())
    facts = dict(conn.execute("SELECT check_name, value FROM data_quality").fetchall())
    assert facts["matches"] == "11"
    assert "gov_win_rate" in facts


def test_publish_is_repeatable(conn):
    populated(conn)
    publish.publish(conn, EloParams())
    publish.publish(conn, EloParams())
    assert conn.execute("SELECT COUNT(*) FROM debater_ratings").fetchone()[0] == 4


def test_uncertain_names_are_flagged(conn):
    populated(conn)
    conn.execute("UPDATE debaters SET display_name='Liu/Chen? #1' WHERE person_id=1")
    conn.commit()
    publish.publish(conn, EloParams())
    row = conn.execute(
        "SELECT name_certain FROM debater_ratings WHERE person_id=1").fetchone()
    assert row["name_certain"] == 0
