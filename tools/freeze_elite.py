"""Freeze the elite weighting, once, and report the shape's sensitivity.

Writes ``data/elite_weights.json``. Run this ONCE and do not re-run it per
variant: the whole point is that every variant in the ablation ladder is scored
against an identical weighting, so that a delta is attributable to the variant
rather than to the arbiter having moved underneath it.

The sensitivity table exists because the shape is a judgement call and a
judgement call that changes the conclusions is not one you get to make quietly.
If a rung's verdict flips between the shapes below, that rung has not earned its
place regardless of what the headline number says.

Run: python3 tools/freeze_elite.py
"""
from __future__ import annotations

import json

from _paths import DATA, REPORTS, connect, params

from npdl_elo import elite, evaluate
from npdl_elo.ratings import load_matches, run_elo


def main() -> None:
    conn = connect()
    matches = load_matches(conn)
    ctx = evaluate.engine_context(conn)
    p = params()
    val_start, test_start = evaluate.split_eras(matches)

    train = [m for m in matches if m.date[:10] < val_start]
    print(f"{len(matches):,} rated matches; train era is the "
          f"{len(train):,} before {val_start}")

    # Train-era rounds ONLY. Everything after val_start is invisible to the
    # weighting, so a variant cannot be judged on a weighting that already knows
    # how the era it is being scored on turned out.
    state, _ = run_elo(train, p, **ctx)
    ew = elite.build(matches, state)

    m = ew.meta
    print(f"\nfrozen weighting")
    print(f"  ramp centred on train-era rank {m['elite_rank']} = "
          f"{m['reference_rating']:.1f} rating points")
    print(f"  softness {m['softness']:.0f}, amplitude {m['amplitude']:.0f}, "
          f"min train rounds {m['min_train_rounds']}")
    print(f"  {m['eligible_debaters']:,} of {m['train_era_debaters']:,} train-era "
          f"debaters clear the round gate")
    print(f"  MAX  shape: {m['rounds_weight_ge_10']:,} of {m['matches']:,} rounds "
          f"carry weight >= 10; effective n {m['effective_n']:,.0f}")
    print(f"  BOTH shape: {m['both_rounds_weight_ge_10']:,} of {m['matches']:,} "
          f"rounds carry weight >= 10; effective n {m['both_effective_n']:,.0f}")

    # --- what the ramp does at each rank, so it can be read rather than trusted
    ranked = sorted(ew.eliteness.items(), key=lambda kv: -kv[1])
    print(f"\n  {'rank':>6}{'eliteness':>11}{'round weight':>14}")
    for k in (1, 10, 25, 50, 100, 150, 200, 300, 400, 600, 1000, 2000):
        if k <= len(ranked):
            e = ranked[k - 1][1]
            print(f"  {k:>6}{e:>11.4f}{1 + m['amplitude'] * e:>14.1f}")

    # --- sensitivity ---------------------------------------------------------
    # Three axes: how wide the ramp is, how steep it is, and whether a round's
    # weight follows its MOST elite participant or both sides at once.
    # Rank correlation is DEGENERATE for the softness/amplitude/gate rows: those
    # are monotone reshapes of one eliteness ordering, so spearman is 1.0000 by
    # construction and says nothing. What actually differs between them is how
    # concentrated the weight mass is, so that is reported too - `top1% share`
    # is the fraction of all weight sitting on the heaviest 1% of rounds. Only
    # the min-rounds rows and the both-sides shape change the ordering at all,
    # and those are the rows where the spearman column earns its space.
    print("\nsensitivity of the weighting itself (no model involved)")
    print(f"  {'shape':<28}{'eff. n':>10}{'w>=10':>9}{'top1% share':>13}"
          f"{'spearman':>10}")
    base_w = ew.round_weight
    order_base = sorted(base_w, key=lambda k: -base_w[k])
    rank_base = {k: i for i, k in enumerate(order_base)}
    rows = []
    for label, kwargs in (
            ("shipped (s=60, A=99, max)", {}),
            ("narrow ramp (s=40)", {"softness": 40.0}),
            ("wide ramp (s=90)", {"softness": 90.0}),
            ("gentler (A=19)", {"amplitude": 19.0}),
            ("steeper (A=399)", {"amplitude": 399.0}),
            ("elite gate at rank 25", {"elite_rank": 25}),
            ("elite gate at rank 300", {"elite_rank": 300}),
            ("min 5 train rounds", {"min_rounds": 5}),
            ("min 20 train rounds", {"min_rounds": 20}),
    ):
        alt = elite.build(matches, state, **kwargs)
        rho = _spearman_weights(base_w, alt.round_weight, rank_base)
        n_eff = alt.meta["effective_n"]
        share = _top_share(alt.round_weight)
        rows.append({"shape": label, "effective_n": n_eff,
                     "rounds_ge_10": alt.meta["rounds_weight_ge_10"],
                     "top1pct_weight_share": share,
                     "spearman_vs_shipped": rho, **kwargs})
        print(f"  {label:<28}{n_eff:>10,.0f}{alt.meta['rounds_weight_ge_10']:>9,}"
              f"{share*100:>12.1f}%{rho:>10.4f}")

    # The both-sides shape now ships as a second frozen surface rather than a
    # sensitivity row, because rung 0 showed the MAX surface cannot see ordering:
    # its loss came in at 0.6095 against 0.6318 unweighted on the same rounds,
    # i.e. it is dominated by lopsided elite-vs-field rounds. It is still listed
    # here so its weight mass sits beside the alternatives.
    both = ew.round_weight_both
    tot = sum(both.values())
    n_eff = tot * tot / sum(w * w for w in both.values())
    rho = _spearman_weights(base_w, both, rank_base)
    print(f"  {'both sides elite (min)':<28}{n_eff:>10,.0f}"
          f"{sum(1 for w in both.values() if w >= 10):>9,}"
          f"{_top_share(both)*100:>12.1f}%{rho:>10.4f}")
    rows.append({"shape": "both sides elite (min)", "effective_n": n_eff,
                 "top1pct_weight_share": _top_share(both),
                 "spearman_vs_shipped": rho})

    elite.save(ew, DATA / "elite_weights.json")
    print(f"\nwrote {DATA / 'elite_weights.json'}")

    # The elite set itself, named, for the comparison against the NPDL's own
    # published rankings.
    names = {r["person_id"]: r["name"] for r in
             conn.execute("SELECT person_id, name FROM debater_ratings")}
    top = []
    for i, (pid, e) in enumerate(ranked[:150], 1):
        top.append({"rank": i, "person_id": pid, "name": names.get(pid, f"#{pid}"),
                    "eliteness": round(e, 4),
                    "train_rating": round(state.display(pid), 1),
                    "train_rounds": state.games.get(pid, 0)})
    REPORTS.mkdir(exist_ok=True)
    json.dump({"meta": m, "sensitivity": rows, "top150": top},
              open(REPORTS / "elite_frozen.json", "w"), indent=1)
    print(f"wrote {REPORTS / 'elite_frozen.json'}")

    print("\nfrozen elite top 25 (train era only)")
    for r in top[:25]:
        print(f"  {r['rank']:>3}  {r['name'][:44]:<44}{r['train_rating']:>8.1f}"
              f"{r['train_rounds']:>6} rounds")


def _top_share(w: dict, frac: float = 0.01) -> float:
    """Share of all weight sitting on the heaviest ``frac`` of rounds.

    This is what separates the monotone reshapes from each other: they all rank
    rounds identically, and differ only in how much of the loss the heaviest
    rounds are allowed to account for.
    """
    vals = sorted(w.values(), reverse=True)
    k = max(1, int(len(vals) * frac))
    tot = sum(vals)
    return sum(vals[:k]) / tot if tot else 0.0


def _spearman_weights(a: dict, b: dict, rank_a: dict) -> float:
    """Rank correlation between two weightings over the matches they share."""
    shared = [k for k in a if k in b]
    order_b = sorted(shared, key=lambda k: -b[k])
    rb = {k: i for i, k in enumerate(order_b)}
    order_a = sorted(shared, key=lambda k: -a[k])
    ra = {k: i for i, k in enumerate(order_a)}
    n = len(shared)
    mean = (n - 1) / 2.0
    va = [ra[k] - mean for k in shared]
    vb = [rb[k] - mean for k in shared]
    num = sum(x * y for x, y in zip(va, vb))
    den = (sum(x * x for x in va) * sum(y * y for y in vb)) ** 0.5
    return num / den if den else float("nan")


if __name__ == "__main__":
    main()
