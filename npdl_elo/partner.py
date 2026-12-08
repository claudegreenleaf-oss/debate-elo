"""Partner optimizer: predicted team rating for every candidate pair in a
roster, and the pairing that maximises the sum.

Predicted team rating for a candidate pair is exactly

    team_strength([rating_a, rating_b], partner_alpha) + synergy(a, b)

-- the engine's own partnership formula (ratings.team_strength), plus the
MEASURED synergy of that specific pair if they have debated together before,
else 0. This is the same formula site/sim.js's predictPairRating computes, so
a number shown from either side agrees with the other.

Synergy (see ``pair_synergy``) is how much a pair's own partnership rating
(enrich.partnership_ratings, which rates the pair AS a competitor) differs
from what team_strength of their two individual ratings alone would predict.
mismatch_damp and partner_split (ratings.py) model something upstream of this
-- how a joint result's credit is split between two individual ratings.
Synergy is downstream of it: given the two individual ratings that split
already produced, do this pair, together, outperform what those two ratings
alone say they should?

Whether that signal is worth using at all is an empirical question, answered
by tools/partner_synergy_check.py: does a pair's synergy measured on season
2025 predict their SURPRISE (actual score minus what their two individual
ratings alone would predict) on season 2026 matches, for the same pair
re-teaming? Measured result: r = 0.040 over 342 (pair, next-season-match)
observations, 95% bootstrap CI [-0.065, 0.139] -- includes zero. **This is
noise, not signal**, so the optimizer ships on individual ratings alone:
callers should build their weight function from ``predict_pair_rating(...,
synergy=0.0)`` (its default), not from ``pair_synergy``'s numbers. That
function is still exported, because "how did this pair do relative to what
their two ratings predicted" is a fair thing to SHOW someone about a pair
they already have (the brief's "over/under-performance" display) -- it is
only unfit to steer WHICH pairing the optimizer recommends.

The matching itself (``optimal_pairing`` and ``top_k_pairings``) is an EXACT
solver: a roster is a complete graph (any two people are a legal candidate
pair), so this is plain maximum-weight general matching, not bipartite
matching and not a problem with forbidden edges that would make Blossom's
odd-cycle handling earn its keep over a bitmask DP. The DP is
O(free_n * 2^free_n): instant up to about a 20-person roster, still exact but
increasingly slow (seconds to low minutes in this pure-Python reference; the
JS twin in site/sim.js, using typed arrays and V8's JIT, is roughly an order
of magnitude faster on the same input but has the identical asymptotic
ceiling) up to the roster-of-30 the brief allows for. Top-K alternatives use
Murty's ranking algorithm on top of that DP: an exact branch-and-bound that
partitions "every matching other than the best one found so far" into
disjoint forbid/force subproblems, each solved by the same DP, so the top-5
alternatives are the TRUE top 5, not an approximation.
"""
from __future__ import annotations

import heapq
import itertools

from .ratings import BASE_RATING, EloParams, load_matches, run_elo, team_strength
from . import enrich

NEG_INF = float("-inf")


def predict_pair_rating(rating_a: float, rating_b: float, partner_alpha: float,
                        synergy: float = 0.0) -> float:
    return team_strength([rating_a, rating_b], partner_alpha) + synergy


def pair_synergy(conn, params: EloParams, min_games: int = 8) -> dict[tuple[int, int], dict]:
    """Measured synergy for every pair that has played at least ``min_games``
    rounds together: their own partnership rating minus what team_strength of
    their two (final, current) individual ratings would have predicted.

    Both ratings are run to the end of the same match history, so this is a
    "how did this pair do relative to their final individual standing"
    number, not a forward-looking prediction -- see partner_synergy_check.py
    for whether it survives as one.
    """
    matches = load_matches(conn)
    state, _ = run_elo(matches, params)
    pr = enrich.partnership_ratings(conn, params)
    out = {}
    for team, games in pr["games"].items():
        if games < min_games or len(team) != 2:
            continue
        a, b = team
        ra = state.rating.get(a, BASE_RATING)
        rb = state.rating.get(b, BASE_RATING)
        predicted = team_strength([ra, rb], params.partner_alpha)
        out[team] = {
            "synergy": pr["rating"][team] - predicted,
            "games": games,
            "partnership_rating": pr["rating"][team],
            "predicted_from_individuals": predicted,
        }
    return out


def _canon(a: int, b: int) -> tuple[int, int]:
    return (a, b) if a < b else (b, a)


def _best_matching(ids: list, weight, forced=(), forbidden: frozenset = frozenset()):
    """Exact max-weight matching by bitmask DP, honouring forced pairs and a
    forbidden set. Returns (free_part_total, pairs_including_forced, leftover)
    or None if `forced` itself is infeasible (never happens here, since forced
    pairs are always disjoint by construction in top_k_pairings).
    """
    forced_people = {p for pair in forced for p in pair}
    free = [i for i in ids if i not in forced_people]
    n = len(free)
    if n == 0:
        return 0.0, list(forced), None

    def w(a, b):
        return NEG_INF if _canon(a, b) in forbidden else weight(a, b)

    full = (1 << n) - 1
    dp = [NEG_INF] * (1 << n)
    choice: list = [None] * (1 << n)
    dp[0] = 0.0
    for mask in range(full + 1):
        if dp[mask] == NEG_INF:
            continue
        i = None
        for b in range(n):
            if not (mask >> b) & 1:
                i = b
                break
        if i is None:
            continue
        for b in range(i + 1, n):
            if (mask >> b) & 1:
                continue
            wt = w(free[i], free[b])
            if wt == NEG_INF:
                continue
            nmask = mask | (1 << i) | (1 << b)
            cand = dp[mask] + wt
            if cand > dp[nmask]:
                dp[nmask] = cand
                choice[nmask] = (i, b)
        if n % 2:
            nmask2 = mask | (1 << i)
            if dp[mask] > dp[nmask2]:
                dp[nmask2] = dp[mask]
                choice[nmask2] = (i, i)
    if dp[full] == NEG_INF:
        return None
    pairs = list(forced)
    leftover = None
    mask = full
    while mask:
        i, b = choice[mask]
        if i == b:
            leftover = free[i]
        else:
            pairs.append((free[i], free[b]))
        mask &= ~((1 << i) | (1 << b))
    return dp[full], pairs, leftover


def _solve(ids, weight, forced, forbidden):
    r = _best_matching(ids, weight, forced, forbidden)
    if r is None:
        return None
    free_total, pairs, leftover = r
    forced_total = sum(weight(a, b) for a, b in forced)
    return free_total + forced_total, pairs, leftover


def optimal_pairing(roster_ids: list, weight) -> dict:
    """The single best pairing. ``weight(a, b)`` is the predicted team rating
    for candidate pair (a, b); higher is better."""
    r = _solve(list(roster_ids), weight, (), frozenset())
    if r is None:
        return {"total": None, "pairs": [], "unpaired": list(roster_ids)}
    total, pairs, leftover = r
    return {"total": total, "pairs": sorted(_canon(*p) for p in pairs),
            "unpaired": [leftover] if leftover is not None else []}


def top_k_pairings(roster_ids: list, weight, k: int = 5) -> list[dict]:
    """The best pairing plus the (k-1) next best, by Murty's ranking algorithm.

    Exact: each entry is the true i-th best distinct pairing, not a greedy
    approximation. See the module docstring for the complexity this costs.
    """
    ids = list(roster_ids)
    counter = itertools.count()
    heap: list = []
    seen_sig = set()
    results = []

    def sig(pairs):
        return tuple(sorted(_canon(*p) for p in pairs))

    def push(forced, forbidden):
        r = _solve(ids, weight, forced, forbidden)
        if r is None:
            return
        total, pairs, leftover = r
        s = sig(pairs)
        heapq.heappush(heap, (-total, next(counter), forced, forbidden, total, tuple(pairs), leftover, s))

    push((), frozenset())
    while heap and len(results) < k:
        _, _, forced, forbidden, total, pairs, leftover, s = heapq.heappop(heap)
        if s in seen_sig:
            continue
        seen_sig.add(s)
        results.append({"total": total, "pairs": sorted(_canon(*p) for p in pairs),
                        "unpaired": [leftover] if leftover is not None else []})
        newly = sorted(_canon(*p) for p in pairs if p not in forced and tuple(reversed(p)) not in forced)
        prefix = list(forced)
        for p in newly:
            push(tuple(prefix), forbidden | {p})
            prefix.append(p)
    return results
