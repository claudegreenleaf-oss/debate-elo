"""Leakage-free Elo predictions: ratings frozen at each tournament's start.

run_elo forward-chains through a tournament, so its round-4 forecast has already
absorbed rounds 1-3 of that same tournament -- results that are, by construction,
exactly what we are trying to recover. This rebuilds every prediction in an event
from each debater's rating on *arrival*, taken from the RoundRecord of their
first match there.

The predictor here is rating-only (team_strength + expected). The full engine
also carries a home-league adjustment and field/judge terms, so this slightly
understates what a properly frozen version of the real model would do.
"""
import json
import sqlite3
import sys

sys.path.insert(0, "tools")
sys.path.insert(0, ".")


def frozen_predictions(db="data/npdl.sqlite", params_path="data/elo_params.json"):
    """(round_id, frozenset{entry_a, entry_b}) -> (gov_entry, P(gov wins))."""
    from npdl_elo import ratings

    con = sqlite3.connect(db)
    con.row_factory = sqlite3.Row
    matches = ratings.load_matches(con)
    with open(params_path) as fh:
        raw = json.load(fh)
    fields = set(ratings.EloParams.__dataclass_fields__)
    params = ratings.EloParams(**{k: v for k, v in raw.items() if k in fields})
    schools = ratings.load_schools(con)
    try:
        speaks = ratings.load_speaks(con)
    except Exception:
        speaks = None

    state, _ = ratings.run_elo(matches, params, schools=schools, speaks=speaks,
                               record_rounds=True)

    by_match = {int(m.match_id): m for m in matches}
    order = {int(m.match_id): i for i, m in enumerate(matches)}

    # earliest rating_before per (tourn, person)
    first = {}
    for rr in state.rounds:
        m = by_match.get(int(rr.match_id))
        if m is None:
            continue
        key = (int(m.tourn_id), int(rr.person_id))
        pos = order[int(rr.match_id)]
        prev = first.get(key)
        if prev is None or pos < prev[0]:
            first[key] = (pos, float(rr.rating_before))

    default = getattr(state, "default_rating", None) or 1500.0
    alpha = params.partner_alpha
    side = params.side_adv

    ent = {}
    for mid, rid, gov, opp in con.execute(
        "select match_id, round_id, gov_entry, opp_entry from matches"
    ):
        ent[int(mid)] = (int(rid), int(gov), int(opp))

    out = {}
    for m in matches:
        row = ent.get(int(m.match_id))
        if not row:
            continue
        rid, gov_e, opp_e = row
        t = int(m.tourn_id)
        gr = [first.get((t, int(p)), (0, default))[1] for p in m.gov]
        orr = [first.get((t, int(p)), (0, default))[1] for p in m.opp]
        if not gr or not orr:
            continue
        pg = ratings.expected(ratings.team_strength(gr, alpha),
                              ratings.team_strength(orr, alpha), side)
        out[(rid, frozenset((gov_e, opp_e)))] = (gov_e, float(pg))
    return out


if __name__ == "__main__":
    import pickle
    p = frozen_predictions()
    print("frozen predictions:", len(p))
    with open(sys.argv[1], "wb") as fh:
        pickle.dump(p, fh)
    print("cached")
