"""Can a rating be earned entirely against people who are not very good?

Prompted by Clara Waldron and Lucy Bernardo sitting high in the table while
looking like a local pairing that has never met the top of the circuit.

Elo transmits information through the opponent graph: my rating is meaningful
relative to yours only because we are connected by a chain of results. A pair
who beat a weak regional field every weekend and never play anyone from the
national circuit sit in a weakly-connected corner of that graph, and their
rating is pinned only against their own pool. Nothing in the engine currently
knows the difference between beating the 40th-best team and beating a team that
has itself only ever played locals.

`field_exp` is the closest thing to a defence and it is not one: it weights by
how MANY entries were at the tournament, not by how good they were.

Reported per debater:
  opp mean/max   the strength of who they actually played
  top-200 rnds   rounds against a debater in the current top 200
  reach          the highest-rated debater they have ever faced
  pool           how much of their record is against the same handful of people

and then the same statistics for the whole top 40, so the question "is this pair
unusual?" gets an answer rather than an impression.

    .venv/bin/python tools/cs_sched.py --who Waldron Bernardo
"""
from __future__ import annotations

import argparse
import collections
import dataclasses
import json

import numpy as np

import coldstart as cs
from npdl_elo.ratings import load_speaks, run_elo


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--who", nargs="*", default=["Waldron", "Bernardo"])
    ap.add_argument("--top", type=int, default=40)
    args = ap.parse_args()
    ctx = cs.Ctx()
    z = load_speaks(ctx.conn)
    sp = json.load(open(f"{cs.DATA}/speak_params.json"))
    params = dataclasses.replace(ctx.params, partner_split=0.05, **sp)

    st, _ = run_elo(ctx.matches, params, schools=ctx.schools,
                    leagues=ctx.leagues, speaks=z)
    names, last = {}, {}
    for r in ctx.conn.execute(
            "SELECT person_id, display_name, last_seen FROM debaters"):
        names[r["person_id"]] = r["display_name"] or str(r["person_id"])
        last[r["person_id"]] = r["last_seen"] or ""

    rating = {p: st.display(p) for p in st.rating}
    active = [p for p, n in st.games.items()
              if n >= 20 and last.get(p, "") >= "2024-01-01"]
    order = sorted(active, key=lambda p: -rating[p])
    rank = {p: i + 1 for i, p in enumerate(order)}
    top200 = set(order[:200])

    # Who each debater faced, and how often.
    opps = collections.defaultdict(collections.Counter)
    for m in ctx.matches:
        for a, b in ((m.gov, m.opp), (m.opp, m.gov)):
            for p in a:
                for q in b:
                    opps[p][q] += 1

    def stats(p):
        c = opps[p]
        if not c:
            return None
        rs = [rating.get(q, 1500.0) for q in c.elements()]
        n = sum(c.values())
        # Herfindahl over opponents: 1.0 means always the same person, low
        # means a broad schedule.
        conc = sum((v / n) ** 2 for v in c.values())
        return {
            "n": n,
            "mean": float(np.mean(rs)),
            "max": float(max(rs)),
            "top200": sum(v for q, v in c.items() if q in top200),
            "distinct": len(c),
            "conc": conc,
        }

    print(f"{len(order):,} active debaters (20+ rounds, seen since 2024)\n")
    hdr = (f"  {'#':>4} {'debater':<32}{'elo':>7}{'rnds':>6}{'opp mean':>10}"
           f"{'opp max':>9}{'top200 rnds':>12}{'distinct':>9}")
    print("1. The pair in question, against the rest of the top of the table")
    print(hdr)

    def show(p, tag=""):
        s = stats(p)
        if not s:
            return
        print(f"  {rank.get(p, 0):>4} {names[p][:31]:<32}{rating[p]:>7.0f}"
              f"{s['n']:>6}{s['mean']:>10.0f}{s['max']:>9.0f}"
              f"{s['top200']:>12}{s['distinct']:>9}{tag}")

    named = [p for p in st.rating
             if any(w.lower() in names.get(p, "").lower() for w in args.who)]
    named.sort(key=lambda p: -rating[p])
    for p in named[:8]:
        show(p, "   <-- asked about")
    print()
    for p in order[:args.top]:
        if p not in named:
            show(p)

    # --- is a weak schedule associated with a higher rating? ----------------
    rows = [(p, rating[p], stats(p)) for p in order[:400]]
    rows = [(p, r, s) for p, r, s in rows if s]
    print(f"\n2. Across the top 400, does who you played track what you are rated?")
    om = np.array([s["mean"] for _, _, s in rows])
    t2 = np.array([s["top200"] / s["n"] for _, _, s in rows])
    rt = np.array([r for _, r, _ in rows])
    print(f"   corr(rating, mean opponent rating)      {np.corrcoef(rt, om)[0,1]:+.3f}")
    print(f"   corr(rating, share of rounds vs top200) {np.corrcoef(rt, t2)[0,1]:+.3f}")
    print("   A rating system with a connected graph should show both positive:")
    print("   the highly rated got there by beating good people. Near zero for")
    print("   the second would mean the top of the table contains debaters who")
    print("   have simply never been tested.")

    lo = [(p, r, s) for p, r, s in rows[:args.top] if s["top200"] / s["n"] < 0.25]
    print(f"\n3. In the top {args.top}, {len(lo)} debaters played under a quarter of")
    print(f"   their rounds against the top 200:")
    for p, r, s in lo:
        print(f"   {rank[p]:>4} {names[p][:31]:<32}{r:>7.0f}"
              f"  {100*s['top200']/s['n']:>5.1f}% vs top200, "
              f"best opponent {s['max']:.0f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
