"""How densely are the eras and the regions actually linked to each other?

A rating puts everyone on one scale, but the scale is only transported between
two pools of debaters by rounds those pools actually played against each other.
Where that traffic is thin, the two pools are being compared on faith. This is a
test-equating question, and the quantity that matters is the number of
*independent linking observations* per pair of pools, not the size of the pools.

Two pool definitions are measured here, in this order:

*Eras* (seasons). The prompt this work came from quotes an era measurement, so
that one is reproduced first and unchanged, as an instrument check: if this file
cannot recover numbers that were already measured, nothing it says about regions
should be believed either.

*Regions* (the NPDL's own region codes, via the school directory). This has NOT
been measured before, and the README already flags it as a live caveat -
"regional circuits that rarely cross over will be calibrated against each other
more weakly than the numbers alone suggest". It is a prime suspect for the
top-100 complaint, because a debater whose whole record sits inside one region
has their rating set almost entirely by that region's internal scale.

A debater's region is their school's, from the NPDL directory - not the
tournament's location. That is the definition that matters for scale transport:
what links two regional pools is a round in which a debater from one faced a
debater from the other, wherever it was held.

Run: python3 tools/linkage.py
"""
from __future__ import annotations

import json
from collections import defaultdict

from _paths import DATA, REPORTS, connect


def region_of_debater(conn) -> dict[int, str]:
    """person_id -> NPDL region code, '' where the school is not in the directory."""
    from npdl_elo import enrich
    canon = enrich.canonical_schools(conn)
    out: dict[int, str] = {}
    for r in conn.execute(
            "SELECT person_id, school FROM debaters WHERE school IS NOT NULL"):
        rec = canon.get(r["school"])
        out[r["person_id"]] = rec["region"] if rec else ""
    return out


# --- eras --------------------------------------------------------------------

def era_linkage(matches) -> dict:
    """Season-to-season overlap, and the chain length across the whole record."""
    rounds_in: dict[int, dict[int, int]] = defaultdict(lambda: defaultdict(int))
    for m in matches:
        for pid in m.gov + m.opp:
            rounds_in[m.season][pid] += 1

    seasons = sorted(rounds_in)
    # Two ways of counting a shared debater. The unfiltered set is what a
    # jaccard should run on; the >=10-round set is the one that carries real
    # equating information, because a debater with three rounds in a season is
    # not a usable anchor for it.
    everyone = {s: set(rounds_in[s]) for s in seasons}
    anchors = {s: {p for p, n in rounds_in[s].items() if n >= 10} for s in seasons}

    pairs = []
    for i, a in enumerate(seasons):
        for b in seasons[i + 1:]:
            shared_all = len(everyone[a] & everyone[b])
            shared_anchor = len(anchors[a] & anchors[b])
            union = len(everyone[a] | everyone[b])
            smaller = min(len(everyone[a]), len(everyone[b]))
            pairs.append({
                "a": a, "b": b, "gap": b - a,
                "shared_all": shared_all,
                "shared_anchors": shared_anchor,
                # Both are reported because the prompt this work came from
                # quotes "jaccard 0.40-0.51" for consecutive seasons, and that
                # is the OVERLAP coefficient, not the jaccard - see main().
                "jaccard": shared_all / union if union else 0.0,
                "overlap": shared_all / smaller if smaller else 0.0,
            })

    consec = [p for p in pairs if p["gap"] == 1]
    return {
        "seasons": seasons,
        "field_size": {s: len(everyone[s]) for s in seasons},
        "anchor_field_size": {s: len(anchors[s]) for s in seasons},
        "pairs": pairs,
        "consecutive": {
            "shared_all": [min(p["shared_all"] for p in consec),
                           max(p["shared_all"] for p in consec)],
            "shared_anchors": [min(p["shared_anchors"] for p in consec),
                               max(p["shared_anchors"] for p in consec)],
            "jaccard": [min(p["jaccard"] for p in consec),
                        max(p["jaccard"] for p in consec)],
            "overlap": [min(p["overlap"] for p in consec),
                        max(p["overlap"] for p in consec)],
        },
        "endpoints": next(p for p in pairs
                          if p["a"] == seasons[0] and p["b"] == seasons[-1]),
        "hops": len(seasons) - 1,
    }


# --- regions -----------------------------------------------------------------

MIN_REGION_DEBATERS = 25   # below this a "region" is a handful of schools and
                           # its internal scale is not a thing worth equating


def region_linkage(matches, region: dict[int, str]) -> dict:
    """Cross-region round counts, and how many individuals carry each link."""
    # Region-level totals. A round counts toward a region once if anyone in it
    # is from that region - a round is one debate however many people are in it.
    people: dict[str, set[int]] = defaultdict(set)
    rounds_by_region: dict[str, int] = defaultdict(int)
    # (region_a, region_b) -> linking rounds, and the individuals who played them
    link_rounds: dict[tuple[str, str], int] = defaultdict(int)
    link_people: dict[tuple[str, str], dict[int, int]] = defaultdict(
        lambda: defaultdict(int))
    # A debater's own exposure to each foreign region, which is what decides
    # whether *their* rating is anchored outside their home pool.
    exposure: dict[int, dict[str, int]] = defaultdict(lambda: defaultdict(int))

    for m in matches:
        gr = {region.get(p, "") for p in m.gov} - {""}
        orr = {region.get(p, "") for p in m.opp} - {""}
        for r in gr | orr:
            rounds_by_region[r] += 1
        for pid in m.gov + m.opp:
            r = region.get(pid, "")
            if r:
                people[r].add(pid)
        # Every ordered (own region, opposing region) pair the round creates.
        for side, other in ((m.gov, orr), (m.opp, gr)):
            for pid in side:
                mine = region.get(pid, "")
                if not mine:
                    continue
                for far in other:
                    if far != mine:
                        exposure[pid][far] += 1
        for a in gr:
            for b in orr:
                if a == b:
                    continue
                key = (a, b) if a < b else (b, a)
                link_rounds[key] += 1
                for pid in m.gov + m.opp:
                    if region.get(pid, "") in key:
                        link_people[key][pid] += 1

    regions = sorted(r for r in people if len(people[r]) >= MIN_REGION_DEBATERS)
    small = sorted(r for r in people if len(people[r]) < MIN_REGION_DEBATERS)

    rows = []
    for r in regions:
        cross = sum(n for (a, b), n in link_rounds.items() if r in (a, b))
        # Individuals whose record is genuinely anchored outside their region.
        anchored = sum(1 for pid in people[r]
                       if sum(exposure[pid].values()) >= 10)
        rows.append({
            "region": r,
            "debaters": len(people[r]),
            "rounds": rounds_by_region[r],
            "cross_region_rounds": cross,
            "cross_share": cross / rounds_by_region[r] if rounds_by_region[r] else 0.0,
            "debaters_with_10plus_cross": anchored,
            "anchored_share": anchored / len(people[r]) if people[r] else 0.0,
        })

    pair_rows = []
    for i, a in enumerate(regions):
        for b in regions[i + 1:]:
            key = (a, b)
            n = link_rounds.get(key, 0)
            carriers = link_people.get(key, {})
            # An anchor is someone who played the other pool enough times for
            # their own rating to be pinned to both scales at once. One debater
            # with forty crossover rounds is a stronger link than forty
            # debaters with one each, because the forty each carry their own
            # unshared uncertainty.
            anchors = sum(1 for pid, c in carriers.items() if c >= 5)
            pair_rows.append({
                "a": a, "b": b, "rounds": n,
                "carriers": len(carriers), "anchors_5plus": anchors,
                "density": n / min(rounds_by_region[a], rounds_by_region[b])
                           if min(rounds_by_region[a], rounds_by_region[b]) else 0.0,
            })
    pair_rows.sort(key=lambda r: -r["rounds"])

    # How far apart are two regions in the linkage graph, keeping only edges
    # with enough traffic to carry a scale? Same question the era chain asks.
    for thresh in (1, 50, 200):
        adj = defaultdict(set)
        for r in pair_rows:
            if r["rounds"] >= thresh:
                adj[r["a"]].add(r["b"])
                adj[r["b"]].add(r["a"])
        pair_rows_thresh = _diameter(regions, adj)
        if thresh == 1:
            reach_any = pair_rows_thresh
        elif thresh == 50:
            reach_50 = pair_rows_thresh
        else:
            reach_200 = pair_rows_thresh

    return {
        "min_region_debaters": MIN_REGION_DEBATERS,
        "regions": rows,
        "excluded_small": {r: len(people[r]) for r in small},
        "unknown_region_debaters": sum(
            1 for m in matches for p in m.gov + m.opp if not region.get(p, "")) and
            len({p for m in matches for p in m.gov + m.opp if not region.get(p, "")}),
        "pairs": pair_rows,
        "graph": {"threshold_1": reach_any, "threshold_50": reach_50,
                  "threshold_200": reach_200},
    }


def _diameter(nodes, adj) -> dict:
    """Shortest-path stats over the linkage graph, and anything unreachable."""
    worst, unreachable, dists = 0, [], []
    for s in nodes:
        seen = {s: 0}
        queue = [s]
        while queue:
            cur = queue.pop(0)
            for nxt in adj.get(cur, ()):
                if nxt not in seen:
                    seen[nxt] = seen[cur] + 1
                    queue.append(nxt)
        for t in nodes:
            if t == s:
                continue
            if t not in seen:
                unreachable.append(sorted((s, t)))
            else:
                dists.append(seen[t])
                worst = max(worst, seen[t])
    uniq = sorted({tuple(u) for u in unreachable})
    return {
        "diameter": worst,
        "mean_hops": sum(dists) / len(dists) if dists else None,
        "direct_share": sum(1 for d in dists if d == 1) / len(dists) if dists else None,
        "unreachable_pairs": [list(u) for u in uniq],
    }


# --- report ------------------------------------------------------------------

def main() -> None:
    from npdl_elo.ratings import load_matches
    conn = connect()
    matches = load_matches(conn)
    region = region_of_debater(conn)

    era = era_linkage(matches)
    reg = region_linkage(matches, region)

    print(f"{len(matches):,} rated matches, seasons {era['seasons'][0]}-{era['seasons'][-1]}\n")

    print("ERA LINKAGE  (instrument check - these numbers were measured before)")
    s0, s1 = era["seasons"][0], era["seasons"][-1]
    print(f"  field size, all debaters:      {era['field_size'][s0]} -> "
          f"{era['field_size'][s1]}")
    print(f"  field size, >=10 rounds:       {era['anchor_field_size'][s0]} -> "
          f"{era['anchor_field_size'][s1]}")
    e = era["endpoints"]
    print(f"  {e['a']} vs {e['b']}: {e['shared_anchors']} debaters with >=10 rounds "
          f"in both ({e['shared_all']} shared at all)")
    c = era["consecutive"]
    print(f"  consecutive seasons: {c['shared_all'][0]}-{c['shared_all'][1]} shared, "
          f"jaccard {c['jaccard'][0]:.2f}-{c['jaccard'][1]:.2f}, "
          f"overlap {c['overlap'][0]:.2f}-{c['overlap'][1]:.2f}")
    print(f"  chain {s0} -> {s1}: {era['hops']} hops\n")

    print("REGIONAL CROSS-OVER DENSITY  (new)")
    print(f"  {'region':<8}{'debaters':>9}{'rounds':>9}{'cross':>8}{'cross%':>8}"
          f"{'anchored':>10}{'anch%':>7}")
    print("  " + "-" * 59)
    for r in reg["regions"]:
        print(f"  {r['region']:<8}{r['debaters']:>9,}{r['rounds']:>9,}"
              f"{r['cross_region_rounds']:>8,}{r['cross_share']*100:>7.1f}%"
              f"{r['debaters_with_10plus_cross']:>10,}{r['anchored_share']*100:>6.1f}%")
    print(f"\n  excluded as too small (<{reg['min_region_debaters']} debaters): "
          f"{reg['excluded_small']}")
    print(f"  debaters with no region at all: {reg['unknown_region_debaters']:,}")

    print(f"\n  {'pair':<12}{'link rounds':>12}{'carriers':>10}{'anchors>=5':>12}{'density':>9}")
    print("  " + "-" * 55)
    for p in reg["pairs"]:
        print(f"  {p['a'] + '-' + p['b']:<12}{p['rounds']:>12,}{p['carriers']:>10,}"
              f"{p['anchors_5plus']:>12,}{p['density']:>9.4f}")

    g = reg["graph"]
    print("\n  linkage graph, by minimum rounds on an edge")
    for label, key in (("any edge", "threshold_1"), (">=50 rounds", "threshold_50"),
                       (">=200 rounds", "threshold_200")):
        d = g[key]
        print(f"    {label:<14} diameter {d['diameter']}, mean {d['mean_hops']:.2f} hops, "
              f"{d['direct_share']*100:.0f}% direct"
              + (f", unreachable: {d['unreachable_pairs']}" if d["unreachable_pairs"] else ""))

    REPORTS.mkdir(exist_ok=True)
    out = REPORTS / "linkage.json"
    json.dump({"eras": era, "regions": reg}, open(out, "w"), indent=1)
    print(f"\nwrote {out}")


if __name__ == "__main__":
    main()
