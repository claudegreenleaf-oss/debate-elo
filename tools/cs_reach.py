"""Is a rating built against weak opposition actually inflated, or just unusual?

cs_sched.py showed Clara Waldron and Lucy Bernardo rated ~1900 on a schedule
whose strongest opponent ever is 1856, with 15% of rounds against the top 200
where the rest of the top 40 run 30-40%. That is a striking profile, but it is
not by itself evidence of an error: a genuinely strong pair stuck in a weak
region would look exactly the same.

The test that separates the two is what happens when they finally meet the
circuit. If a weak-schedule rating is inflated, then whenever a team with a
weak strength-of-schedule plays a team with a strong one, the weak-schedule
team should lose MORE than their rating says. If they hold their own, the
rating was right and only the optics were odd.

Nothing here uses the rating to judge the rating. Strength of schedule is the
running mean of a debater's PRIOR opponents' ratings, so it is causal, and the
residual being regressed is the engine's own out-of-sample forecast error.

If the effect is real, sos_adj is the correction: the same shape as
home_league_adj, shifting a debater by how far their schedule sits from the
population's, tested band by band and on both eras before adoption.

    .venv/bin/python tools/cs_reach.py
"""
from __future__ import annotations

import argparse
import dataclasses
import json

import numpy as np

import coldstart as cs
from npdl_elo.ratings import BASE_RATING, load_speaks, run_elo


def collect(ctx, params, z):
    """Per-match forecast errors with each side's prior strength of schedule."""
    sos_sum: dict[int, float] = {}
    sos_n: dict[int, int] = {}
    rows = []

    def hook(m, gr, orr, state, lg):
        def sos(pids):
            vals = [sos_sum[p] / sos_n[p] for p in pids if sos_n.get(p, 0) >= 5]
            return float(np.mean(vals)) if vals else None
        rows.append((m, sos(m.gov), sos(m.opp),
                     min(state.games.get(p, 0) for p in m.gov + m.opp),
                     float(np.mean([state.get(p) for p in m.gov])),
                     float(np.mean([state.get(p) for p in m.opp]))))
        # Record who each side just faced, at the ratings they carried.
        gmean = float(np.mean([state.get(p) for p in m.gov]))
        omean = float(np.mean([state.get(p) for p in m.opp]))
        for p in m.gov:
            sos_sum[p] = sos_sum.get(p, 0.0) + omean
            sos_n[p] = sos_n.get(p, 0) + 1
        for p in m.opp:
            sos_sum[p] = sos_sum.get(p, 0.0) + gmean
            sos_n[p] = sos_n.get(p, 0) + 1

    _, preds = run_elo(ctx.matches, params, predict_from=ctx.val,
                       schools=ctx.schools, leagues=ctx.leagues, speaks=z,
                       on_predict=hook)
    exp = {p.match.match_id: p.expected for p in preds}
    out = []
    for m, sg, so, seen, rg, ro in rows:
        e = exp.get(m.match_id)
        if e is None or sg is None or so is None:
            continue
        out.append((m, e, m.gov_score, sg - so, seen, rg - ro))
    return out, sos_sum, sos_n


def main():
    ap = argparse.ArgumentParser()
    args = ap.parse_args()
    ctx = cs.Ctx()
    z = load_speaks(ctx.conn)
    sp = json.load(open(f"{cs.DATA}/speak_params.json"))
    params = dataclasses.replace(ctx.params, partner_split=0.05, **sp)

    rows, sos_sum, sos_n = collect(ctx, params, z)
    print(f"{len(rows):,} forecasts with a strength-of-schedule on both sides")

    d = np.array([r[3] for r in rows])          # SOS(gov) - SOS(opp)
    resid = np.array([r[2] - r[1] for r in rows])  # actual - expected
    keep = np.abs(d) > 1e-9
    d, resid = d[keep], resid[keep]

    print("\n1. Do teams with the tougher schedule beat their own forecast?")
    print("   residual = actual - expected; positive slope means the engine")
    print("   UNDER-rates the team that has played harder opposition, i.e. a")
    print("   soft schedule inflates a rating.\n")
    # Rating difference has to be controlled for, or this measures nothing:
    # stronger teams play tougher schedules, so any misfit in how the engine
    # handles a rating gap would masquerade as a schedule effect.
    rd = np.array([r[5] for r in rows])[keep]
    A = np.vstack([d / 100.0, rd / 100.0, np.ones_like(d)]).T
    coef, *_ = np.linalg.lstsq(A, resid, rcond=None)
    pred = A @ coef
    dof = len(d) - A.shape[1]
    s2 = float(np.sum((resid - pred) ** 2) / dof)
    cov = s2 * np.linalg.inv(A.T @ A)
    se = float(np.sqrt(cov[0, 0]))
    print(f"   slope {coef[0]:+.4f} win-probability per 100 points of schedule "
          f"difference,\n   CONTROLLING for rating difference "
          f"(se {se:.4f}, t = {coef[0]/se:+.2f}, n = {len(d):,})")
    print(f"   [rating-difference coefficient {coef[1]:+.4f}; near zero means the "
          f"engine\n    already handles a plain rating gap correctly]")

    # Quintiles are the sanity check on the line: a real effect should be
    # monotone, not a slope dragged around by the tails.
    print("\n   by quintile of schedule difference:")
    order = np.argsort(d)
    for i in range(5):
        sl = order[i * len(d) // 5:(i + 1) * len(d) // 5]
        print(f"     {np.mean(d[sl]):>+8.0f} pts   mean residual "
              f"{np.mean(resid[sl]):>+.4f}   n={len(sl):,}")

    # --- the correction ------------------------------------------------------
    sos = {p: sos_sum[p] / sos_n[p] for p in sos_n if sos_n[p] >= 5}
    st, _ = run_elo(ctx.matches, params, schools=ctx.schools, leagues=ctx.leagues,
                    speaks=z)

    # The baseline that matters is not the population mean - it is what a
    # debater of THIS rating normally faces. Everyone near the top plays a
    # tougher schedule than the field; the question is whether a given debater
    # plays a tough one FOR THEIR RATING.
    common = [p for p in sos if p in st.rating]
    R = np.array([st.display(p) for p in common])
    S = np.array([sos[p] for p in common])
    B = np.vstack([R / 100.0, np.ones_like(R)]).T
    sc, *_ = np.linalg.lstsq(B, S, rcond=None)
    expect = lambda r: sc[0] * r / 100.0 + sc[1]
    print(f"\n2. Expected schedule for a given rating: "
          f"{sc[0]:.1f} points of opposition per 100 of rating "
          f"(population mean {np.mean(S):.0f})")
    print("   The correction below is driven by the RESIDUAL - how weak a")
    print("   debater's schedule is relative to others rated like them.")

    names = {r["person_id"]: r["display_name"]
             for r in ctx.conn.execute("SELECT person_id, display_name FROM debaters")}
    watch = [p for p in common if any(w in (names.get(p) or "")
                                      for w in ("Clara Waldron", "Lucy Bernardo",
                                                "Lucy O'Neill", "Kavish Kondap",
                                                "Ethan Park", "Austin Gordon",
                                                "Siddharth Chatterjee"))]
    print(f"\n   {'debater':<34}{'elo':>7}{'schedule':>10}{'expected':>10}"
          f"{'residual':>10}{'correction':>12}")
    for p in sorted(watch, key=lambda q: -st.display(q)):
        e = expect(st.display(p))
        r = sos[p] - e
        print(f"   {names[p][:33]:<34}{st.display(p):>7.0f}{sos[p]:>10.0f}"
              f"{e:>10.0f}{r:>+10.0f}{coef[0]*r/100*400:>+12.0f}")
    resid_all = S - expect(R)
    print(f"\n   residual spread across {len(common):,} debaters: "
          f"sd {np.std(resid_all):.0f} points of schedule, so the correction "
          f"spans\n   roughly +/-{abs(coef[0])*400*np.std(resid_all)/100:.0f} "
          f"rating points at one standard deviation.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
