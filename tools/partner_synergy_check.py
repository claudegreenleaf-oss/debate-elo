"""Wave 2 item 2.13: is a pair's measured synergy (partner.pair_synergy) real
signal, or noise the optimizer should not be trusting?

The test avoids circularity the way cs_partner.py insists on: synergy is
measured from one season, then checked against a DIFFERENT season's results
for the SAME pair, never against the season it was measured on.

  1. Individual ratings and pair_synergy, both frozen at the end of the last
     complete season (season 2025, i.e. everything before season 2026 starts).
  2. For every match in season 2026 where the SAME pair (>= 8 rounds together
     in season 2025) plays together again, compute the surprise that pair's
     result was against a prediction from their two INDIVIDUAL ratings alone
     (team_strength, no synergy term).
  3. Correlate that next-season surprise against the pair's season-2025
     synergy. A real chemistry effect predicts a positive correlation: a pair
     that overperformed their individuals before should keep doing it.

    .venv/bin/python tools/partner_synergy_check.py

Reports the correlation, its 95% bootstrap interval, and n. See the module
docstring in npdl_elo/partner.py for what ships if this comes back as noise.
"""
from __future__ import annotations

import json
import random
import sqlite3

from npdl_elo.ratings import BASE_RATING, EloParams, expected, load_matches, run_elo, team_strength

MIN_GAMES_PRIOR = 8


def pearson(xs, ys):
    n = len(xs)
    mx, my = sum(xs) / n, sum(ys) / n
    sxy = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    sxx = sum((x - mx) ** 2 for x in xs)
    syy = sum((y - my) ** 2 for y in ys)
    if sxx == 0 or syy == 0:
        return 0.0
    return sxy / (sxx * syy) ** 0.5


def bootstrap_ci(xs, ys, n_boot=2000, seed=0):
    rng = random.Random(seed)
    n = len(xs)
    vals = []
    idx = list(range(n))
    for _ in range(n_boot):
        sample = [rng.choice(idx) for _ in range(n)]
        vals.append(pearson([xs[i] for i in sample], [ys[i] for i in sample]))
    vals.sort()
    return vals[int(0.025 * n_boot)], vals[int(0.975 * n_boot)]


def main() -> int:
    conn = sqlite3.connect("file:data/npdl.sqlite?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    params = EloParams(**json.load(open("data/elo_params.json")))
    all_matches = load_matches(conn)

    seasons = sorted({m.season for m in all_matches})
    current_season = max(seasons)
    prior_season = current_season - 1
    print(f"seasons present: {seasons}; treating {prior_season} as the last "
          f"complete season, {current_season} as next")

    prior_matches = [m for m in all_matches if m.season <= prior_season]
    next_matches = [m for m in all_matches if m.season == current_season]
    state, _ = run_elo(prior_matches, params)

    # partner.pair_synergy takes a connection and rates over EVERY match in
    # it; the whole point here is a hard cutoff at the end of prior_season, so
    # the partnership-as-competitor Elo is replayed directly over
    # prior_matches (mirroring enrich.partnership_ratings's own loop) rather
    # than reused against the live database.
    import math
    pr_rating, pr_games = {}, {}

    def pkey(team):
        return tuple(sorted(team))

    def pget(t):
        return pr_rating.get(t, BASE_RATING)

    def pk_for(t):
        n = pr_games.get(t, 0)
        return params.k_final + (params.k_init - params.k_final) * math.exp(
            -n / max(params.k_tau, 1e-9))

    for m in prior_matches:
        g, o = pkey(m.gov), pkey(m.opp)
        eg = expected(pget(g), pget(o), params.side_adv)
        delta = m.gov_score - eg
        weight = (m.n_ballots ** params.panel_exp) if params.panel_exp else 1.0
        if m.is_elim:
            weight *= params.elim_weight
        pr_rating[g] = pget(g) + pk_for(g) * weight * delta
        pr_rating[o] = pget(o) - pk_for(o) * weight * delta
        for t in (g, o):
            pr_games[t] = pr_games.get(t, 0) + 1

    synergy_prior = {}
    for team, games in pr_games.items():
        if games < MIN_GAMES_PRIOR or len(team) != 2:
            continue
        a, b = team
        ra = state.rating.get(a, BASE_RATING)
        rb = state.rating.get(b, BASE_RATING)
        predicted = team_strength([ra, rb], params.partner_alpha)
        synergy_prior[team] = pr_rating[team] - predicted

    print(f"pairs with >= {MIN_GAMES_PRIOR} rounds together in season "
          f"{prior_season}: {len(synergy_prior):,}")

    surprises, syns = [], []
    for m in next_matches:
        for team, opp in ((tuple(sorted(m.gov)), m.opp), (tuple(sorted(m.opp)), m.gov)):
            if len(team) != 2 or team not in synergy_prior:
                continue
            a, b = team
            own = team_strength([state.rating.get(a, BASE_RATING),
                                 state.rating.get(b, BASE_RATING)], params.partner_alpha)
            other = team_strength([state.rating.get(p, BASE_RATING) for p in opp],
                                  params.partner_alpha) if len(opp) else BASE_RATING
            predicted = expected(own, other, params.side_adv if team == tuple(sorted(m.gov)) else -params.side_adv)
            actual = m.gov_score if team == tuple(sorted(m.gov)) else 1 - m.gov_score
            surprises.append(actual - predicted)
            syns.append(synergy_prior[team])

    n = len(surprises)
    if n < 20:
        print(f"only {n} next-season (pair, match) observations -- too few to "
              f"say anything; reporting raw numbers and stopping short of a verdict")
        print(json.dumps({"n": n, "verdict": "insufficient data"}))
        return 0

    r = pearson(syns, surprises)
    lo, hi = bootstrap_ci(syns, surprises)
    verdict = "REAL SIGNAL" if lo > 0 else ("NOISE" if lo <= 0 <= hi else "NEGATIVE?")
    print(f"n={n}  correlation(season-{prior_season} synergy, season-{current_season} "
          f"surprise) = {r:.4f}  95% CI [{lo:.4f}, {hi:.4f}]  -> {verdict}")
    print(json.dumps({"n": n, "r": r, "ci95": [lo, hi], "verdict": verdict}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
