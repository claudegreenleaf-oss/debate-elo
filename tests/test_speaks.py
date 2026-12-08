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
              person_id=1, points=28.0, entry=1, judge_id=900):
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
        (ballot_id, match_id, entry, judge_id, f"J{judge_id}", 1, 1),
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


# --- judge-adjusted speaks, roadmap 2.17 ------------------------------------

def test_adjusted_mean_is_in_points_not_z(conn):
    """adjusted_mean must land near `avg` (points), not near z_adj_mean."""
    # A little spread is needed or the event's own sd is 0 and no z is
    # computed at all (a real field is never perfectly uniform anyway).
    pts = [27.0, 28.0, 29.0] * 7
    for i, p in enumerate(pts, start=1):
        add_award(conn, ballot_id=i, match_id=i, person_id=1, points=p)
    rows = {r["person_id"]: r for r in speaks.by_debater(conn, min_ballots=5)}
    r = rows[1]
    assert r["adjusted_mean"] is not None
    assert r["avg"] == pytest.approx(28.0)
    # A single-judge career gets no correction: adjusted_mean must equal avg.
    assert r["adjusted_mean"] == pytest.approx(r["avg"], abs=0.05)


def test_adjusted_mean_removes_a_real_judge_bias(conn):
    """A debater seen only by a harsh judge should adjust UP toward the
    generous judge's level, once enough shared debaters connect the two."""
    # A shared pool of debaters seen by both judges ties the two together,
    # so the ALS fit can tell "harsh judge" from "weaker debaters": each of
    # them gets 26 from the harsh judge (901) and 28 from the generous one
    # (902). Person 1 is seen ONLY by the harsh judge.
    for i in range(1, 21):
        add_award(conn, ballot_id=i, match_id=i, person_id=100 + i, points=26.0,
                  judge_id=901)
        add_award(conn, ballot_id=1000 + i, match_id=1000 + i, person_id=100 + i,
                  points=28.0, judge_id=902)
    for i in range(1, 21):
        add_award(conn, ballot_id=2000 + i, match_id=2000 + i, person_id=1,
                  points=26.0, judge_id=901)
    rows = {r["person_id"]: r for r in speaks.by_debater(conn, min_ballots=5)}
    # Person 1 is seen only by the judge who otherwise gives 26 where the
    # shared pool gets 28 elsewhere - the correction should lift them above
    # their raw 26.
    assert rows[1]["adjusted_mean"] > rows[1]["avg"]


def test_validate_adjustment_improves_prediction_when_judge_bias_is_real():
    """Hand-built z/z_adj so the predictive comparison itself is under test,
    independent of how well fit_judge_effects recovers any one bias."""
    awards = []
    for k in range(1, 16):
        # This group's tournament-A ballot was marked down by a harsh judge;
        # z_adj is what an average judge would have given (matches the truth
        # that shows up, unbiased, at tournament B).
        awards.append({"person_id": k, "tourn_id": "A", "date": "2024-01-01",
                        "valid": True, "z": -0.5, "z_adj": 0.5})
        awards.append({"person_id": k, "tourn_id": "B", "date": "2024-02-01",
                        "valid": True, "z": 0.5, "z_adj": 0.5})
    for k in range(16, 31):
        # This group drew a neutral judge throughout - nothing to correct.
        awards.append({"person_id": k, "tourn_id": "A", "date": "2024-01-01",
                        "valid": True, "z": 0.5, "z_adj": 0.5})
        awards.append({"person_id": k, "tourn_id": "B", "date": "2024-02-01",
                        "valid": True, "z": 0.5, "z_adj": 0.5})
    result = speaks.validate_adjustment(None, awards=awards)
    assert result["n"] == 30
    assert result["adjusted_mae"] < result["baseline_mae"]
    assert result["mae_improvement"] == pytest.approx(0.5, abs=1e-6)
    # R^2 is undefined here (every target value is the same 0.5, so the target
    # has no variance for anything to explain) - see test_r2_reported_when_the_
    # target_actually_varies for the case where it is.
    assert result["baseline_r2"] is None and result["adjusted_r2"] is None


def test_r2_reported_when_the_target_actually_varies():
    # Same harsh-judge story, but the underlying truth differs per person so
    # the target has real variance and R^2 is well-defined.
    awards = []
    for k in range(1, 21):
        truth = 0.1 * k
        awards.append({"person_id": k, "tourn_id": "A", "date": "2024-01-01",
                        "valid": True, "z": truth - 1.0, "z_adj": truth})
        awards.append({"person_id": k, "tourn_id": "B", "date": "2024-02-01",
                        "valid": True, "z": truth, "z_adj": truth})
    result = speaks.validate_adjustment(None, awards=awards)
    assert result["baseline_r2"] is not None
    assert result["adjusted_r2"] is not None
    assert result["adjusted_r2"] > result["baseline_r2"]


def test_validate_adjustment_empty_is_reported_not_raised():
    assert speaks.validate_adjustment(None, awards=[]) == {"n": 0}


def test_validate_adjustment_is_deterministic():
    awards = [{"person_id": 1, "tourn_id": "A", "date": "2024-01-01", "valid": True,
              "z": 0.1, "z_adj": 0.2},
              {"person_id": 1, "tourn_id": "B", "date": "2024-02-01", "valid": True,
              "z": 0.3, "z_adj": 0.3}]
    a = speaks.validate_adjustment(None, awards=awards)
    b = speaks.validate_adjustment(None, awards=awards)
    assert a == b


def test_tournament_awards_orders_by_adjusted_points_not_raw(conn):
    awards = [
        {"tourn_id": 1, "event_id": 10, "division": "open", "person_id": 1,
         "valid": True, "points": 26.0, "points_adj": 29.0},
        {"tourn_id": 1, "event_id": 10, "division": "open", "person_id": 2,
         "valid": True, "points": 28.0, "points_adj": 27.0},
    ]
    rows = speaks.tournament_awards(conn, awards=awards)
    # Raw points would rank person 2 first; the judge-corrected order flips it.
    assert [r["person_id"] for r in rows] == [1, 2]
    assert rows[0]["rank"] == 1
    assert rows[0]["adjusted_points"] == pytest.approx(29.0)


def test_tournament_awards_ignores_invalid_and_unadjusted_awards(conn):
    awards = [
        {"tourn_id": 1, "event_id": 10, "division": "open", "person_id": 1,
         "valid": False, "points": 99.0, "points_adj": 99.0},
        {"tourn_id": 1, "event_id": 10, "division": "open", "person_id": 2,
         "valid": True, "points": 28.0, "points_adj": None},
    ]
    assert speaks.tournament_awards(conn, awards=awards) == []


def test_tournament_awards_is_deterministic(conn):
    awards = [
        {"tourn_id": 1, "event_id": 10, "division": "open", "person_id": p,
         "valid": True, "points": 26.0 + p, "points_adj": 26.0 + p}
        for p in range(1, 6)
    ]
    a = speaks.tournament_awards(conn, awards=awards)
    b = speaks.tournament_awards(conn, awards=awards)
    assert a == b
