"""Schedule planner engine (roadmap 2.12)."""
from __future__ import annotations

import pytest

from npdl_elo import db, npdl_planner


@pytest.fixture()
def conn(tmp_path):
    c = db.init(tmp_path / "p.sqlite")
    yield c
    c.close()


def test_rating_band_floors_to_fifty():
    assert npdl_planner._rating_band(1234) == (1200, 1250)
    assert npdl_planner._rating_band(1200) == (1200, 1250)
    assert npdl_planner._rating_band(1249.9) == (1200, 1250)


def test_team_rating_averages_available_partners():
    peak = {1: 1400.0, 2: 1600.0}
    assert npdl_planner._team_rating(None, 1, 2, peak) == 1500.0
    assert npdl_planner._team_rating(None, 1, None, peak) == 1400.0
    assert npdl_planner._team_rating(None, None, None, peak) is None


def test_current_season_calendar_picks_the_latest_season():
    rows = [
        {"name": "A", "start": "2025-10-01"},
        {"name": "B", "start": "2026-09-01"},
        {"name": "C", "start": "2026-10-15"},
    ]
    season, kept = npdl_planner._current_season_calendar(rows)
    assert season == 2026
    assert {r["name"] for r in kept} == {"B", "C"}


def test_current_season_calendar_empty_input():
    assert npdl_planner._current_season_calendar([]) == (None, [])


def test_build_planner_without_npdl_points_table_is_empty(conn):
    result = npdl_planner.build_planner(conn)
    assert result["rows"] == []
    assert result["fields"][0] == "name"


def test_build_planner_end_to_end(conn, monkeypatch):
    # A past edition of "Cal Parli Invitational": one open event, 5 prelims,
    # a final (2 teams break), two eligible entries with points on record.
    conn.execute("INSERT OR REPLACE INTO tournaments VALUES (?,?,?,?,?,?,?,?)",
                 (1, "Cal Parli Invitational", "calparli", "2025-10-04", 2025, "C", "CA", "src"))
    conn.execute("INSERT OR REPLACE INTO events VALUES (?,?,?,?,?,?,?)",
                 (10, 1, "Open Parli", "PAR", "cat", "open", "parli"))
    for seq in range(1, 6):
        conn.execute("INSERT OR REPLACE INTO rounds VALUES (?,?,?,?,?,?,?,?)",
                     (100 + seq, 10, 1, str(seq), "prelim", "2025-10-04", seq, 0))
    conn.execute("INSERT OR REPLACE INTO rounds VALUES (?,?,?,?,?,?,?,?)",
                 (200, 10, 1, "final", "elim", "2025-10-05", 6, 1))
    for eid in (1, 2, 3, 4, 5, 6, 7, 8, 9, 10):
        conn.execute("INSERT OR REPLACE INTO entries VALUES (?,?,?,?,?,?)",
                     (eid, 1, 10, f"S{eid} XY", "A & B", f"S{eid}"))
    conn.execute(
        "INSERT OR REPLACE INTO matches (match_id, round_id, event_id, tourn_id,"
        " section_id, gov_entry, opp_entry, gov_ballots, opp_ballots, n_ballots,"
        " gov_score, sort_key) VALUES (1,200,10,1,1,1,2,3,0,3,1.0,'k0001')")
    conn.execute("CREATE TABLE IF NOT EXISTS debater_ratings (person_id INTEGER PRIMARY KEY, peak_elo REAL)")
    conn.execute("INSERT INTO debater_ratings (person_id, peak_elo) VALUES (1, 1450.0)")
    conn.execute("INSERT INTO debater_ratings (person_id, peak_elo) VALUES (2, 1350.0)")
    from npdl_elo import npdl_points_db as db2
    db2.init_schema(conn)
    conn.execute(
        "INSERT INTO npdl_points VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (1, 10, 1, 2025, "Cal Parli Invitational", "S1", 1, None, 20.0,
         "invitational", 1, "eligible", 1))
    conn.execute(
        "INSERT INTO npdl_points VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (1, 10, 2, 2025, "Cal Parli Invitational", "S2", 2, None, 10.0,
         "invitational", 1, "eligible", 1))
    conn.commit()

    monkeypatch.setattr(npdl_planner.discover, "calendar_rows", lambda refresh=False: [
        {"name": "Cal Parli Invitational", "start": "2026-10-03", "webname": "calparli",
         "tourn_id": None},
    ])
    monkeypatch.setattr(npdl_planner.scope, "match_name", lambda name, candidates: (1, 1.0))

    result = npdl_planner.build_planner(conn)
    assert len(result["rows"]) == 1
    row = dict(zip(result["fields"], result["rows"][0]))
    assert row["name"] == "Cal Parli Invitational"
    assert row["editions_used"] == 1
    assert row["expected_open_field"] == 10
    assert row["note"] == npdl_planner.NOTE
    bands = {tuple(b[:2]): b for b in row["rating_bands"]}
    assert (1400, 1450) in bands or (1350, 1400) in bands
