"""The human gate: current top 100 against a candidate one, with reasons.

"Makes more sense" is a human judgement and no metric substitutes for it, so this
exists to be read rather than to produce a score. For every large move it tries to
say WHY the model moved someone, from the quantities that actually drove it:
record length, posterior width, when the peak fell, how much of their schedule was
inside one region, and whether the online rating was still climbing when their
career ended.

Usage:
  python3 tools/top100_diff.py                 # peak posterior, no penalty
  python3 tools/top100_diff.py --lam 1.645     # conformal Mondrian bound
  python3 tools/top100_diff.py --lam 1.645 --shape flat
  python3 tools/top100_diff.py --csv reports/diff.csv
"""
from __future__ import annotations

import argparse
import csv
import json

from _paths import DATA, REPORTS, connect, params

from npdl_elo import conformal, elite, evaluate, rankmodel
from npdl_elo.ratings import load_matches, run_elo
from npdl_elo.whr import WHRParams

GAUSS = 1.6448536269514722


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


def region_share(conn, matches):
    """person_id -> (home region, share of their rounds against their own region).

    A debater whose whole record sits inside one regional pool has a rating set
    almost entirely by that pool's internal scale, which the README already flags
    as a live caveat. It is the first thing to check on an unexplained move.
    """
    from linkage import region_of_debater
    region = region_of_debater(conn)
    same = {}
    tot = {}
    for m in matches:
        gr = {region.get(p, "") for p in m.gov} - {""}
        orr = {region.get(p, "") for p in m.opp} - {""}
        for side, other in ((m.gov, orr), (m.opp, gr)):
            for pid in side:
                mine = region.get(pid, "")
                if not mine:
                    continue
                tot[pid] = tot.get(pid, 0) + 1
                if other and other <= {mine}:
                    same[pid] = same.get(pid, 0) + 1
    return region, {p: same.get(p, 0) / n for p, n in tot.items() if n}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--lam", type=float, default=0.0,
                    help="penalty multiplier on the posterior width")
    ap.add_argument("--shape", choices=("mondrian", "flat"), default="mondrian")
    ap.add_argument("--top", type=int, default=100)
    ap.add_argument("--csv", default=None)
    args = ap.parse_args()

    conn = connect()
    matches = load_matches(conn)
    ctx = evaluate.engine_context(conn)
    p_elo = params()
    ew = elite.load(DATA / "elite_weights.json")
    cal = conformal.load(DATA / "conformal_peak.json")
    whr_kw = chosen_whr()

    names = {r["person_id"]: r["name"] for r in
             conn.execute("SELECT person_id, name FROM debater_ratings")}
    rounds_db = {r["person_id"]: r["rounds"] for r in
                 conn.execute("SELECT person_id, rounds FROM debater_ratings")}

    # --- the current list: the shipped online rating, as published -----------
    state, _ = run_elo(matches, p_elo, **ctx)
    old = {pid: state.display(pid) for pid in state.rating}
    old_peak = dict(state.peak)
    old_order = sorted(old, key=lambda p: -old[p])
    old_rank = {p: i for i, p in enumerate(old_order, 1)}

    # --- the candidate list: batch peak posterior, optionally discounted -----
    rm = rankmodel.fit(matches, WHRParams(**whr_kw, iterations=400, tolerance=1e-5))

    def stat(c):
        if args.lam == 0.0:
            return c.peak
        if args.shape == "flat":
            return c.peak - args.lam * c.peak_sd
        return c.peak + args.lam * cal.q_for(c.rounds) * c.peak_sd

    new = {p: stat(c) for p, c in rm.careers.items()}
    new_order = sorted(new, key=lambda p: -new[p])
    new_rank = {p: i for i, p in enumerate(new_order, 1)}

    region, own_share = region_share(conn, matches)

    def reason(pid) -> str:
        c = rm.careers.get(pid)
        if not c:
            return "not in the batch fit"
        bits = []
        n = c.rounds
        if n < 12:
            bits.append(f"thin record ({n} rounds)")
        elif n > 150:
            bits.append(f"long record ({n} rounds)")
        if c.peak_sd > 120:
            bits.append(f"wide posterior (+/-{c.peak_sd:.0f})")
        elif c.peak_sd < 55:
            bits.append(f"tight posterior (+/-{c.peak_sd:.0f})")
        op = old_peak.get(pid)
        if op:
            gap = c.peak - op
            if gap > 60:
                bits.append(f"batch puts the peak {gap:+.0f} above online's")
            elif gap < -60:
                bits.append(f"batch puts the peak {gap:+.0f} below online's")
        sh = own_share.get(pid)
        if sh is not None and sh > 0.85:
            bits.append(f"{sh*100:.0f}% of rounds inside {region.get(pid,'?')}")
        # A retrospective fit can move an early-career round's value once the
        # opponent's true level is known; that is the mechanism most likely to
        # explain a rise that nothing else accounts for.
        if not bits:
            bits.append("re-weighted by opponents' later-known strength")
        return "; ".join(bits)

    rows = []
    for pid in new_order[:args.top]:
        rows.append({
            "new_rank": new_rank[pid],
            "old_rank": old_rank.get(pid),
            "move": (old_rank.get(pid) - new_rank[pid]) if old_rank.get(pid) else None,
            "name": names.get(pid, f"#{pid}"),
            "person_id": pid,
            "new_stat": new[pid],
            "peak": rm.careers[pid].peak,
            "peak_sd": rm.careers[pid].peak_sd,
            "peak_date": rm.careers[pid].peak_date,
            "old_elo": old.get(pid),
            "rounds": rm.careers[pid].rounds,
            "db_rounds": rounds_db.get(pid),
            "eliteness": ew.eliteness.get(pid, 0.0),
            "reason": reason(pid),
        })

    label = (f"batch peak posterior, {args.shape} penalty lambda={args.lam}"
             if args.lam else "batch peak posterior, no penalty")
    print(f"TOP {args.top}: shipped online Elo  ->  {label}")
    print(f"WHR {whr_kw}\n")
    print(f"  {'new':>4}{'old':>6}{'move':>7}  {'name':<34}{'stat':>7}{'peak':>7}"
          f"{'+/-':>5}{'rnds':>6}  reason")
    print("  " + "-" * 128)
    for r in rows:
        mv = "new" if r["old_rank"] is None else f"{r['move']:+d}"
        old_r = "-" if r["old_rank"] is None else str(r["old_rank"])
        print(f"  {r['new_rank']:>4}{old_r:>6}{mv:>7}  {r['name'][:33]:<34}"
              f"{r['new_stat']:>7.0f}{r['peak']:>7.0f}{r['peak_sd']:>5.0f}"
              f"{r['rounds']:>6}  {r['reason'][:60]}")

    # --- summary of the churn ----------------------------------------------
    old_top = set(old_order[:args.top])
    new_top = set(new_order[:args.top])
    print(f"\n  {len(old_top & new_top)} of {args.top} survive; "
          f"{len(new_top - old_top)} enter, {len(old_top - new_top)} leave")
    thin = [r for r in rows if r["rounds"] < 12]
    print(f"  sub-12-round records in the new top {args.top}: {len(thin)}"
          + (f"  ({', '.join(r['name'].split(' (')[0] for r in thin[:6])})" if thin else ""))
    moves = [r for r in rows if r["move"] is not None]
    if moves:
        big = sorted(moves, key=lambda r: -abs(r["move"]))[:10]
        print(f"\n  largest moves among survivors")
        for r in big:
            print(f"    {r['name'].split(' (')[0][:28]:<30}{r['old_rank']:>5} -> "
                  f"{r['new_rank']:<5} ({r['move']:+d})  {r['reason'][:58]}")

    print(f"\n  LEAVING the top {args.top}")
    for pid in old_order[:args.top]:
        if pid in new_top:
            continue
        nr = new_rank.get(pid)
        c = rm.careers.get(pid)
        print(f"    {names.get(pid,'?').split(' (')[0][:28]:<30}{old_rank[pid]:>5} -> "
              f"{nr if nr else '-':<6}"
              + (f"peak {c.peak:.0f} +/-{c.peak_sd:.0f}, {c.rounds} rounds" if c else ""))

    if args.csv:
        with open(args.csv, "w", newline="") as fh:
            w = csv.DictWriter(fh, fieldnames=list(rows[0]))
            w.writeheader()
            w.writerows(rows)
        print(f"\nwrote {args.csv}")

    REPORTS.mkdir(exist_ok=True)
    tag = f"lam{args.lam:g}_{args.shape}" if args.lam else "raw"
    dest = REPORTS / f"top100_diff_{tag}.json"
    json.dump({"label": label, "whr_params": whr_kw, "rows": rows,
               "survivors": len(old_top & new_top),
               "entering": sorted(names.get(p, str(p)) for p in new_top - old_top),
               "leaving": sorted(names.get(p, str(p)) for p in old_top - new_top)},
              open(dest, "w"), indent=1)
    print(f"wrote {dest}")


if __name__ == "__main__":
    main()
