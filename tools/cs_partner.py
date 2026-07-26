"""The junior-partner trap: does a debater get stuck below a stronger partner?

The claim: someone gets ahead on early luck, partners with a lower-rated
debater, the pair does well for a long time, and the junior partner never
catches up because the pair's success is already priced in by the senior
partner's rating.

The mechanism is real and it is not the credit split. `credit_weights` already
leaves the weaker partner on a FULL update. The trap is upstream, in
`team_strength`: with partner_alpha at 0.8 the pair's expected strength is
0.8*stronger + 0.2*weaker, so a partnership winning at exactly the rate that
expectation implies produces a surprise of zero - and zero times a full credit
weight is still zero. Neither partner moves, and whatever split they started
with is the split they keep. Within-team attribution is simply not identified
by team results.

Two things identify it: rounds played with OTHER partners, and speaker points,
which are awarded per debater. This measures the bias against the first and
then tests fixes, including a new `partner_split` term built on the second.

The bias measure avoids circularity by never using the rating to judge the
rating. For each debater it compares their standing INSIDE their main
partnership against their standing in rounds with other partners.

    .venv/bin/python tools/cs_partner.py
"""
from __future__ import annotations

import argparse
import collections
import dataclasses
import itertools
import json

import numpy as np

import coldstart as cs
from npdl_elo.ratings import load_speaks, run_elo


def diagnose(ctx, z, params, label):
    """How far does a debater's rating sit from what their speaks imply,
    as a function of how far below their usual partner they are rated?"""
    st, _ = run_elo(ctx.matches, params, schools=ctx.schools,
                    leagues=ctx.leagues, speaks=z)

    # Main partner = who they played most rounds with.
    pairs = collections.Counter()
    for m in ctx.matches:
        for team in (m.gov, m.opp):
            if len(team) == 2:
                pairs[tuple(sorted(team))] += 1
    main: dict[int, tuple[int, int]] = {}
    for (a, b), n in pairs.items():
        for x, y in ((a, b), (b, a)):
            if n > main.get(x, (0, 0))[1]:
                main[x] = (y, n)

    rows = []
    for pid, (mate, n) in main.items():
        if n < 8 or st.games.get(pid, 0) < 10:
            continue
        ns = st.speak_n.get(pid, 0.0)
        ns_m = st.speak_n.get(mate, 0.0)
        if ns < 5 or ns_m < 5:
            continue
        gap = st.rating[pid] - st.rating.get(mate, 1500.0)
        # Speaks say who was actually better, per debater, independent of the
        # team result that the ratings were built from.
        zgap = (st.speak_sum[pid] / ns) - (st.speak_sum[mate] / ns_m)
        rows.append((gap, zgap, n))
    if len(rows) < 50:
        print(f"  {label}: too few partnerships")
        return None

    gaps = np.array([r[0] for r in rows])
    zg = np.array([r[1] for r in rows])
    # Rating gap per sd of speaks gap. If ratings tracked individual skill, the
    # relationship would be tight; a shallow slope with wide scatter means the
    # rating gap inside a pair is largely inherited, not earned.
    A = np.vstack([zg, np.ones_like(zg)]).T
    slope, icpt = np.linalg.lstsq(A, gaps, rcond=None)[0]
    resid = gaps - (A @ [slope, icpt])
    r = float(np.corrcoef(zg, gaps)[0, 1])
    print(f"  {label:<28} n={len(rows):,}  slope {slope:>6.1f} pts/sd  "
          f"corr {r:>5.3f}  unexplained sd {np.std(resid):>5.0f}")
    return r, float(slope), float(np.std(resid))


def main_partner(ctx):
    """Who each debater played most of their rounds with."""
    pairs = collections.Counter()
    for m in ctx.matches:
        for team in (m.gov, m.opp):
            if len(team) == 2:
                pairs[tuple(sorted(team))] += 1
    main: dict[int, tuple[int, int]] = {}
    for (a, b), n in pairs.items():
        for x, y in ((a, b), (b, a)):
            if n > main.get(x, (0, 0))[1]:
                main[x] = (y, n)
    return main


def top_table(ctx, z, fused, best, top_n=40):
    """The attribution question where it is actually looked at: the top.

    An aggregate bias of a few rating points is invisible; the same bias
    deciding who is ranked 3rd and who is 11th is not. So this reports the
    movement inside the top of the table specifically, and names the debaters
    whose standing rests most heavily on a partner rather than on their own
    scores.
    """
    names, last = {}, {}
    for r in ctx.conn.execute(
            "SELECT person_id, display_name, last_seen FROM debaters"):
        names[r["person_id"]] = r["display_name"]
        last[r["person_id"]] = r["last_seen"] or ""
    main = main_partner(ctx)

    def table(params):
        st, _ = run_elo(ctx.matches, params, schools=ctx.schools,
                        leagues=ctx.leagues, speaks=z)
        # Only debaters with a current record, as the site ranks them.
        elig = [p for p, n in st.games.items()
                if n >= 20 and last.get(p, "") >= "2024-01-01"]
        order = sorted(elig, key=lambda p: -st.rating[p])
        return st, order

    st_a, ord_a = table(dataclasses.replace(fused, **{"speak_a": 0.0}))
    st_b, ord_b = table(dataclasses.replace(fused, **best))
    rank_a = {p: i + 1 for i, p in enumerate(ord_a)}
    rank_b = {p: i + 1 for i, p in enumerate(ord_b)}

    moved = [(p, rank_a[p], rank_b.get(p, 999)) for p in ord_a[:top_n]]
    shifts = [abs(a - b) for _, a, b in moved]
    entered = [p for p in ord_b[:top_n] if rank_a.get(p, 999) > top_n]
    print(f"\n3. The top {top_n}, where the ordering is actually read")
    print(f"   mean rank movement {np.mean(shifts):.1f} places, "
          f"max {max(shifts)}; {len(entered)} debaters enter the top {top_n} "
          f"who were not in it")

    print(f"\n   {'#':>3} {'debater':<34}{'rating':>8}{'new #':>7}"
          f"{'gap to partner':>16}{'speaks gap':>12}")
    for p, ra, rb in moved[:20]:
        mate, n = main.get(p, (None, 0))
        gap = zg = float("nan")
        if mate and st_a.speak_n.get(p, 0) >= 5 and st_a.speak_n.get(mate, 0) >= 5:
            gap = st_a.rating[p] - st_a.rating.get(mate, 1500.0)
            zg = (st_a.speak_sum[p] / st_a.speak_n[p]
                  - st_a.speak_sum[mate] / st_a.speak_n[mate])
        flag = ""
        if gap == gap and zg == zg and gap > 60 and zg < 0:
            # Rated well above the partner they play with, while scoring BELOW
            # them individually - the exact shape of an inherited gap.
            flag = "  <-- gap not supported by speaks"
        print(f"   {ra:>3} {names.get(p, str(p))[:33]:<34}"
              f"{st_a.rating[p]:>8.0f}{rb:>7}"
              f"{gap:>16.0f}{zg:>12.2f}{flag}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--workers", type=int, default=32)
    ap.add_argument("--only-top", action="store_true",
                    help="skip straight to the top-of-table comparison")
    args = ap.parse_args()
    ctx = cs.Ctx()
    z = load_speaks(ctx.conn)
    sp = json.load(open(f"{cs.DATA}/speak_params.json"))
    fused = dataclasses.replace(ctx.params, **sp)

    if args.only_top:
        # 0.05 rather than the validation pick of 0.2: the band table showed
        # 0.2 buying the thin bands at the veterans' expense (+0.0098 at 40+),
        # which the single validation number could not see.
        top_table(ctx, z, fused, {"partner_split": 0.05})
        return 0

    print("1. Is the rating gap inside a partnership earned or inherited?")
    print("   Comparing each debater's rating gap to their main partner against")
    print("   the gap in their SPEAKER scores, which are awarded individually.\n")
    diagnose(ctx, z, ctx.params, "shipped (alpha 0.8)")
    diagnose(ctx, z, dataclasses.replace(ctx.params, partner_alpha=0.5),
             "symmetric expectation")
    diagnose(ctx, z, dataclasses.replace(ctx.params, mismatch_damp=0.0),
             "no mismatch damping")
    for b in (0.02, 0.05, 0.1):
        diagnose(ctx, z, dataclasses.replace(ctx.params, partner_split=b),
                 f"partner_split {b}")

    # --- does any of it also predict better? --------------------------------
    print("\n2. Chosen on validation, then scored once on the test era.")
    best, bv = None, float("inf")
    for pa, md, ps in itertools.product((0.5, 0.6, 0.7, 0.8), (0.0, 0.5, 1.0),
                                        (0.0, 0.01, 0.02, 0.05, 0.1, 0.2)):
        kw = dict(partner_alpha=pa, mismatch_damp=md, partner_split=ps)
        _, pr = run_elo(ctx.matches, dataclasses.replace(fused, **kw),
                        predict_from=ctx.val, schools=ctx.schools,
                        leagues=ctx.leagues, speaks=z)
        v = cs.evaluate.metrics([q for q in pr
                                 if ctx.val <= q.match.date[:10] < ctx.test])["log_loss"]
        if v < bv:
            best, bv = kw, v
    print(f"   best partnership settings on validation: {best} ({bv:.5f})")

    variants = {}
    for label, kw in (("Elo (shipped)", {"speak_a": 0.0}),
                      ("+ speaks fusion", {}),
                      ("+ partner_split only", {"partner_split": 0.05}),
                      ("+ fitted partnership terms", best)):
        _, pr = run_elo(ctx.matches, dataclasses.replace(fused, **kw),
                        predict_from=ctx.test, schools=ctx.schools,
                        leagues=ctx.leagues, speaks=z)
        variants[label] = {p.match.match_id: p.expected for p in pr}
    cs.compare(ctx, variants, "Partnership attribution", baseline="Elo (shipped)")

    top_table(ctx, z, fused, best)

    print("\n4. Split-half reliability, which is where an attribution fix should")
    print("   show up even if prediction does not move.")
    import cs_reliab
    for label, kw in (("shipped", {"speak_a": 0.0}),
                      ("+ speaks fusion", {}),
                      ("+ fitted partnership terms", best)):
        p = dataclasses.replace(fused, **kw)
        vals = []
        for seed in range(2):
            A, B = cs_reliab.halves(ctx, seed)
            ra, fa, ga = cs_reliab.rate(ctx, A, p, z)
            rb, fb, gb = cs_reliab.rate(ctx, B, p, z)
            common = [q for q in ra if q in rb
                      and 1 <= min(ga.get(q, 0), gb.get(q, 0)) <= 9]
            use_a = fa if kw.get("speak_a") != 0.0 else ra
            use_b = fb if kw.get("speak_a") != 0.0 else rb
            vals.append(cs_reliab.spearman([use_a[q] for q in common],
                                           [use_b[q] for q in common]))
        print(f"   {label:<28} thin-record reliability {np.mean(vals):.3f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
