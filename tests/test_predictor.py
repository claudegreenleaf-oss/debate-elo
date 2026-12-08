"""The shipped prediction model, and the protocol it was chosen under."""
from __future__ import annotations

import json
import math

import numpy as np
import pytest

from npdl_elo import conformal, predictor
from npdl_elo.config import DATA
from npdl_elo.predictor import Context, PersonState, Predictor
from npdl_elo.ratings import EloParams, Match


def mk(mid, gov, opp, score, date="2024-10-01", season=2024, n_ballots=1, is_elim=0):
    return Match(
        match_id=mid, tourn_id=1 + mid // 10, event_id=1, round_id=mid, season=season,
        date=date, division="open", is_elim=is_elim, n_ballots=n_ballots,
        field_size=32, margin_z=None, judge_exp=30.0, judge_exp_format=15.0,
        gov_score=score, gov=tuple(gov), opp=tuple(opp),
        sort_key=f"{date}|{mid:05d}",
    )


def synthetic(n_rounds=60):
    """A small league that plays itself, so the walk can be tested hermetically."""
    people = [101, 102, 103, 104, 105, 106, 107, 108]
    out = []
    for i in range(n_rounds):
        a, b = people[i % 4] , people[(i % 4) + 4]
        c, d = people[(i + 1) % 4], people[((i + 1) % 4) + 4]
        day = 1 + i
        date = f"2024-{1 + day // 28:02d}-{1 + day % 28:02d}"
        out.append(mk(i + 1, (a, c), (b, d), 1.0 if i % 3 else 0.0, date=date))
    return out


@pytest.fixture(scope="module")
def params():
    return EloParams()


# --- the feature vector ------------------------------------------------------

def test_assemble_returns_one_value_per_declared_feature():
    gov = [PersonState(rating=1600.0, rounds=10), PersonState(rating=1500.0, rounds=4)]
    opp = [PersonState(rating=1450.0, rounds=20), PersonState(rating=1400.0, rounds=1)]
    x = predictor.assemble(gov, opp, Context(day=9000), 0.8)
    assert len(x) == len(predictor.FEATURES)
    assert all(math.isfinite(v) for v in x)


def test_assemble_is_antisymmetric_in_the_difference_features():
    gov = [PersonState(rating=1700.0, rounds=30, wins=20.0)]
    opp = [PersonState(rating=1400.0, rounds=30, wins=10.0)]
    ctx = Context(day=9000)
    a = predictor.assemble(gov, opp, ctx, 0.8)
    b = predictor.assemble(opp, gov, ctx, 0.8)
    i = predictor.FEATURES.index("elo_diff")
    assert a[i] == pytest.approx(-b[i])


def test_assemble_refuses_an_empty_team():
    with pytest.raises(ValueError):
        predictor.assemble([], [PersonState()], Context(day=1), 0.8)


def test_a_debutant_contributes_no_form_rather_than_half_a_win():
    # A debut has no record, and scoring it as 50% would apply the base rate
    # twice, once through the intercept and once through this feature.
    x = predictor.assemble([PersonState()], [PersonState()], Context(day=1), 0.8)
    assert x[predictor.FEATURES.index("form_gov")] == 0.0
    assert x[predictor.FEATURES.index("rust_gov")] == 0.0


# --- the walk ----------------------------------------------------------------

def test_the_walk_is_causal(params):
    """Features for a prefix of the season must not change when later rounds
    are appended. That is the whole claim behind a forward-chained score."""
    matches = synthetic(60)
    full, meta_full, _s, _e = predictor.walk(matches, params, schools={})
    half = len(matches) // 2
    part, meta_part, _s, _e = predictor.walk(matches[:half], params, schools={})
    assert len(part) == half
    for i in range(half):
        assert meta_full[i]["match_id"] == meta_part[i]["match_id"]
        assert full[i] == pytest.approx(part[i], abs=1e-12)


def test_the_walk_is_deterministic(params):
    matches = synthetic(40)
    a, _m, _s, _e = predictor.walk(matches, params, schools={})
    b, _m, _s, _e = predictor.walk(matches, params, schools={})
    assert a == b


def test_the_walk_counts_prior_rounds_not_including_the_current_one(params):
    matches = synthetic(12)
    _rows, meta, states, _e = predictor.walk(matches, params, schools={})
    assert meta[0]["min_rounds"] == 0
    assert meta[-1]["min_rounds"] > 0
    # Every debater in a round gets one round added, so the totals reconcile.
    played = sum(len(m.gov) + len(m.opp) for m in matches)
    assert sum(s.rounds for s in states.values()) == played


def test_the_walk_reports_the_engines_own_elo_forecast(params):
    from npdl_elo.ratings import run_elo
    matches = synthetic(30)
    _rows, meta, _s, _e = predictor.walk(matches, params, schools={})
    _state, preds = run_elo(matches, params)
    assert [m["p_elo"] for m in meta] == pytest.approx([p.expected for p in preds])


# --- causal speaker points ---------------------------------------------------

def speaks_db(rows):
    """An in-memory stand-in for the three tables `load_causal_speaks` reads."""
    import sqlite3
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript("""
        CREATE TABLE speaker_points (ballot_id INT, person_id INT, points REAL);
        CREATE TABLE ballots (ballot_id INT, match_id INT, judge_id INT);
        CREATE TABLE matches (match_id INT, event_id INT);""")
    seen_match = set()
    for i, (match_id, judge_id, person_id, points) in enumerate(rows):
        conn.execute("INSERT INTO speaker_points VALUES (?,?,?)", (i, person_id, points))
        conn.execute("INSERT INTO ballots VALUES (?,?,?)", (i, match_id, judge_id))
        if match_id not in seen_match:
            conn.execute("INSERT INTO matches VALUES (?,?)", (match_id, 1))
            seen_match.add(match_id)
    conn.commit()
    return conn


def test_causal_speaks_never_uses_a_later_ballot():
    # The whole point: truncating the season must not change a single earlier z.
    matches = synthetic(30)
    rows = []
    for i, m in enumerate(matches):
        for j, pid in enumerate(m.gov + m.opp):
            rows.append((m.match_id, 7 + (i % 3), pid, 25.0 + (i % 5) + j * 0.5))
    conn = speaks_db(rows)
    full = predictor.load_causal_speaks(conn, matches)
    part = predictor.load_causal_speaks(conn, matches[:15])
    assert part, "the truncated run produced nothing to compare"
    for key, value in part.items():
        assert full[key] == pytest.approx(value, abs=1e-12)


def test_causal_speaks_scores_a_whole_round_before_absorbing_any_of_it():
    # Two debaters in the same room must not normalise each other, so a round
    # that is the very first the pool has ever seen yields nothing at all.
    matches = synthetic(4)
    m0 = matches[0]
    rows = [(m0.match_id, 7, pid, 20.0 + k) for k, pid in enumerate(m0.gov + m0.opp)]
    out = predictor.load_causal_speaks(speaks_db(rows), matches)
    assert out == {}


def test_causal_speaks_is_signed_the_right_way_round():
    matches = synthetic(12)
    rows = []
    for i, m in enumerate(matches[:-1]):
        # The history needs a spread, not just a level: with every prior ballot
        # identical the variance is zero and there is nothing to standardise
        # against, which is a case the loader correctly declines to score.
        for k, pid in enumerate(m.gov + m.opp):
            rows.append((m.match_id, 7, pid, 25.0 + (i % 3) + k * 0.5))
    last = matches[-1]
    high, low = last.gov[0], last.opp[0]
    rows.append((last.match_id, 7, high, 29.0))
    rows.append((last.match_id, 7, low, 23.0))
    out = predictor.load_causal_speaks(speaks_db(rows), matches)
    assert out[(last.match_id, high)] > 0 > out[(last.match_id, low)]


def test_causal_speaks_clips_rather_than_letting_one_ballot_dominate():
    matches = synthetic(12)
    rows = []
    for i, m in enumerate(matches[:-1]):
        for k, pid in enumerate(m.gov + m.opp):
            rows.append((m.match_id, 7, pid, 25.0 + (i % 3) + k * 0.5))
    last = matches[-1]
    rows.append((last.match_id, 7, last.gov[0], 900.0))
    out = predictor.load_causal_speaks(speaks_db(rows), matches)
    assert out[(last.match_id, last.gov[0])] == pytest.approx(predictor.SPEAK_Z_CLIP)


def test_the_walk_keeps_the_engines_speaks_separate_from_the_features(params):
    # The engine must see the table the ratings were built with even when the
    # features are told to use a different one, or the displayed rating would
    # quietly change when the predictor's inputs did.
    matches = synthetic(20)
    a, _m, states_a, _e = predictor.walk(matches, params, schools={}, speaks={},
                                         feature_speaks={})
    forced = {(m.match_id, m.gov[0]): 1.5 for m in matches}
    b, _m, states_b, _e = predictor.walk(matches, params, schools={}, speaks={},
                                         feature_speaks=forced)
    i = predictor.FEATURES.index("speaks_gov")
    assert a[-1][i] != b[-1][i]
    assert [s.rating for s in states_a.values()] == [s.rating for s in states_b.values()]


# --- the model ---------------------------------------------------------------

def make_model(n):
    return Predictor(features=list(predictor.FEATURES[:n]),
                     columns=list(range(n)), mean=[0.0] * n,
                     scale=[1.0] * n, coef=[0.0] * n, intercept=0.0,
                     gate_edges=[3, 10], gate=[1.0, 0.5, 0.0],
                     partner_alpha=0.8, side_adv=0.0)


def test_score_refuses_a_vector_of_the_wrong_length():
    m = make_model(len(predictor.FEATURES))
    with pytest.raises(ValueError):
        m.score([0.0])


def test_the_gate_picks_the_bucket_by_the_least_experienced_debater():
    m = make_model(len(predictor.FEATURES))
    assert m.gate_weight(0) == 1.0
    assert m.gate_weight(2) == 1.0
    assert m.gate_weight(3) == 0.5
    assert m.gate_weight(9) == 0.5
    assert m.gate_weight(10) == 0.0
    assert m.gate_weight(10_000) == 0.0


def test_the_blend_is_the_elo_where_the_gate_is_zero():
    m = make_model(len(predictor.FEATURES))
    assert m.blend(0.9, 0.2, 50) == pytest.approx(0.2)
    assert m.blend(0.9, 0.2, 0) == pytest.approx(0.9)


def test_predictor_round_trips_through_json():
    m = make_model(len(predictor.FEATURES))
    again = Predictor.from_json(json.loads(json.dumps(m.to_json())))
    assert again == m


def test_predictor_ignores_provenance_keys_it_does_not_model():
    m = make_model(len(predictor.FEATURES))
    d = m.to_json()
    d["trained_through"] = "2026-09-05"
    d["measured_test_log_loss"] = 0.6
    assert Predictor.from_json(d) == m


def test_person_state_round_trips_through_its_bundle_row():
    s = PersonState(rating=1712.5, peak=1800.0, rounds=41, wins=28.0,
                    form_wins=12.0, form_n=20, speak_sum=6.5, speak_n=18,
                    gov_rounds=21, gov_wins=15.0, move_sum=900.0, move_n=41,
                    opp_rating_sum=61500.0, margin_sum=9.0, first_day=8000,
                    last_day=9500, seasons=3, last_season=2025)
    assert PersonState.from_row(s.to_row()) == s
    assert len(s.to_row()) == len(predictor.SNAPSHOT_FIELDS)


# --- what actually ships -----------------------------------------------------

@pytest.mark.skipif(not (DATA / "predictor.json").exists(),
                    reason="no fitted predictor in this checkout")
def test_the_shipped_predictor_matches_the_declared_feature_contract():
    # The shipped model is a subset of the canonical vector, chosen by the size
    # rule in docs/MODELING.md, so what has to line up is the subset against its
    # own column indices rather than against the whole of FEATURES.
    m = predictor.load(DATA / "predictor.json")
    assert set(m.features) <= set(predictor.FEATURES)
    assert m.features == [predictor.FEATURES[c] for c in m.cols()]
    for part in (m.mean, m.scale, m.coef):
        assert len(part) == len(m.features)
    assert len(m.gate) == len(m.gate_edges) + 1
    assert all(0.0 <= g <= 1.0 for g in m.gate)
    assert all(s > 0 for s in m.scale)


def test_the_shipped_predictor_scores_the_full_assembled_vector():
    # A caller assembles all 39 and the model picks; nobody outside this module
    # should have to know which ten survived.
    m = predictor.load(DATA / "predictor.json")
    x = predictor.assemble([PersonState(rating=1600.0, rounds=9)],
                           [PersonState(rating=1500.0, rounds=9)],
                           Context(day=9500), m.partner_alpha)
    assert len(x) == len(predictor.FEATURES)
    assert 0.0 < m.score(x) < 1.0
    with pytest.raises(ValueError):
        m.score(x[:len(m.features)])


@pytest.mark.skipif(not (DATA / "predictor.json").exists(),
                    reason="no fitted predictor in this checkout")
def test_the_shipped_predictor_returns_a_probability_and_favours_the_stronger_team():
    m = predictor.load(DATA / "predictor.json")
    ctx = Context(day=9500, n_ballots=3, field_size=40, round_seq=4)
    strong = [PersonState(rating=1850.0, peak=1850.0, rounds=60, wins=45.0,
                          form_wins=15.0, form_n=20, move_sum=600.0, move_n=60,
                          opp_rating_sum=93000.0, margin_sum=20.0,
                          first_day=8000, last_day=9490, seasons=3)] * 2
    weak = [PersonState(rating=1350.0, peak=1400.0, rounds=20, wins=6.0,
                        form_wins=6.0, form_n=20, move_sum=400.0, move_n=20,
                        opp_rating_sum=29000.0, margin_sum=-8.0,
                        first_day=9000, last_day=9480, seasons=1)] * 2
    p = m.predict(strong, weak, ctx)
    assert 0.0 < p < 1.0
    assert p > m.predict(weak, strong, ctx)
    assert p > 0.6


@pytest.mark.skipif(not (DATA / "predictor_conformal.json").exists(),
                    reason="no calibrated intervals in this checkout")
def test_the_shipped_conformal_objects_load_and_answer():
    raw = json.loads((DATA / "predictor_conformal.json").read_text())
    ps = conformal.PredictionSet.from_json(raw["prediction_set"])
    band = conformal.ProbabilityBand.from_json(raw["probability_band"])
    assert set(ps.outcomes(0.5, 30)) == {"gov", "opp"}
    lo, hi = band.interval(0.62, 30)
    assert lo < 0.62 < hi
    assert 0.0 <= lo and hi <= 1.0


# --- the ship gate -----------------------------------------------------------

def rolling(deltas, his):
    return {"folds": [{"season": s, "delta": d, "lo": d - 0.01, "hi": h}
                      for s, d, h in zip(predictor.ROLLING_FOLDS, deltas, his)]}


def test_the_gate_passes_when_the_gain_holds_on_every_fold():
    ok, why = predictor.rolling_gate(
        rolling([-0.02, -0.018, -0.021, -0.015], [-0.01, -0.008, -0.011, -0.005]))
    assert ok, why


def test_the_gate_fails_when_the_sign_flips_on_one_fold():
    # A model that is worse on one season out of four has not generalised,
    # however large its average gain is.
    ok, why = predictor.rolling_gate(
        rolling([-0.02, -0.018, +0.004, -0.015], [-0.01, -0.008, +0.009, -0.005]))
    assert not ok
    assert "sign" in why


def test_the_gate_fails_when_too_few_intervals_exclude_zero():
    ok, why = predictor.rolling_gate(
        rolling([-0.02, -0.001, -0.001, -0.001], [-0.01, 0.004, 0.003, 0.002]))
    assert not ok
    assert "excluding zero" in why


def test_the_gate_fails_on_a_report_that_is_missing_a_fold():
    r = rolling([-0.02, -0.018, -0.021, -0.015], [-0.01, -0.008, -0.011, -0.005])
    r["folds"] = r["folds"][:3]
    ok, why = predictor.rolling_gate(r)
    assert not ok
    assert "needs" in why


def test_the_gate_fails_on_an_empty_report():
    ok, _why = predictor.rolling_gate({})
    assert not ok


def test_the_gate_does_not_modify_the_report_it_is_judging():
    # It writes that report out beside the model as the evidence, so a validator
    # that edits it is shipping something other than what it judged. This caught
    # a real one: the shipped copy came out with a key the merged report did not
    # have, and judging two variants in a row polluted the first.
    r = rolling([-0.02, -0.018, -0.021, -0.015], [-0.01, -0.008, -0.011, -0.005])
    for f in r["folds"]:
        f["top10"] = {"delta": f["delta"] + 0.002, "lo": f["lo"], "hi": f["hi"]}
    before = json.dumps(r, sort_keys=True)
    predictor.rolling_gate(r, variant="top10")
    predictor.rolling_gate(r, variant="predictor")
    assert json.dumps(r, sort_keys=True) == before


def test_the_gate_reads_the_variant_it_was_asked_for():
    r = rolling([-0.02, -0.018, -0.021, -0.015], [-0.01, -0.008, -0.011, -0.005])
    for f in r["folds"]:
        f["top10"] = {"delta": +0.003, "lo": -0.001, "hi": +0.008}
    assert predictor.rolling_gate(r, variant="predictor")[0]
    assert not predictor.rolling_gate(r, variant="top10")[0]


def test_the_gate_fails_on_a_fold_with_no_season():
    r = rolling([-0.02, -0.018, -0.021, -0.015], [-0.01, -0.008, -0.011, -0.005])
    del r["folds"][1]["season"]
    ok, why = predictor.rolling_gate(r)
    assert not ok
    assert "season" in why


@pytest.mark.skipif(not (DATA / "predictor.json").exists(),
                    reason="no fitted predictor in this checkout")
def test_what_shipped_actually_passed_the_gate():
    # The fitted file is only allowed to exist if the rolling report cleared the
    # criterion, so the report travels with it rather than being a claim in a
    # commit message.
    report = json.loads((DATA / "predictor_rolling.json").read_text())
    ok, why = predictor.rolling_gate(report)
    assert ok, why


# --- the conformal machinery -------------------------------------------------

def test_the_prediction_set_covers_at_its_nominal_rate():
    rng = np.random.default_rng(7)
    n = 20_000
    p = rng.uniform(0.05, 0.95, n)
    y = (rng.uniform(size=n) < p).astype(float)
    rounds = rng.integers(0, 60, n)
    half = n // 2
    ps = conformal.calibrate_prediction_set(p[:half], y[:half], rounds[:half],
                                            alpha=0.1)
    cov = conformal.prediction_set_coverage(ps, p[half:], y[half:], rounds[half:])
    assert cov["coverage"] == pytest.approx(0.9, abs=0.02)
    assert 1.0 <= cov["mean_set_size"] <= 2.0


def test_the_prediction_set_drops_split_ballots_rather_than_guessing_a_winner():
    p = [0.6] * 200
    y = [0.5] * 100 + [1.0] * 100
    rounds = [20] * 200
    ps = conformal.calibrate_prediction_set(p, y, rounds, alpha=0.1)
    assert ps.meta["n"] == 100


def test_the_prediction_set_refuses_a_calibration_set_with_no_decisive_round():
    with pytest.raises(ValueError):
        conformal.calibrate_prediction_set([0.5], [0.5], [10])


def test_the_probability_band_widens_nothing_outside_zero_to_one():
    band = conformal.ProbabilityBand(alpha=0.1, width={}, fallback=0.9, meta={})
    lo, hi = band.interval(0.95, 30)
    assert lo == pytest.approx(0.05)
    assert hi == 1.0


def test_prediction_buckets_cover_every_round_count():
    for n in (0, 1, 2, 3, 9, 10, 24, 25, 1000):
        lo, hi = conformal.pred_bucket(n)
        assert lo <= n < hi
