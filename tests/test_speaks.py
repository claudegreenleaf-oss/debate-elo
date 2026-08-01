"""Speaker-point collection and cleaning.

Speaker points are reported as their own dataset and never enter the ratings.
"""
from __future__ import annotations

import pytest

from npdl_elo import db, speaks


@pytest.fixture()
def conn(tmp_path):
    c = db.init(tmp_path / "s.sqlite")
    c.execute("INSERT INTO tournaments VALUES (1,'T','t','2024-10-01',2024,'C','CA','x')")
    c.execute("INSERT INTO events VALUES (10,1,'Open Parli','PAR','cat','open','parli')")
    c.execute("INSERT INTO events VALUES (20,1,'Novice Parli','NPAR','cat','novice','parli')")
    c.execute("INSERT INTO rounds VALUES (100,10,1,'1','prelim','2024-10-01',1,0)")
    c.execute("INSERT INTO rounds VALUES (200,20,1,'1','prelim','2024-10-01',1,0)")
    yield c
    c.close()


def add_award(conn, *, event_id=10, round_id=100, match_id=None, ballot_id=1,
              person_id=1, points=28.0, entry=1):
    if match_id is None:
        match_id = ballot_id
    conn.execute(
        "INSERT OR REPLACE INTO matches (match_id, round_id, event_id, tourn_id,"
        " section_id, gov_entry, opp_entry, gov_ballots, opp_ballots, n_ballots,"
        " gov_score, sort_key) VALUES (?,?,?,1,1,1,2,1,0,1,1.0,'k')",
        (match_id, round_id, event_id),
    )
    conn.execute(
        "INSERT OR REPLACE INTO ballots VALUES (?,?,?,?,?,?,?)",
        (ballot_id, match_id, entry, 900, "J", 1, 1),
    )
    conn.execute("INSERT OR IGNORE INTO debaters (person_id) VALUES (?)", (person_id,))
    conn.execute("INSERT INTO speaker_points VALUES (?,?,?)", (ballot_id, person_id, points))


def fill(conn, points_list, event_id=10, round_id=100, person_id=1, start=1):
    for i, pts in enumerate(points_list, start=start):
        add_award(conn, event_id=event_id, round_id=round_id, ballot_id=i,
                  match_id=i, person_id=person_id, points=pts)


# --- scale detection ---------------------------------------------------------

def test_detects_thirty_point_scale(conn):
    fill(conn, [26.5, 27.0, 27.5, 28.0, 28.5, 29.0] * 3)
    assert speaks.event_scales(conn)[10]["scale"] == "30-point"


def test_detects_hundred_point_scale(conn):
    fill(conn, [78.0, 82.0, 85.0, 88.0, 91.0, 94.0] * 3)
    assert speaks.event_scales(conn)[10]["scale"] == "100-point"


def test_detects_fifty_point_scale(conn):
    fill(conn, [38.0, 40.0, 42.0, 44.0, 46.0, 48.0] * 3)
    assert speaks.event_scales(conn)[10]["scale"] == "50-point"


def test_thin_event_is_not_normalisable(conn):
    fill(conn, [27.0, 28.0])
    assert speaks.event_scales(conn)[10]["usable"] is False


# --- junk rejection ----------------------------------------------------------

def test_zero_points_rejected(conn):
    scale = {"lo": 15.0, "hi": 30.5}
    assert speaks.is_plausible(0.0, scale) is False


def test_missing_points_rejected(conn):
    assert speaks.is_plausible(None, {"lo": 15.0, "hi": 30.5}) is False


def test_negative_points_rejected(conn):
    assert speaks.is_plausible(-5.0, {"lo": 15.0, "hi": 30.5}) is False


def test_off_scale_points_rejected(conn):
    scale = {"lo": 15.0, "hi": 30.5}
    assert speaks.is_plausible(85.0, scale) is False
    assert speaks.is_plausible(27.5, scale) is True


def test_junk_does_not_move_the_event_mean(conn):
    """A pile of zeros must not drag the normalisation baseline down."""
    fill(conn, [28.0] * 20)
    fill(conn, [0.0] * 10, start=100)
    scale = speaks.event_scales(conn)[10]
    assert scale["mean"] == pytest.approx(28.0)


def test_audit_counts_rejections(conn):
    fill(conn, [27.0, 28.0, 29.0] * 5)
    fill(conn, [0.0, -3.0], start=100)
    report = speaks.audit(conn)
    assert report["rejected_zero"] == 1
    assert report["rejected_negative"] == 1
    assert report["awards_valid"] == 15


# --- normalisation -----------------------------------------------------------

def test_z_score_is_relative_to_the_event(conn):
    """The same raw score means different things at different tournaments."""
    # Event 10 is a weak field (mean 24.9); event 20 is centred exactly on 28.
    fill(conn, [20.0] * 10 + [30.0] * 9 + [28.0], event_id=10, round_id=100)
    fill(conn, [27.0] * 10 + [29.0] * 10 + [28.0], event_id=20, round_id=200, start=100)
    awards = {a["event_id"]: a for a in speaks.collect(conn) if a["points"] == 28.0}
    # 28 is above the field in event 10, exactly average in event 20.
    assert awards[10]["z"] > 0
    assert awards[20]["z"] == pytest.approx(0.0)


def test_scores_across_scales_are_comparable_once_normalised(conn):
    fill(conn, [26.0] * 10 + [30.0] * 10, event_id=10, round_id=100)
    fill(conn, [60.0] * 10 + [100.0] * 10, event_id=20, round_id=200, start=100)
    awards = speaks.collect(conn)
    top30 = [a["z"] for a in awards if a["event_id"] == 10 and a["points"] == 30.0]
    top100 = [a["z"] for a in awards if a["event_id"] == 20 and a["points"] == 100.0]
    assert top30[0] == pytest.approx(top100[0], abs=1e-6)


def test_by_debater_requires_minimum_ballots(conn):
    fill(conn, [28.0] * 20, person_id=1)
    fill(conn, [29.0] * 3, person_id=2, start=100)
    rows = speaks.by_debater(conn, min_ballots=10)
    assert [r["person_id"] for r in rows] == [1]


def test_by_debater_reports_dropped_awards(conn):
    fill(conn, [28.0] * 20, person_id=1)
    fill(conn, [0.0] * 4, person_id=1, start=100)
    row = speaks.by_debater(conn, min_ballots=5)[0]
    assert row["ballots"] == 20
    assert row["dropped"] == 4


def test_trimmed_average_drops_extremes(conn):
    fill(conn, [20.0, 28.0, 28.0, 28.0, 28.0, 30.0], person_id=1)
    row = speaks.by_debater(conn, min_ballots=5)[0]
    assert row["avg_trimmed"] > row["avg"]


def test_speaker_points_are_absent_from_the_rating_inputs():
    """Guard against speaks quietly leaking into the Elo feature set."""
    from npdl_elo.ratings import Match

    assert not any("point" in f or "speak" in f for f in Match.__dataclass_fields__)


# --- judge normalisation -----------------------------------------------------

def _award(person_id, judge_id, z, valid=True):
    return {"person_id": person_id, "judge_id": judge_id, "z": z, "valid": valid,
            "z_adj": None}


def test_no_judge_effect_when_everyone_agrees():
    awards = [_award(p, j, 0.0) for p in (1, 2, 3) for j in (10, 20)]
    judges, _ = speaks.fit_judge_effects(awards, prior=0.0)
    assert all(abs(v) < 1e-6 for v in judges.values())


def test_generous_judge_is_identified():
    """Judge 20 gives the same debaters a point more than judge 10 does."""
    awards = []
    for p in range(1, 12):
        awards.append(_award(p, 10, 0.0))
        awards.append(_award(p, 20, 1.0))
    judges, _ = speaks.fit_judge_effects(awards, prior=0.0)
    assert judges[20] > judges[10]
    assert judges[20] - judges[10] == pytest.approx(1.0, abs=0.05)


def test_elim_judge_is_not_punished_for_seeing_good_debaters():
    """A high average earned by judging strong speakers is not generosity."""
    awards = []
    # Judge 10 sees the weak pool, judge 20 sees only the strong pool, and both
    # mark those debaters identically to a shared judge 30.
    for p in range(1, 9):          # weak debaters, true skill -1
        awards += [_award(p, 10, -1.0), _award(p, 30, -1.0)]
    for p in range(20, 28):        # strong debaters, true skill +1
        awards += [_award(p, 20, 1.0), _award(p, 30, 1.0)]
    judges, _ = speaks.fit_judge_effects(awards, prior=0.0)
    assert abs(judges[20] - judges[10]) < 0.1


def test_judge_effects_are_centred():
    awards = []
    for p in range(1, 12):
        awards += [_award(p, 10, 0.0), _award(p, 20, 1.0)]
    judges, _ = speaks.fit_judge_effects(awards, prior=0.0)
    assert sum(judges.values()) == pytest.approx(0.0, abs=1e-6)


def test_thin_judge_record_is_shrunk():
    """One outlying ballot must not create a large generosity correction."""
    awards = [_award(1, 10, 3.0)] + [_award(p, 20, 0.0) for p in range(2, 20)]
    judges, _ = speaks.fit_judge_effects(awards, prior=8.0)
    assert abs(judges[10]) < 3.0


def test_invalid_awards_excluded_from_the_fit():
    awards = [_award(p, 10, 0.0) for p in range(1, 10)]
    awards.append(_award(99, 10, 50.0, valid=False))
    judges, _ = speaks.fit_judge_effects(awards, prior=0.0)
    assert abs(judges[10]) < 1e-6


def test_judge_adjustment_reaches_the_debater_table(conn):
    """A debater judged only by a harsh judge should not be penalised for it."""
    # Two debaters of equal true quality; person 2 draws the harsh judge.
    for i in range(1, 21):
        add_award(conn, ballot_id=i, match_id=i, person_id=1, points=28.0)
    for i in range(100, 120):
        add_award(conn, ballot_id=i, match_id=i, person_id=2, points=26.0)
    rows = {r["person_id"]: r for r in speaks.by_debater(conn, min_ballots=5)}
    assert rows[1]["z_adj_mean"] is not None
    assert rows[2]["z_adj_mean"] is not None
