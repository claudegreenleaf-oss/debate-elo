"""Does the simulator's break probability mean anything? Validate it against
who actually broke, on the last 20 tournaments with a single clean elim
bracket.

For each tournament this rebuilds every debater's rating from matches strictly
BEFORE that tournament's start (so the simulator is never handed information
about the tournament it is predicting), forms each entry's team rating with
the engine's own team_strength, and runs the simulator on the real field, the
real number of prelims and the real break size. The simulated break
probability for each entry is then scored against whether that entry actually
appears in any elimination round.

"Single clean elim bracket" is doing real work in that first sentence, and it
was not the first filter tried. events.event_id is not always one bracket:
tourn 40344's "Open Parliamentary" event holds TWO concurrent elim brackets
under one event_id (an is_elim round with 8 matches followed immediately by a
"final" of 1 match -- a 16-team bracket with no octas or semis in between --
interleaved in round-sequence order with a separate 4/2/1 bracket). Scoring
that event whole means asking the simulator to predict a single global
break cutoff over the combined field when the tournament actually ran two
separate cutoffs over two separate sub-fields (varsity and novice/JV, most
likely) -- a rating-based simulator will always look miscalibrated against a
ground truth it was never modelling. It was caught by the first run of this
script scoring badly worse than a coinflip baseline; requiring the elim
round match counts to form an exact halving sequence down to a final
(``candidate_events``'s ``_is_clean_bracket``) is what fixed it. See
docs/ROADMAP.md 2.7 and the wave 2 report for the before/after numbers.

    .venv/bin/python tools/sim_validate.py
    .venv/bin/python tools/sim_validate.py --n 20 --sims 500 --db data/npdl.sqlite

Reports the Brier score over every (team, tournament) pair and a 10-bin
calibration table (predicted vs observed), plus a coin-flip and a
"break the top-break_size prelim seeds" baseline for scale.
"""
from __future__ import annotations

import argparse
import json
import sqlite3

from npdl_elo import sim
from npdl_elo.ratings import BASE_RATING, EloParams, load_matches, run_elo, team_strength


def _clean_bracket_size(conn: sqlite3.Connection, event_id: int) -> int | None:
    """The break size, IF this event's elim rounds are one clean single-elim
    bracket: match counts, in round order, halving exactly down to a final.
    Returns None for anything else (a merged multi-bracket event, a bracket
    missing a round, byes recorded as their own zero-match round, ...) rather
    than guess at a break size the data does not actually support.
    """
    counts = [r["n"] for r in conn.execute(
        "SELECT COUNT(*) AS n FROM matches m JOIN rounds r USING (round_id) "
        "WHERE r.event_id = ? AND r.is_elim = 1 GROUP BY r.round_id ORDER BY r.seq",
        (event_id,))]
    if not counts or counts[-1] != 1:
        return None
    for i in range(len(counts) - 1):
        if counts[i] != 2 * counts[i + 1]:
            return None
    return 2 * counts[0]


def candidate_events(conn: sqlite3.Connection, n: int, pool: int = 300) -> list[dict]:
    """The most recent n (tourn, event) pairs whose elim rounds form one clean
    single-elim bracket (see _clean_bracket_size), one per tournament: the
    largest such event, so a novice or JV side-bracket does not crowd out the
    main one when both happen to be clean on their own.
    """
    rows = conn.execute("""
        SELECT e.event_id, e.tourn_id, e.division, t.start,
               SUM(CASE WHEN r.is_elim = 0 THEN 1 ELSE 0 END) AS n_prelim_rounds,
               SUM(CASE WHEN r.is_elim = 1 THEN 1 ELSE 0 END) AS n_elim_rounds,
               COUNT(DISTINCT m.match_id) AS n_matches
        FROM events e
        JOIN tournaments t USING (tourn_id)
        JOIN rounds r ON r.event_id = e.event_id
        JOIN matches m ON m.round_id = r.round_id
        GROUP BY e.event_id
        HAVING n_prelim_rounds >= 3 AND n_elim_rounds >= 1 AND n_matches >= 12
        ORDER BY t.start DESC
        LIMIT ?
    """, (pool,)).fetchall()
    by_tourn: dict[int, dict] = {}
    for r in rows:
        d = dict(r)
        break_size = _clean_bracket_size(conn, d["event_id"])
        if break_size is None:
            continue
        d["break_size"] = break_size
        cur = by_tourn.get(d["tourn_id"])
        if cur is None or d["n_matches"] > cur["n_matches"]:
            by_tourn[d["tourn_id"]] = d
    ordered = sorted(by_tourn.values(), key=lambda d: d["start"], reverse=True)
    return ordered[:n]


def event_field(conn: sqlite3.Connection, event_id: int, ratings: dict[int, float],
                partner_alpha: float) -> tuple[list[dict], int, set[int]]:
    """entries (as sim.simulate fields), the actual break size, and the set of
    entry ids that actually appeared in an elim round."""
    roster: dict[int, list[int]] = {}
    for r in conn.execute(
            "SELECT entry_id, person_id FROM entry_debaters ed "
            "JOIN entries en USING (entry_id) WHERE en.event_id = ?", (event_id,)):
        roster.setdefault(r["entry_id"], []).append(r["person_id"])

    field = []
    for entry_id, persons in roster.items():
        vals = [ratings.get(p, BASE_RATING) for p in persons]
        rating = team_strength(vals, partner_alpha) if vals else BASE_RATING
        field.append({"id": entry_id, "rating": rating})

    # The FIRST elim round only: with a clean bracket confirmed by
    # _clean_bracket_size, that round's entries ARE the break, and using only
    # it (rather than every elim round) avoids over-counting a bye who never
    # plays a match but still advances, which a later-round union would
    # otherwise need a separate rule for.
    first_elim = conn.execute(
        "SELECT round_id FROM rounds WHERE event_id = ? AND is_elim = 1 "
        "ORDER BY seq LIMIT 1", (event_id,)).fetchone()
    broke: set[int] = set()
    if first_elim:
        for r in conn.execute(
                "SELECT gov_entry, opp_entry FROM matches WHERE round_id = ?",
                (first_elim["round_id"],)):
            if r["gov_entry"] is not None:
                broke.add(r["gov_entry"])
            if r["opp_entry"] is not None:
                broke.add(r["opp_entry"])
    return field, len(broke), broke


def brier(pairs: list[tuple[float, int]]) -> float:
    return sum((p - o) ** 2 for p, o in pairs) / len(pairs) if pairs else float("nan")


def calibration(pairs: list[tuple[float, int]], bins: int = 10) -> list[dict]:
    out = []
    for i in range(bins):
        lo, hi = i / bins, (i + 1) / bins
        chunk = [(p, o) for p, o in pairs if (lo <= p < hi) or (i == bins - 1 and p == 1.0)]
        if not chunk:
            continue
        out.append({"bin": f"{lo:.1f}-{hi:.1f}", "n": len(chunk),
                    "predicted": sum(p for p, _ in chunk) / len(chunk),
                    "observed": sum(o for _, o in chunk) / len(chunk)})
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default="data/npdl.sqlite")
    ap.add_argument("--params", default="data/elo_params.json")
    ap.add_argument("--n", type=int, default=20)
    ap.add_argument("--sims", type=int, default=500)
    args = ap.parse_args()

    conn = sqlite3.connect(f"file:{args.db}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    params = EloParams(**json.load(open(args.params)))
    all_matches = load_matches(conn)

    events = candidate_events(conn, args.n)
    if not events:
        print("no tournaments found with both prelim and elim rounds")
        return 1

    sim_pairs: list[tuple[float, int]] = []
    seed_pairs: list[tuple[float, int]] = []   # baseline: 1.0 for top-break_size prelim seed, else 0
    coin_pairs: list[tuple[float, int]] = []
    per_tourn = []
    import sys
    import time
    for ev in events:
        t0 = time.time()
        date = ev["start"][:10]
        prior = [m for m in all_matches if m.date[:10] < date]
        state, _ = run_elo(prior, params)
        print(f"  tourn {ev['tourn_id']} ({date}): {len(prior):,} prior matches, "
              f"elo in {time.time()-t0:.1f}s", file=sys.stderr, flush=True)
        field, counted_broke, broke = event_field(conn, ev["event_id"], state.rating, params.partner_alpha)
        break_size = ev["break_size"]
        if counted_broke != break_size:
            print(f"    WARNING: round-1-elim entries ({counted_broke}) != the clean "
                  f"bracket size ({break_size}) for event {ev['event_id']} -- skipping",
                  file=sys.stderr)
            continue
        if len(field) < 4 or break_size < 2 or break_size >= len(field):
            continue
        result = sim.simulate(field, None, int(ev["n_prelim_rounds"]), break_size,
                              {"side_adv": params.side_adv, "partner_alpha": params.partner_alpha},
                              n_sims=args.sims, seed=int(ev["tourn_id"]))
        ids = result["teams"]
        probs = result["break_prob"]
        outcomes = [1 if i in broke else 0 for i in ids]
        sim_pairs.extend(zip(probs, outcomes))
        coin_pairs.extend((break_size / len(field), o) for o in outcomes)
        # prelim-seed baseline needs its own quick replay: rank by rating alone
        # (no game played yet), which is the null model a rating-based sim
        # ought to beat if it is doing anything beyond "the favourites break".
        ranked = sorted(range(len(field)), key=lambda i: -field[i]["rating"])
        seed_break = {field[i]["id"] for i in ranked[:break_size]}
        seed_pairs.extend((1.0 if i in seed_break else 0.0, o) for i, o in zip(ids, outcomes))
        per_tourn.append({"tourn_id": ev["tourn_id"], "event_id": ev["event_id"],
                          "date": date, "field": len(field), "break_size": break_size,
                          "brier": brier(list(zip(probs, outcomes)))})

    print(json.dumps({
        "tournaments_used": len(per_tourn),
        "teams_scored": len(sim_pairs),
        "brier_simulator": brier(sim_pairs),
        "brier_rating_only_baseline": brier(seed_pairs),
        "brier_coinflip_baseline": brier(coin_pairs),
        "calibration": calibration(sim_pairs),
        "per_tournament": per_tourn,
    }, indent=2, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
