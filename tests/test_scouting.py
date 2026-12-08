"""The win-probability formula site/README.md documents for scouting (2.3).

The engine's prediction at forecast time (ratings.run_elo's `exp_gov`, before
any speaks fusion or motion offset - both zero in the shipped parli params)
is `expected(team_strength(gov), team_strength(opp), side_adv)`. A browser
cannot import ratings.py, so the scouting export ships `bundle.params` and a
plain-language formula in site/README.md instead. This file is the guarantee
that the two agree: a from-scratch reimplementation of the documented formula,
checked against the engine's own functions on random inputs.
"""
from __future__ import annotations

import random

from npdl_elo.ratings import SCALE, expected, team_strength


def documented_win_prob(gov_ratings, opp_ratings, alpha, side_adv):
    """The formula as site/README.md states it, independent of ratings.py.

    team strength = alpha * stronger partner + (1 - alpha) * weaker partner
    (mean of two if alpha is not meaningfully different, single rating for a
    one-person team); P(government wins) = 1 / (1 + 10 ** ((opp - gov - side_adv) / 400))
    """
    def team(ratings):
        if len(ratings) == 2:
            a, b = ratings
            hi, lo = (a, b) if a >= b else (b, a)
            return alpha * hi + (1.0 - alpha) * lo
        if len(ratings) == 1:
            return ratings[0]
        return sum(ratings) / len(ratings)

    d = (team(opp_ratings) - team(gov_ratings) - side_adv) / SCALE
    return 1.0 / (1.0 + 10.0 ** d)


def test_documented_formula_reproduces_the_engine_on_random_pairs():
    rng = random.Random(20260917)
    for _ in range(1000):
        r1, r2, r3, r4 = (rng.uniform(900.0, 2300.0) for _ in range(4))
        alpha = rng.uniform(0.5, 1.0)
        side_adv = rng.uniform(-60.0, 60.0)

        gov_ratings, opp_ratings = [r1, r2], [r3, r4]
        want = expected(team_strength(gov_ratings, alpha),
                        team_strength(opp_ratings, alpha), side_adv)
        got = documented_win_prob(gov_ratings, opp_ratings, alpha, side_adv)
        assert abs(got - want) < 1e-9


def test_documented_formula_handles_one_person_teams_too():
    # LD/policy scouting cards are one-on-one; team_strength([r], alpha) == r
    # for any alpha, so the documented formula has to fall back the same way.
    rng = random.Random(7)
    for _ in range(200):
        r1, r2 = rng.uniform(900.0, 2300.0), rng.uniform(900.0, 2300.0)
        side_adv = rng.uniform(-60.0, 60.0)
        want = expected(team_strength([r1], 0.8), team_strength([r2], 0.8), side_adv)
        got = documented_win_prob([r1], [r2], 0.8, side_adv)
        assert abs(got - want) < 1e-9


def test_a_400_point_gap_is_the_classic_ten_to_one_shot():
    # Sanity anchor for the documented formula, independent of the engine:
    # a 400-point gap with no side term is exactly the textbook 10:1 Elo odds.
    p = documented_win_prob([1900.0], [1500.0], 0.8, 0.0)
    assert abs(p - 10.0 / 11.0) < 1e-9
