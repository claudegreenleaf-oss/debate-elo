"""Derived facts the browsing surfaces need: canonical schools, per-round
history, break performances, and titles.

The rating pipeline only has to know who beat whom. A page people actually read
needs more: which school is really which, what a debater's individual rounds
cost or earned them, how deep they went at each tournament, and a shorthand for
"how good is this person" that does not require reading a number.
"""
from __future__ import annotations

import logging
import sqlite3
from collections import defaultdict

from .ratings import (BASE_RATING, EloParams, credit_weights, expected,
                      load_matches, load_schools, team_strength)

log = logging.getLogger(__name__)

# Titles are earned on *peak* rating, not current. A debater who was briefly
# among the best in the country did that; losing form later does not undo it.
# Thresholds are percentiles of peak Elo among debaters with a real record, so
# they stay meaningful as the dataset grows.
# Absolute thresholds rather than percentiles: a title should mean the same
# thing in 2018 and 2026, and should not be diluted as the dataset grows.
# Calibrated against the peak-Elo distribution of debaters with a real record -
# roughly the top 50, 250, 800 and 2,000 careers respectively.
TITLES = [
    ("GM", "Grandmaster", 1840),
    ("IM", "International Master", 1775),
    ("FM", "Master", 1700),
    ("CM", "Candidate Master", 1620),
]
TITLE_MIN_ROUNDS = 12
ATGM_COUNT = 15          # "All-Time GM": the pantheon, by peak rating ever

# Longevity awards, earned by showing up rather than by winning. Debate careers
# are short, so 300 rounds is genuinely rare and worth marking.
MILESTONES = [(300, "V"), (200, "IV"), (100, "III"), (50, "II"), (25, "I")]

# Extra rating views. Each carries the one-line explanation the page shows on
# hover, because a number nobody can interpret is worse than no number.
RATING_NOTES = {
    "elo": "Current rating. Every round moves it by how surprising the result was, "
           "scaled by how much is already known about each debater.",
    "peak_elo": "The highest this debater's rating ever reached, at any point in "
                "their career.",
    "glicko2": "An alternative rating that tracks its own uncertainty. It is less "
               "accurate here than Elo, and is shown mainly for its confidence band.",
    "glicko2_rd": "Glicko-2's uncertainty. A large band means the rating rests on "
                  "few or long-ago rounds and should be trusted less.",
    "form": "Rating change over this debater's last ten rounds. Positive means "
            "they are currently improving.",
    "sos": "Strength of schedule: the mean rating of every opponent faced. High "
           "values mean the record was earned against strong fields.",
    "perf": "Performance rating: the rating a debater's results would imply if "
            "they were exactly as good as their results, ignoring prior form.",
    "z_adj_mean": "Speaker points, standardised against each tournament's own "
                  "scale and corrected for how generous the judge is.",
    "percentile": "Share of rated debaters this debater is above.",
    "win_pct": "Share of rounds won, counting a 2-1 as two thirds of a win.",
}


def milestone(rounds: int) -> str | None:
    for n, code in MILESTONES:
        if rounds >= n:
            return code
    return None


def canonical_schools(conn: sqlite3.Connection, refresh: bool = False) -> dict:
    """Map every Tabroom school string onto the NPDL's canonical school list."""
    from . import rankings
    try:
        index = rankings.school_lookup(refresh=refresh)
    except Exception as exc:  # noqa: BLE001
        log.warning("school directory unavailable: %s", exc)
        return {}
    mapping: dict[str, dict] = {}
    for row in conn.execute("SELECT DISTINCT school FROM entries WHERE school IS NOT NULL"):
        rec = rankings.canonicalise(row["school"], index)
        if rec:
            mapping[row["school"]] = rec
    return mapping


def replay(conn: sqlite3.Connection, params: EloParams) -> dict:
    """Re-run the rating, recording what each round did to each debater.

    The per-round deltas are what let a profile read like a game history rather
    than a single number.

    WARNING - this is NOT the same arithmetic as ratings.run_elo, though it was
    written to be and still reads like it. It has not kept up: it is missing
    the between-season carry, the rust multiplier (time_k), the per-motion
    offset (motion_shrink), elimination depth (elim_depth_exp), the home-league
    term, the monotone-result clamp and the speaks fusion - every one of which
    is switched ON in the shipped parameters.

    Measured against run_elo on the full database: mean absolute difference 7.4
    rating points, median 4.3, p90 18.0, max 184.7, and only 18.7% of debaters
    agree to within a point. So a profile's rounds do not sum to the rating
    published beside them.

    Fixing it means either teaching this function the missing terms or having
    run_elo emit the per-round record itself. The second is better - one copy
    of the arithmetic is the only way this stays true - but either changes
    every delta currently on display, so it is a deliberate call rather than a
    tidy-up.
    """
    matches = load_matches(conn)
    schools = load_schools(conn)
    rating: dict[int, float] = {}
    games: dict[int, int] = {}
    history: dict[int, list] = defaultdict(list)
    # tournament -> person -> [wins, rounds, made_elims, deepest_round_seq]
    tperf: dict[tuple, list] = defaultdict(lambda: [0.0, 0, 0, 0])

    panel: dict[int, list[int]] = defaultdict(list)
    for r in conn.execute(
        "SELECT match_id, judge_id FROM ballots WHERE judge_id IS NOT NULL"):
        if r["judge_id"] not in panel[r["match_id"]]:
            panel[r["match_id"]].append(r["judge_id"])

    round_seq = {r["round_id"]: (r["seq"], r["is_elim"], r["label"])
                 for r in conn.execute("SELECT round_id, seq, is_elim, label FROM rounds")}
    tourn_name = {r["tourn_id"]: (r["name"], r["season"], r["start"])
                  for r in conn.execute("SELECT tourn_id, name, season, start FROM tournaments")}

    def get(p): return rating.get(p, BASE_RATING)

    def k_for(p):
        import math
        n = games.get(p, 0)
        return params.k_final + (params.k_init - params.k_final) * math.exp(
            -n / max(params.k_tau, 1e-9))

    for m in matches:
        gr = [get(p) for p in m.gov]
        orr = [get(p) for p in m.opp]
        g = team_strength(gr, params.partner_alpha)
        o = team_strength(orr, params.partner_alpha)
        exp_gov = expected(g, o, params.side_adv)

        target = m.gov_score
        if params.margin_weight and m.margin_z is not None:
            mw = params.margin_weight
            if params.margin_ramp > 0:
                seen = min(games.get(p, 0) for p in m.gov + m.opp)
                mw *= seen / (seen + params.margin_ramp)
            import math
            target = (1 - mw) * target + mw * (1 / (1 + math.exp(-m.margin_z)))
        delta = target - exp_gov
        weight = (m.n_ballots ** params.panel_exp) if params.panel_exp else 1.0
        if m.is_elim:
            weight *= params.elim_weight
        if params.field_exp and m.field_size:
            weight *= (max(m.field_size, 2) / 32.0) ** params.field_exp

        seq, is_elim, label = round_seq.get(m.round_id, (0, 0, ""))
        for side, mates, opps, ratings_, score in (
            ("G", m.gov, m.opp, gr, m.gov_score),
            ("O", m.opp, m.gov, orr, 1 - m.gov_score),
        ):
            sign = 1 if side == "G" else -1
            for pid, cw in zip(mates, credit_weights(ratings_, params.mismatch_damp)):
                d = sign * k_for(pid) * weight * cw * delta
                before = get(pid)
                history[pid].append([
                    m.tourn_id, m.season, m.date[:10], label, int(is_elim),
                    side, round(score, 3), [p for p in mates if p != pid],
                    list(opps), round(before, 1), round(d, 1), m.n_ballots,
                    panel.get(m.match_id, []),
                    # Opponent strength as it stood that day. Rating deltas are
                    # dominated by how unsure the model was, so "best win" has
                    # to mean the strongest opponent beaten, not the biggest
                    # number - everyone starts at 1500 and swings wildly early.
                    round(sum(rating.get(o, BASE_RATING) for o in opps) / max(len(opps), 1)),
                ])
                rating[pid] = before + d
                key = (m.tourn_id, pid)
                tperf[key][0] += score
                tperf[key][1] += 1
                tperf[key][2] = max(tperf[key][2], int(is_elim))
                tperf[key][3] = max(tperf[key][3], seq)
        for pid in m.gov + m.opp:
            games[pid] = games.get(pid, 0) + 1

    # Elimination depth is only meaningful relative to that event's last round.
    deepest: dict[int, int] = defaultdict(int)
    for (tid, _pid), v in tperf.items():
        deepest[tid] = max(deepest[tid], v[3])

    breaks = defaultdict(list)
    for (tid, pid), (wins, rounds, made, seq) in tperf.items():
        name, season, start = tourn_name.get(tid, ("?", None, ""))
        breaks[pid].append([tid, name, season, (start or "")[:10], round(wins, 1),
                            rounds, made, seq, deepest[tid]])
    for pid in breaks:
        breaks[pid].sort(key=lambda r: r[3], reverse=True)

    # Performance rating: what rating would exactly explain this record against
    # these opponents? Solved by bisection on the Elo expectation.
    perf, sos, form = {}, {}, {}
    for pid, rows in history.items():
        opps = []
        score = 0.0
        for r in rows:
            for o in r[8]:
                opps.append(rating.get(o, BASE_RATING))
            score += r[6] * max(len(r[8]), 1)
        n = len(opps)
        if not n:
            continue
        sos[pid] = round(sum(opps) / n)
        target = score / n
        lo, hi = 600.0, 2600.0
        for _ in range(40):
            mid = (lo + hi) / 2
            got = sum(expected(mid, o, params.side_adv) for o in opps) / n
            if got < target:
                lo = mid
            else:
                hi = mid
        perf[pid] = round((lo + hi) / 2)
        recent = rows[-10:]
        form[pid] = round(sum(r[10] for r in recent), 1)

    return {"history": history, "breaks": breaks, "rating": rating, "games": games,
            "perf": perf, "sos": sos, "form": form}


def assign_titles(conn: sqlite3.Connection) -> dict[int, str]:
    """Chess-style titles from peak rating."""
    rows = [(r["person_id"], r["peak_elo"], r["rounds"])
            for r in conn.execute(
                "SELECT person_id, peak_elo, rounds FROM debater_ratings")]
    eligible = sorted((r for r in rows if r[2] >= TITLE_MIN_ROUNDS),
                      key=lambda r: -r[1])
    if not eligible:
        return {}
    titles: dict[int, str] = {}
    for pid, peak, _r in eligible:
        for code, _label, cut in TITLES:
            if peak >= cut:
                titles[pid] = code
                break
    # The all-time tier sits above Grandmaster rather than replacing it, so the
    # GM population stays a real group instead of being emptied by the top few.
    for pid, _peak, _r in eligible[:ATGM_COUNT]:
        titles[pid] = "ATGM"
    return titles


def partnership_ratings(conn: sqlite3.Connection, params: EloParams) -> dict:
    """Rate partnerships as entities in their own right.

    A team's mean member rating answers "how good are these two people". It does
    not answer "how good are they *together*", which is a different question:
    partnerships have chemistry, a division of speaking roles, and time spent
    practising as a unit. So this runs the same Elo machinery with the pair
    itself as the competitor - a partnership starts at the base rating, earns
    its own K decay from its own round count, and never inherits anything from
    the individual ratings.

    The two numbers disagreeing is the interesting part: a pair rated well above
    its members has more than the sum of them.
    """
    matches = load_matches(conn)
    rating: dict[tuple, float] = {}
    games: dict[tuple, int] = {}
    peak: dict[tuple, float] = {}
    wins: dict[tuple, float] = {}
    import math

    def key(team):
        return tuple(sorted(team))

    def get(t):
        return rating.get(t, BASE_RATING)

    def k_for(t):
        n = games.get(t, 0)
        return params.k_final + (params.k_init - params.k_final) * math.exp(
            -n / max(params.k_tau, 1e-9))

    for m in matches:
        g, o = key(m.gov), key(m.opp)
        eg = expected(get(g), get(o), params.side_adv)
        delta = m.gov_score - eg
        weight = (m.n_ballots ** params.panel_exp) if params.panel_exp else 1.0
        if m.is_elim:
            weight *= params.elim_weight
        rating[g] = get(g) + k_for(g) * weight * delta
        rating[o] = get(o) - k_for(o) * weight * delta
        for t, sc in ((g, m.gov_score), (o, 1 - m.gov_score)):
            games[t] = games.get(t, 0) + 1
            wins[t] = wins.get(t, 0.0) + sc
            peak[t] = max(peak.get(t, BASE_RATING), rating[t])

    return {"rating": rating, "games": games, "peak": peak, "wins": wins}
