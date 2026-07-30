"""How hard should a thin record be discounted? Measure it, do not inherit it.

Section 6 of the brief asks the headline list to be ordered by the 5th percentile
of the peak-skill posterior, on the reasoning that a thin record has a wide
posterior and therefore cannot reach the top. The reasoning is right and the
specific statistic turns out to be doing something other than what it says.

Measured (tools/conformal_fit.py): the Laplace bound ``peak - 1.645*sd`` covers at
**99.6%** against a nominal 95%, because the Laplace posterior over-states
uncertainty by about 2x. Calibrating it conformally fixes the coverage - 94.6%,
and 93.8-95.8% in every bucket - and makes the RANKING worse: split-half spearman
over the frozen elite falls from 0.245 to 0.152, top-25 overlap from 36% to 24%.

That is not a contradiction, it is two different objectives:

* An honest interval is what you show a person. Its job is to mean what it says.
* A robust ranking statistic's job is to keep noise out of the top. The Laplace
  bound happens to do that well because its excess width is largest exactly where
  the posterior is widest - it over-penalises thin records, which is a defect as
  a confidence statement and a feature as a discount.

So the two are separated. The conformal interval ships as the displayed band. The
ranking penalty is fitted here, on the metric it is actually for, and reported as
what it is. PAGE-API.md already insists on exactly this distinction for the
existing column: "Label it 'discounted for record length' if you show it at all,
never 'lower bound' and never with a % confidence."

Two penalty shapes are swept:

* ``flat``      peak - lam * sd            - one multiplier for everybody
* ``mondrian``  peak + lam * q(bucket) * sd - the conformal per-bucket shape,
                                              scaled; tests whether the shape the
                                              coverage work found is the right
                                              shape for ranking too

Why rank reliability is NOT the selection criterion
---------------------------------------------------
The first version of this sweep selected lambda by split-half rank reliability and
found it rising monotonically to the end of the grid - spearman 0.126 at lambda=0
up to 0.882 at lambda=10. That is the metric being gamed rather than optimised.

As lambda grows the ranking statistic is dominated by ``-sd``, and ``sd`` is
essentially a function of how many rounds a debater has. Round count is almost
perfectly reproducible across two halves of the same record - someone with 240
rounds has about 120 in each half - so split-half agreement goes up while the
ranking stops being about skill at all and becomes a ranking by attendance. It is
the same failure SUMMARY.md section 5 records for POS_W, and the brief warns about
in the same words.

So lambda is selected on an **outcome-anchored** criterion instead: order debaters
by the statistic, then ask how well that order predicts HELD-OUT elite-vs-elite
results. Attendance cannot fake that - showing up more does not make you beat the
people you meet. Rank reliability and the correlation with round count are
reported next to it as diagnostics, so the gaming is visible rather than
rewarded.

Run: python3 tools/lcb_sweep.py
"""
from __future__ import annotations

import json
import random

from _paths import DATA, REPORTS, connect, params

from npdl_elo import conformal, elite, evaluate, rankmodel
from npdl_elo.ratings import load_matches, run_elo
from npdl_elo.whr import WHRParams

SEED = 20260729
GAUSS = 1.6448536269514722
LAMBDAS = (0.0, 0.5, 1.0, 1.645, 2.5, 3.5, 5.0, 7.0, 10.0)
# Two independent half-splits, so a lambda that happens to suit one particular
# partition of the record cannot win on that alone.
SPLIT_SEEDS = (SEED + 1, SEED + 2)


def chosen_whr() -> dict:
    for name in ("whr_rank_search2.json", "whr_rank_search.json"):
        path = REPORTS / name
        if not path.exists():
            continue
        res = json.load(open(path))["results"]
        ok = [r for r in res if r.get("converged") and not r.get("diverged_players")]
        if ok:
            ok.sort(key=lambda r: r["holdout_ballot_ll"])
            return ok[0]["params"]
    return dict(w2=3e-4, side_adv=0.0, virtual_games=0.5, prior_var=2.0)


def main() -> None:
    conn = connect()
    matches = load_matches(conn)
    whr_kw = chosen_whr()
    cal = conformal.load(DATA / "conformal_peak.json")
    ew = elite.load(DATA / "elite_weights.json")
    p_elo = params()
    ctx = evaluate.engine_context(conn)
    print(f"{len(matches):,} matches | WHR {whr_kw}")

    # Fit each half once; every lambda is then a cheap re-ranking of the same
    # fitted careers, so the comparison is exactly paired. The rounds held out of
    # each half are kept so the same fit can be scored on outcomes it never saw.
    halves = []
    elo_maps = []
    held_rounds = []
    for s in SPLIT_SEEDS:
        rng = random.Random(s)
        idx = list(range(len(matches)))
        rng.shuffle(idx)
        h = len(idx) // 2
        parts = (set(idx[:h]), set(idx[h:]))
        pair, epair = [], []
        for part in parts:
            sub = [m for i, m in enumerate(matches) if i in part]
            rm = rankmodel.fit(sub, WHRParams(**whr_kw, iterations=400,
                                              tolerance=1e-5))
            pair.append(rm.careers)
            st, _ = run_elo(sub, p_elo, **ctx)
            epair.append({p: st.display(p) for p in st.rating})
        halves.append(pair)
        elo_maps.append(epair)
        # Half 0's fit is scored on half 1's rounds and vice versa.
        held_rounds.append([[m for i, m in enumerate(matches) if i in parts[1]],
                            [m for i, m in enumerate(matches) if i in parts[0]]])

    def held_out_auc(fn) -> dict:
        """AUC of a ranking rule on held-out rounds it never saw.

        Every debater is placed at their ranking statistic and the round is
        forecast from the two teams' means. This asks the only question a
        leaderboard's order actually claims to answer - if it says A above B, does
        A beat B - and no amount of attendance can improve it.
        """
        ee = {"correct": 0, "n": 0, "pos": [], "neg": []}
        allr = {"correct": 0, "n": 0}
        for split_i, pair in enumerate(halves):
            for half_i, careers in enumerate(pair):
                stat = {p: fn(c) for p, c in careers.items()}
                for m in held_rounds[split_i][half_i]:
                    if m.gov_score == 0.5:
                        continue
                    if any(p not in stat for p in m.gov + m.opp):
                        continue
                    g = sum(stat[p] for p in m.gov) / len(m.gov)
                    o = sum(stat[p] for p in m.opp) / len(m.opp)
                    hit = (g > o) == (m.gov_score > 0.5)
                    allr["n"] += 1
                    allr["correct"] += hit
                    egov = max((ew.eliteness.get(p, 0.0) for p in m.gov), default=0.0)
                    eopp = max((ew.eliteness.get(p, 0.0) for p in m.opp), default=0.0)
                    if egov >= 0.5 and eopp >= 0.5:
                        ee["n"] += 1
                        ee["correct"] += hit
                        (ee["pos"] if m.gov_score > 0.5 else ee["neg"]).append(g - o)
        return {
            "ee_n": ee["n"],
            "ee_acc": ee["correct"] / ee["n"] if ee["n"] else float("nan"),
            "ee_auc": _auc(ee["pos"], ee["neg"]),
            "all_n": allr["n"],
            "all_acc": allr["correct"] / allr["n"] if allr["n"] else float("nan"),
        }

    def rounds_corr(fn) -> float:
        """Spearman between the ranking statistic and round count.

        The gameability diagnostic: a statistic that is really ranking attendance
        shows up here, however well it scores on self-agreement.
        """
        xs, ys = [], []
        for pair in halves:
            for careers in pair:
                for c in careers.values():
                    xs.append(fn(c))
                    ys.append(c.rounds)
        return _spearman(xs, ys)

    def reliability(fn) -> dict:
        """Mean reliability of a ranking rule across both independent splits."""
        out = []
        for pair in halves:
            maps = [{p: fn(c) for p, c in careers.items()} for careers in pair]
            out.append(elite.rank_reliability(maps[0], maps[1], ew))
        return {
            "spearman": sum(r["spearman"] for r in out) / len(out),
            "top25": sum(r["top25_overlap"] for r in out) / len(out),
            "top100": sum(r["top100_overlap"] for r in out) / len(out),
        }

    elo_rel = []
    for epair in elo_maps:
        elo_rel.append(elite.rank_reliability(epair[0], epair[1], ew))
    print(f"\n  reference: Elo as published    spearman "
          f"{sum(r['spearman'] for r in elo_rel)/2:+.4f}  "
          f"top25 {sum(r['top25_overlap'] for r in elo_rel)/2*100:.0f}%  "
          f"top100 {sum(r['top100_overlap'] for r in elo_rel)/2*100:.0f}%")

    print(f"\n  SELECTION criterion is held-out elite-vs-elite AUC (rightmost "
          f"columns are diagnostics, not targets)")
    print(f"  {'shape':<10}{'lambda':>7}{'e-v-e AUC':>11}{'e-v-e acc':>11}"
          f"{'all acc':>9}  | {'spearman':>9}{'top100':>8}{'corr(rounds)':>14}")
    print("  " + "-" * 92)
    rows = []
    for shape in ("flat", "mondrian"):
        for lam in LAMBDAS:
            if shape == "flat":
                fn = (lambda lam: lambda c: c.peak - lam * c.peak_sd)(lam)
            else:
                fn = (lambda lam: lambda c: c.peak + lam * cal.q_for(c.rounds)
                      * c.peak_sd)(lam)
            rel = reliability(fn)
            out = held_out_auc(fn)
            rc = rounds_corr(fn)
            rows.append({"shape": shape, "lambda": lam, **rel, **out,
                         "corr_rounds": rc})
            print(f"  {shape:<10}{lam:>7.3f}{out['ee_auc']:>11.4f}"
                  f"{out['ee_acc']*100:>10.2f}%{out['all_acc']*100:>8.2f}%"
                  f"  | {rel['spearman']:>9.4f}{rel['top100']*100:>7.0f}%"
                  f"{rc:>14.3f}")

    best = max(rows, key=lambda r: r["ee_auc"])
    print(f"\n  chosen by held-out elite-vs-elite AUC: {best['shape']} "
          f"lambda={best['lambda']}")
    print(f"    AUC {best['ee_auc']:.4f} over {best['ee_n']:,} elite-vs-elite rounds; "
          f"corr with round count {best['corr_rounds']:+.3f}")
    gamed = max(rows, key=lambda r: r["spearman"])
    print(f"  for contrast, best by rank reliability: {gamed['shape']} "
          f"lambda={gamed['lambda']} (spearman {gamed['spearman']:+.4f}) - but its "
          f"AUC is {gamed['ee_auc']:.4f} and it correlates {gamed['corr_rounds']:+.3f} "
          f"with round count, i.e. it is ranking attendance")

    REPORTS.mkdir(exist_ok=True)
    dest = REPORTS / "lcb_sweep.json"
    json.dump({"whr_params": whr_kw, "split_seeds": list(SPLIT_SEEDS),
               "selection_criterion": "held-out elite-vs-elite AUC",
               "elo_reference": {
                   "spearman": sum(r["spearman"] for r in elo_rel) / 2,
                   "top25": sum(r["top25_overlap"] for r in elo_rel) / 2,
                   "top100": sum(r["top100_overlap"] for r in elo_rel) / 2},
               "rows": rows, "chosen": best, "best_reliability_for_contrast": gamed},
              open(dest, "w"), indent=1)
    print(f"\nwrote {dest}")


def _auc(pos: list[float], neg: list[float]) -> float:
    if not pos or not neg:
        return float("nan")
    order = sorted([(v, 1) for v in pos] + [(v, 0) for v in neg])
    rank_sum = 0.0
    i = 0
    while i < len(order):
        j = i
        while j < len(order) and order[j][0] == order[i][0]:
            j += 1
        avg = (i + j + 1) / 2.0
        rank_sum += sum(avg for k in range(i, j) if order[k][1] == 1)
        i = j
    return (rank_sum - len(pos) * (len(pos) + 1) / 2.0) / (len(pos) * len(neg))


def _spearman(xs, ys) -> float:
    def rank(v):
        order = sorted(range(len(v)), key=lambda i: v[i])
        out = [0.0] * len(v)
        i = 0
        while i < len(order):
            j = i
            while j < len(order) and v[order[j]] == v[order[i]]:
                j += 1
            avg = (i + j - 1) / 2.0
            for k in range(i, j):
                out[order[k]] = avg
            i = j
        return out

    rx, ry = rank(xs), rank(ys)
    n = len(xs)
    mx, my = sum(rx) / n, sum(ry) / n
    num = sum((a - mx) * (b - my) for a, b in zip(rx, ry))
    den = (sum((a - mx) ** 2 for a in rx) * sum((b - my) ** 2 for b in ry)) ** 0.5
    return num / den if den else float("nan")


if __name__ == "__main__":
    main()
