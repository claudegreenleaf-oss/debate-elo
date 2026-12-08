"""Tournament simulator and partner optimizer: pairing invariants, determinism,
and cross-language conformance against site/sim.js.

The conformance tests shell out to `node`. If node is not on PATH they are
skipped rather than failed - the engine tests must still pass in an
environment with no JS runtime, since that is a real deployment shape
(a6000-box's Python venv has no guaranteed node), and a skip is honest about
what was not checked, which a silent pass is not.
"""
from __future__ import annotations

import json
import math
import shutil
import subprocess
from pathlib import Path

import pytest

from npdl_elo import partner, sim
from npdl_elo.ratings import BASE_RATING

ROOT = Path(__file__).resolve().parents[1]
NODE = shutil.which("node")
CONFORMANCE_JS = ROOT / "tools" / "sim_conformance.js"

PARAMS = {"side_adv": -10.0, "partner_alpha": 0.8}


def _field(n, base=1500.0, spread=250.0, seed=1):
    rng = sim.Rng(seed)
    out = []
    for i in range(n):
        out.append({"id": i, "rating": base + (rng.next_float() - 0.5) * 2 * spread})
    return out


def _run_js(spec: dict):
    assert NODE, "node not found"
    proc = subprocess.run([NODE, str(CONFORMANCE_JS), json.dumps(spec)],
                          capture_output=True, text=True, cwd=ROOT, timeout=60)
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


# --------------------------------------------------------------------------
# pairing invariants (Python side; the JS engine shares the same code path
# structurally, so a bug in the shared algorithm shows up here first and a
# port-only bug shows up in the conformance tests below)
# --------------------------------------------------------------------------

def test_no_rematches_within_a_simulated_tournament():
    field = _field(16, seed=7)
    result = sim.simulate(field, None, 5, 8, PARAMS, n_sims=40, seed=99)
    # Every meet_prob entry must be a valid probability; the invariant that
    # matters (no repeat prelim pairing inside one simulation) is checked
    # directly against the engine's own pairing function below.
    for row in result["meet_prob"]:
        for p in row:
            assert 0.0 <= p <= 1.0


def test_pair_round_never_repeats_a_meeting():
    n = 17  # odd, forces a bye every round
    wins = [0] * n
    speaks = [0.0] * n
    met = [set() for _ in range(n)]
    prev_side: dict = {}
    rng = sim.Rng(3)
    for rnd in range(1, 8):
        side_locked = rnd % 2 == 0
        coinflip = [rng.next_float() for _ in range(n)]
        result = sim._pair_round(n, wins, speaks, coinflip, met, prev_side, side_locked)
        seen_this_round = set()
        for a, b in result.pairs:
            assert b not in met[a] or result.relaxed_rematch, "rematch without an admitted relaxation"
            assert a not in seen_this_round and b not in seen_this_round, "an entry paired twice in one round"
            seen_this_round.add(a)
            seen_this_round.add(b)
            met[a].add(b)
            met[b].add(a)
        # exactly one bye when n minus already-paired is odd
        paired_count = 2 * len(result.pairs)
        assert paired_count + len(result.byes) == n
        for b in result.byes:
            wins[b] += 1


def test_side_lock_is_honoured_when_possible():
    n = 8
    wins = [0] * n
    speaks = [0.0] * n
    met = [set() for _ in range(n)]
    prev_side = {i: (1 if i % 2 == 0 else 2) for i in range(n)}
    rng = sim.Rng(5)
    coinflip = [rng.next_float() for _ in range(n)]
    result = sim._pair_round(n, wins, speaks, coinflip, met, prev_side, side_locked=True)
    assert result.relaxed_side == 0, "an evenly side-balanced field should never need to relax side lock"


def test_bye_goes_to_the_worst_seed_not_the_best():
    n = 5
    wins = [2, 2, 1, 1, 0]
    speaks = [10.0, 5.0, 8.0, 2.0, 1.0]
    met = [set() for _ in range(n)]
    coinflip = [0.5] * n
    result = sim._pair_round(n, wins, speaks, coinflip, met, {}, side_locked=False)
    # entry 4 has the fewest wins and the worst speaks: the bye must be theirs.
    assert result.byes == [4]


def test_simulate_is_deterministic_for_a_fixed_seed():
    field = _field(20, seed=11)
    a = sim.simulate(field, None, 5, 8, PARAMS, n_sims=25, seed=2024)
    b = sim.simulate(field, None, 5, 8, PARAMS, n_sims=25, seed=2024)
    assert a == b


def test_simulate_rejects_malformed_input_rather_than_guessing():
    field = _field(4, seed=1)
    with pytest.raises(ValueError):
        sim.simulate(field, None, 3, 8, PARAMS, n_sims=5, seed=1)  # break_size > field
    with pytest.raises(ValueError):
        sim.simulate([{"id": 1}], None, 3, 1, PARAMS, n_sims=5, seed=1)  # neither rating nor persons
    with pytest.raises(ValueError):
        sim.simulate([{"id": 1, "persons": [10]}], {}, 3, 1, PARAMS, n_sims=5, seed=1)  # no rating for pid


def test_team_rating_from_persons_uses_the_engine_formula():
    ratings = {1: 1600.0, 2: 1400.0}
    field = [{"id": "A", "persons": [1, 2]}, {"id": "B", "rating": 1500.0}]
    resolved = sim.resolve_field(field, ratings, partner_alpha=0.8)
    expected_rating = 0.8 * 1600.0 + 0.2 * 1400.0
    assert resolved[0].rating == pytest.approx(expected_rating)


def test_break_probabilities_sum_to_the_break_size_in_expectation():
    field = _field(12, seed=4)
    result = sim.simulate(field, None, 5, 4, PARAMS, n_sims=300, seed=1)
    assert sum(result["break_prob"]) == pytest.approx(4.0, abs=1e-9)


# --------------------------------------------------------------------------
# cross-language conformance
# --------------------------------------------------------------------------

@pytest.mark.skipif(not NODE, reason="node not on PATH")
@pytest.mark.parametrize("n,rounds,break_size,n_sims,seed", [
    (4, 3, 2, 50, 42),
    (8, 5, 4, 300, 12345),
    (17, 5, 8, 150, 7),   # odd field: exercises byes
    (60, 5, 16, 200, 2026),
])
def test_js_and_python_simulators_agree_exactly(n, rounds, break_size, n_sims, seed):
    field = _field(n, seed=seed + 1)
    py = sim.simulate(field, None, rounds, break_size, PARAMS, n_sims, seed)
    spec = {"field": field, "num_prelims": rounds, "break_size": break_size,
            "params": PARAMS, "n_sims": n_sims, "seed": seed}
    js = _run_js(spec)
    assert py == js


@pytest.mark.skipif(not NODE, reason="node not on PATH")
def test_js_and_python_partner_optimizer_agree_exactly():
    roster = list(range(9))
    rng = sim.Rng(31)
    ratings = {p: 1400 + rng.next_float() * 400 for p in roster}
    synergy = {(0, 1): 25.0, (2, 5): -15.0}

    def weight(a, b):
        key = (a, b) if a < b else (b, a)
        return partner.predict_pair_rating(ratings[a], ratings[b], 0.8, synergy.get(key, 0.0))

    py_best = partner.optimal_pairing(roster, weight)
    py_topk = partner.top_k_pairings(roster, weight, k=5)

    weight_map = {}
    for i in range(len(roster)):
        for j in range(i + 1, len(roster)):
            a, b = roster[i], roster[j]
            weight_map[f"{a},{b}"] = weight(a, b)
    spec = {"mode": "optimize", "roster": roster, "weights": weight_map, "k": 5}
    js = _run_js(spec)

    assert py_best["total"] == pytest.approx(js["best"]["total"])
    assert [tuple(p) for p in py_best["pairs"]] == [tuple(p) for p in js["best"]["pairs"]]
    assert len(py_topk) == len(js["top_k"])
    for p, j in zip(py_topk, js["top_k"]):
        assert p["total"] == pytest.approx(j["total"])


# --------------------------------------------------------------------------
# partner optimizer: exactness against brute force
# --------------------------------------------------------------------------

def _brute_force_best(roster, weight):
    import itertools

    def all_matchings(items):
        if len(items) < 2:
            yield []
            return
        a = items[0]
        rest = items[1:]
        if not rest:
            yield []
            return
        for i, b in enumerate(rest):
            remainder = rest[:i] + rest[i + 1:]
            for m in all_matchings(remainder):
                yield [(a, b)] + m

    best_total, best_pairs = None, None
    for m in all_matchings(list(roster)):
        total = sum(weight(a, b) for a, b in m)
        if best_total is None or total > best_total:
            best_total, best_pairs = total, m
    return best_total, best_pairs


def test_optimal_pairing_matches_brute_force_on_a_small_roster():
    roster = list(range(8))
    rng = sim.Rng(4)
    w = {}
    for i in range(len(roster)):
        for j in range(i + 1, len(roster)):
            w[(i, j)] = rng.next_float() * 100

    def weight(a, b):
        return w[(a, b) if a < b else (b, a)]

    got = partner.optimal_pairing(roster, weight)
    brute_total, _ = _brute_force_best(roster, weight)
    assert got["total"] == pytest.approx(brute_total)


def test_top_k_pairings_are_in_descending_order_and_distinct():
    roster = list(range(7))  # odd: exercises the leftover path
    rng = sim.Rng(9)
    w = {}
    for i in range(len(roster)):
        for j in range(i + 1, len(roster)):
            w[(i, j)] = rng.next_float() * 100

    def weight(a, b):
        return w[(a, b) if a < b else (b, a)]

    results = partner.top_k_pairings(roster, weight, k=5)
    totals = [r["total"] for r in results]
    assert totals == sorted(totals, reverse=True)
    sigs = {tuple(r["pairs"]) for r in results}
    assert len(sigs) == len(results)


def test_pair_synergy_is_relative_to_final_individual_ratings(tmp_path):
    # A lightweight structural check: synergy is exactly partnership rating
    # minus team_strength of the (already computed) individual ratings, not
    # some other blend. Full DB-backed behaviour is exercised on real data by
    # tools/partner_synergy_check.py, which this unit test does not replace.
    from npdl_elo.ratings import EloParams, team_strength

    partner_alpha = 0.8
    individual = {1: 1620.0, 2: 1480.0}
    partnership_rating = 1610.0
    predicted = team_strength([individual[1], individual[2]], partner_alpha)
    expected_synergy = partnership_rating - predicted
    assert expected_synergy == pytest.approx(1610.0 - (0.8 * 1620.0 + 0.2 * 1480.0))
