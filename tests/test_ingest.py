"""Section -> match extraction, the step where bad data becomes fake results."""
from __future__ import annotations

import pytest

from npdl_elo import db, ingest
from npdl_elo.config import classify_event, season_of


def _ballot(entry, side, won, speakers=(), bid=None):
    scores = []
    if won is not None:
        scores.append({"tag": "winloss", "value": won})
    for i, (pid, pts) in enumerate(speakers):
        scores.append({"tag": "point", "speaker": pid, "value": pts})
    return {
        "id": bid or (entry * 100 + side),
        "entry": entry,
        "side": side,
        "scores": scores,
        "entry_code": f"School{entry} XY",
        "entry_name": f"Name{entry}A & Name{entry}B",
        "judge_person": 900 + side,
    }


def _section(ballots, sid=1):
    return {"id": sid, "ballots": ballots}


@pytest.fixture()
def conn(tmp_path):
    c = db.init(tmp_path / "t.sqlite")
    c.execute("INSERT INTO tournaments VALUES (1,'T','t','2024-10-01',2024,'C','CA','x')")
    c.execute("INSERT INTO events VALUES (10,1,'Open Parli','PAR','cat','open','parli')")
    c.execute("INSERT INTO rounds VALUES (100,10,1,'1','prelim','2024-10-01',1,0)")
    yield c
    c.close()


def _ingest(conn, section):
    return ingest._ingest_section(conn, section, 100, 10, 1, "k", {})


def test_single_judge_decision(conn):
    section = _section([
        _ballot(1, 1, 1, [(11, 28.0), (12, 27.5)]),
        _ballot(2, 2, 0, [(21, 27.0), (22, 26.5)]),
    ])
    assert _ingest(conn, section) is True
    row = conn.execute("SELECT * FROM matches").fetchone()
    assert (row["gov_entry"], row["opp_entry"]) == (1, 2)
    assert row["gov_score"] == 1.0
    assert row["n_ballots"] == 1


def test_panel_split_gives_fractional_score(conn):
    # 2-1 for opposition across a three-judge panel.
    ballots = []
    for j, (g, o) in enumerate([(1, 0), (0, 1), (0, 1)]):
        ballots.append(_ballot(1, 1, g, [(11, 28.0), (12, 27.5)], bid=1000 + j))
        ballots.append(_ballot(2, 2, o, [(21, 27.0), (22, 26.5)], bid=2000 + j))
    assert _ingest(conn, _section(ballots)) is True
    row = conn.execute("SELECT * FROM matches").fetchone()
    assert row["n_ballots"] == 3
    assert row["gov_ballots"] == 1 and row["opp_ballots"] == 2
    assert row["gov_score"] == pytest.approx(1 / 3)


def test_bye_is_not_a_match(conn):
    """A team alone in the room did not beat anybody."""
    assert _ingest(conn, _section([_ballot(1, 1, None, [])])) is False
    assert conn.execute("SELECT COUNT(*) FROM matches").fetchone()[0] == 0


def test_section_without_decisions_is_dropped(conn):
    section = _section([_ballot(1, 1, None), _ballot(2, 2, None)])
    assert _ingest(conn, section) is False


def test_double_win_is_rejected(conn):
    """Both teams marked as winning is a data fault, not a result."""
    section = _section([_ballot(1, 1, 1), _ballot(2, 2, 1)])
    assert _ingest(conn, section) is False
    assert conn.execute("SELECT COUNT(*) FROM matches").fetchone()[0] == 0


def test_mismatched_ballot_counts_rejected(conn):
    ballots = [
        _ballot(1, 1, 1, bid=1), _ballot(1, 1, 1, bid=2),
        _ballot(2, 2, 0, bid=3),
    ]
    assert _ingest(conn, _section(ballots)) is False


def test_speaker_points_recorded(conn):
    section = _section([
        _ballot(1, 1, 1, [(11, 28.0), (12, 27.5)]),
        _ballot(2, 2, 0, [(21, 27.0), (22, 26.5)]),
    ])
    _ingest(conn, section)
    pts = dict(conn.execute("SELECT person_id, points FROM speaker_points").fetchall())
    assert pts == {11: 28.0, 12: 27.5, 21: 27.0, 22: 26.5}
    row = conn.execute("SELECT gov_points, opp_points FROM matches").fetchone()
    assert row["gov_points"] == pytest.approx(55.5)


# --- event classification ----------------------------------------------------

@pytest.mark.parametrize("name,abbr,expected", [
    ("Open Parliamentary", "PAR", "open"),
    ("Novice Parli", "Nov", "novice"),
    ("Parli (Open)", "OParli", "open"),
    ("JV Parliamentary", "JVPAR", "jv"),
    ("Varsity Parliamentary Debate", "VP", "open"),
    ("Middle School Parli", "MSP", "middle"),
])
def test_parli_events_classified(name, abbr, expected):
    assert classify_event(name, abbr, "debate") == expected


@pytest.mark.parametrize("name,abbr", [
    ("JV Lincoln Douglas Debate", "JVLD"),
    ("Varsity Public Forum", "VPF"),
    ("Policy Debate", "CX"),
    ("Student Congress", "Cong"),
    ("Open Lincoln-Douglas", "OLD"),
])
def test_non_parli_events_excluded(name, abbr):
    assert classify_event(name, abbr, "debate") is None


def test_speech_events_excluded():
    assert classify_event("Original Oratory", "OO", "speech") is None


def test_season_boundary():
    assert season_of("2025-09-13 15:00:00") == 2025
    assert season_of("2026-02-14 09:00:00") == 2025  # spring belongs to prior autumn
    assert season_of("2025-07-31 09:00:00") == 2024
    assert season_of(None) is None


def test_school_extraction():
    assert ingest._school_from("Menlo-Atherton AL", "Adl-Tabatabai & Liu") == "Menlo-Atherton"
    assert ingest._school_from("Campolindo Harvey & Babb", "Harvey & Babb") == "Campolindo"
    assert ingest._school_from(None, None) is None
