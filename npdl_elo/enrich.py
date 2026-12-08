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

from .ratings import (BASE_RATING, EloParams, expected, load_leagues,
                      load_matches, load_schools, load_speaks, run_elo)

log = logging.getLogger(__name__)

# Titles are earned on *peak* rating, not current. A debater who was briefly
# among the best in the country did that; losing form later does not undo it.
# Thresholds are percentiles of peak Elo among debaters with a real record, so
# they stay meaningful as the dataset grows.
# Absolute thresholds rather than percentiles: a title should mean the same
# thing in 2018 and 2026, and should not be diluted as the dataset grows.
# Calibrated against the peak-Elo distribution of debaters with a real record -
# roughly the top 50, 250, 800 and 2,000 careers respectively.
# Cutoffs are on peak_elo, and peak_elo moved twice, so these are not the numbers
# they were.
#
# First, the peak itself was wrong. It used to be the running maximum of the
# instantaneous rating, and a running maximum never comes back down, so it kept
# every high draw of noise permanently - about 80 points above what it claimed to
# measure, flat across experience levels, which is the signature of selection on
# noise rather than of anyone peaking and declining. `EloParams.peak_window` now
# averages the last eight rounds before a rating may set a peak.
#
# Second, the displayed rating is now the simplified engine, which sits on a
# different scale from the elaborate one.
#
# ABSOLUTE cutoffs are therefore meaningless across either change: left alone they
# would have stripped titles from about a third of the people who held them. These
# are the ORIGINAL populations (GM 318, IM 535, FM 1,051, CM 2,006 over the 4,173
# title-eligible debaters) re-derived on the current scale, so the same number of
# debaters hold each title and nobody loses one to a measurement fix.
# tools/peak_window.py recomputes them if the engine changes again.
# Per-format now, and derived rather than written down. Preserving exact
# POPULATIONS was the right invariant when only the scale moved; it is the wrong
# one once the population itself quadruples (parli went from 4,173 title-eligible
# debaters to 8,526 when discovery widened to all of Tabroom) and once there are
# four separate pools on four separate scales - policy's GM cutoff is 2017.5
# against LD's 1825.6, so one shared number would mean nothing.
#
# The invariant kept is the original PROPORTION: GM 7.6%, IM 12.8%, FM 25.2%,
# CM 48.1% of title-eligible debaters, applied within each format. Nobody who
# held a title loses one, because the share is preserved on a population that
# only grew. tools/title_cutoffs.py recomputes and writes data/<fmt>/titles.json.
_FALLBACK_TITLES = [
    ("GM", "Grandmaster", 1746.6),
    ("IM", "International Master", 1698.5),
    ("FM", "Master", 1630.7),
    ("CM", "Candidate Master", 1559.7),
]
TITLE_MIN_ROUNDS = 12
_FALLBACK_ATGM = 15      # "All-Time GM": the pantheon, by peak rating ever


def _load_titles():
    """Cutoffs for the active format, falling back to the original parli set."""
    try:
        from . import config
        path = config.data_file("titles.json")
        if path.exists():
            import json
            data = json.loads(path.read_text())
            titles = [(t["code"], t["label"], t["cutoff"]) for t in data["titles"]]
            return titles, data.get("atgm_count", _FALLBACK_ATGM)
    except Exception:                                  # noqa: BLE001
        pass
    return list(_FALLBACK_TITLES), _FALLBACK_ATGM


TITLES, ATGM_COUNT = _load_titles()

# Longevity awards, earned by showing up rather than by winning. Debate careers
# are short, so 300 rounds is genuinely rare and worth marking.
MILESTONES = [(300, "V"), (200, "IV"), (100, "III"), (50, "II"), (25, "I")]

# Extra rating views. Each carries the one-line explanation the page shows on
# hover, because a number nobody can interpret is worse than no number.
RATING_NOTES = {
    "elo": "Current rating. Every round moves it by how surprising the result was, "
           "scaled by how much is already known about each debater. It is one "
           "noisy estimate, so a debater still improving can sit above their own "
           "peak, which is an average.",
    # The two the reader is most likely to question, because a rank that does not
    # descend with the number beside it is the single most common way this table
    # has looked broken.
    "rank": "All-time position on peak rating: the best this debater ever was, not "
            "what they are now. A rating decays with inactivity, so ordering by "
            "the current one puts a graduated debater below their own record. "
            "Only careers of 30 or more rounds are numbered; shorter ones are "
            "listed as provisional. Equal peaks share a rank.",
    "provisional": "Fewer than 30 career rounds, so the peak is a short stretch "
                   "and is not numbered against full careers. The rating itself "
                   "is real and keeps moving.",
    "tie": "Shares its rank with at least one other debater whose peak is the "
           "same to a tenth of a point.",
    "rank_stat": "A conservative floor: the Glicko-2 rating less three of its "
                 "uncertainty, so a thin or stale record is placed by how little "
                 "evidence stands behind it. Season lists are ordered by this "
                 "number. The all-time list is ordered by peak instead.",
    "rank_range": "Where this debater could sit if their rating were off by its "
                  "standard error in either direction: the rank of rating plus "
                  "error to the rank of rating minus error.",
    # No notes for peak_posterior / peak_lcb / drift_band: the batch ranking
    # model that produced them is built but not shipped, so a tooltip for them
    # would describe a column the bundle does not carry.
    "peak_elo": "The highest this debater's rating ever reached, measured over a "
                "trailing eight-round average so that one lucky round cannot set "
                "it. A debater still climbing can be above it.",
    "elo_se": "The plus or minus on the current rating: the standard error of "
              "measurement, from how well two halves of the same record agree. "
              "It shrinks as rounds accumulate, from about 150 points for a "
              "handful of rounds to under 90 for a long career.",
    "elo_rel": "Reliability, 0 to 1: the share of this rating that is signal "
               "rather than noise, from split-half agreement.",
    "glicko2": "An alternative rating that tracks its own uncertainty. It is less "
               "accurate here than Elo, and is shown mainly for its confidence band.",
    "glicko2_rd": "Glicko-2's uncertainty (rating deviation). A large value means "
                  "the rating rests on few or long-ago rounds. It is not the "
                  "source of the Elo plus or minus, which is elo_se.",
    "floor": "The lowest rating this debater's evidence supports: Glicko-2 less "
             "three deviations, the same number the season lists are ordered by.",
    "synergy": "How much better a partnership rated together than its members' "
               "own ratings predict, in rating points. Positive means the pair "
               "outperform their individual records.",
    "form": "Rating change over this debater's last ten rounds. Positive means "
            "they are currently improving.",
    "sos": "Strength of schedule: the mean rating of every opponent faced. High "
           "values mean the record was earned against strong fields.",
    "perf": "Performance rating: the rating a debater's results would imply if "
            "they were exactly as good as their results, ignoring prior form.",
    "z_adj_mean": "Speaker points, standardised against each tournament's own "
                  "scale and corrected for how generous the judge is. A z score "
                  "of 1 is one standard deviation above that tournament's "
                  "average speaker.",
    "z_score": "Standard deviations above or below the average, on the scale of "
               "the tournament or judge in question. 0 is average, 1 is clearly "
               "above, minus 1 clearly below.",
    "ballots": "Fractional ballots: a 2-1 panel decision counts as two thirds of "
               "a win and one third of a loss, so a record like 3.3 to 1.7 is "
               "five rounds with split panels.",
    "percentile": "Share of numbered debaters this debater is above.",
    "win_pct": "Share of rounds won, counting a 2-1 as two thirds of a win.",
    "no_roster": "Results are recorded, but the tournament published no entrant "
                 "names on Tabroom, so nobody could be identified or rated from "
                 "it.",
    "partial": "Fewer matches than three quarters of the entries: most of this "
               "tournament's ballots were never published, so its figures cover "
               "only part of the field.",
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
    """What each round did to each debater, as the engine itself did it.

    This used to be a second, simplified copy of the rating arithmetic, and it
    had drifted: no season carry, no rust, no motion offset, no elimination
    depth, no home-league term, no monotone clamp, no speaks fusion. Measured
    against run_elo it was out by a mean of 7.4 rating points, up to 184.7 at
    the worst, with only 18.7% of debaters agreeing to within a point - so a
    profile's rounds did not add up to the rating printed above them.

    It now asks the engine for its own per-round record instead. There is one
    copy of the arithmetic, and a history that reconciles by construction:

        rating_before + carry + delta == rating_after

    What stays here is the presentation join - round labels, panels, break
    depth, performance ratings - which is genuinely this module's job.
    """
    matches = load_matches(conn)
    state, _ = run_elo(matches, params, record_rounds=True,
                       schools=load_schools(conn), leagues=load_leagues(conn),
                       speaks=load_speaks(conn))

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
    by_id = {m.match_id: m for m in matches}

    for rec in state.rounds:
        m = by_id[rec.match_id]
        seq, is_elim, label = round_seq.get(m.round_id, (0, 0, ""))
        gov = rec.side == "G"
        mates, opps = (m.gov, m.opp) if gov else (m.opp, m.gov)
        score = m.gov_score if gov else 1.0 - m.gov_score
        pid = rec.person_id
        history[pid].append([
            m.tourn_id, m.season, m.date[:10], label, int(is_elim),
            rec.side, round(score, 3), [p for p in mates if p != pid],
            list(opps), round(rec.shown_before, 1),
            round(rec.shown_after - rec.shown_before, 1), m.n_ballots,
            panel.get(m.match_id, []),
            # Opponent strength as it stood that day. Rating deltas are
            # dominated by how unsure the model was, so "best win" has to mean
            # the strongest opponent beaten, not the biggest number - everyone
            # starts at 1500 and swings wildly early.
            round(rec.opp_mean),
            # Match id last, so the positional row format above is unchanged
            # for existing readers. Without it a consumer has to re-derive the
            # pairing by walking the match list in the same order and hoping.
            m.match_id,
        ])
        key = (m.tourn_id, pid)
        tperf[key][0] += score
        tperf[key][1] += 1
        tperf[key][2] = max(tperf[key][2], int(is_elim))
        tperf[key][3] = max(tperf[key][3], seq)

    rating = dict(state.rating)
    games = dict(state.games)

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
    perf, form = {}, {}
    for pid, rows in history.items():
        opps = []
        score = 0.0
        for r in rows:
            for o in r[8]:
                opps.append(state.display(o))
            score += r[6] * max(len(r[8]), 1)
        n = len(opps)
        if not n:
            continue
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
        form[pid] = round(sum(r[10] for r in rows[-10:]), 1)

    # Strength of schedule comes from the engine's own causal accumulator: the
    # mean rating each opponent CARRIED INTO the round. Averaging their final
    # ratings instead, which is what this did, makes a schedule look strong
    # because the people on it got good later.
    sos = {pid: round(state.sos_sum[pid] / n)
           for pid, n in state.sos_n.items() if n}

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
