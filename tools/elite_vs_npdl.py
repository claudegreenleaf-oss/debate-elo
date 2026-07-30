"""Does the frozen elite set agree with the NPDL's own published rankings?

This is a validation, never a target. The league's list ranks **partnerships**,
not individuals, and it accumulates points across counted tournaments, so it
rewards attendance: a pair who went to twelve tournaments and won two thirds of
their rounds outranks a pair who went to four and won nine tenths. A rating is
trying to answer a different question, so the two should NOT agree perfectly and
a variant that chased this list would be worse, not better.

What the comparison is for is catching a *sharp* disagreement - our top ten
sitting outside the league's top two hundred would say the rating is broken in a
way no internal metric would show, and that has to be known before anything is
tuned against the elite weighting.

Name matching. The workbooks print a surname and, where the league needed to tell
two people apart, a first initial ("K. Visht", "R. C. Lee"). Tabroom gives a
stable numeric id and no name at all, and identity.py already recovers names from
partnership labels. So a match needs (canonical school, surname, season active)
to agree, with the initial used to break ties - the same signal identity.py
borrows initials from, reused here rather than reimplemented.

Run: python3 tools/elite_vs_npdl.py
"""
from __future__ import annotations

import json
import math
import re
from collections import defaultdict

from _paths import DATA, REPORTS, connect

from npdl_elo import elite, enrich, rankings


def _surname(full: str) -> str:
    """'K. Visht' -> 'visht'; 'R. C. Lee' -> 'lee'."""
    parts = [p for p in re.split(r"\s+", (full or "").strip()) if p]
    return parts[-1].lower() if parts else ""


def _initial(full: str) -> str:
    """Leading initial, if the league printed one. '' when it did not."""
    parts = [p for p in re.split(r"\s+", (full or "").strip()) if p]
    if len(parts) < 2:
        return ""
    return parts[0][0].lower() if parts[0].rstrip(".").isalpha() else ""


def _school_key(name: str) -> str:
    return rankings._school_key(name)


def official_ranks() -> dict[int, list[dict]]:
    """season -> ranked team rows, rank filled in where the workbook omits it."""
    by_season: dict[int, list[dict]] = defaultdict(list)
    for t in rankings.all_teams():
        by_season[t["season"]].append(t)

    for season, rows in by_season.items():
        def pts(r):
            try:
                return float(str(r["points"]).replace(",", ""))
            except (TypeError, ValueError):
                return float("-inf")

        have_rank = [r for r in rows if r["rank"]]
        if len(have_rank) >= 0.8 * len(rows):
            # 2017-2022 workbooks carry an explicit rank column.
            for r in rows:
                try:
                    r["_rank"] = int(str(r["rank"]).strip())
                except (TypeError, ValueError):
                    r["_rank"] = None
        else:
            # 2023-2025 dropped the matrix; rank by the points they do publish.
            for i, r in enumerate(sorted(rows, key=pts, reverse=True), 1):
                r["_rank"] = i
        for r in rows:
            r["_points"] = pts(r)
    return by_season


def main() -> None:
    conn = connect()
    ew = elite.load(DATA / "elite_weights.json")
    canon = enrich.canonical_schools(conn)

    # --- our side -----------------------------------------------------------
    ours = {}
    for r in conn.execute(
            "SELECT person_id, name, last_name, school FROM debater_ratings"):
        rec = canon.get(r["school"])
        ours[r["person_id"]] = {
            "name": r["name"],
            "surname": (r["last_name"] or "").lower(),
            "school_key": _school_key(rec["short"] if rec else (r["school"] or "")),
            "first": (r["name"] or "").split()[0].lower(),
            "seasons": set(),
        }
    for r in conn.execute("SELECT season, person_id, rounds FROM season_ratings"):
        if r["person_id"] in ours and (r["rounds"] or 0) > 0:
            ours[r["person_id"]]["seasons"].add(r["season"])

    index: dict[tuple, list[int]] = defaultdict(list)
    for pid, d in ours.items():
        if d["surname"] and d["school_key"]:
            index[(d["school_key"], d["surname"])].append(pid)

    # --- match official partners to person ids ------------------------------
    by_season = official_ranks()
    best_official: dict[int, dict] = {}
    stats = {"rows": 0, "partners": 0, "matched": 0, "no_candidate": 0,
             "ambiguous": 0, "season_mismatch": 0}
    attendance: dict[int, int] = defaultdict(int)   # pid -> counted team-seasons

    for season, rows in by_season.items():
        for t in rows:
            stats["rows"] += 1
            skey = _school_key(t["school"])
            for key in ("partner_1", "partner_2"):
                full = t[key]
                if not full:
                    continue
                stats["partners"] += 1
                cands = index.get((skey, _surname(full)), [])
                if not cands:
                    stats["no_candidate"] += 1
                    continue
                active = [p for p in cands if season in ours[p]["seasons"]]
                if not active:
                    stats["season_mismatch"] += 1
                    continue
                if len(active) > 1:
                    ini = _initial(full)
                    if ini:
                        narrowed = [p for p in active
                                    if ours[p]["first"].startswith(ini)]
                        if len(narrowed) == 1:
                            active = narrowed
                if len(active) > 1:
                    stats["ambiguous"] += 1
                    continue
                pid = active[0]
                stats["matched"] += 1
                attendance[pid] += 1
                cur = best_official.get(pid)
                if t["_rank"] and (cur is None or t["_rank"] < cur["rank"]):
                    best_official[pid] = {
                        "rank": t["_rank"], "season": season,
                        "points": t["_points"], "field": len(rows),
                        "team": f"{t['partner_1']} & {t['partner_2']}",
                    }

    print("NAME MATCHING against the NPDL workbooks")
    print(f"  {stats['rows']:,} ranked team-seasons, {stats['partners']:,} partner cells")
    print(f"  matched to a person id:  {stats['matched']:,} "
          f"({100*stats['matched']/stats['partners']:.1f}%)")
    print(f"  no school+surname match: {stats['no_candidate']:,}")
    print(f"  matched but not active that season: {stats['season_mismatch']:,}")
    print(f"  ambiguous after initials: {stats['ambiguous']:,}")
    print(f"  distinct debaters placed: {len(best_official):,}")

    # --- the comparison -----------------------------------------------------
    ranked = sorted(ew.eliteness.items(), key=lambda kv: -kv[1])
    ours_rank = {pid: i for i, (pid, _) in enumerate(ranked, 1)}

    print("\nOUR FROZEN TOP 100 vs THEIR BEST PUBLISHED TEAM RANK")
    print(f"  {'ours':>5}  {'name':<38}{'their best':>11}{'season':>8}{'seasons ranked':>16}")
    missing = []
    pairs = []
    for pid, _ in ranked[:100]:
        o = best_official.get(pid)
        nm = ours[pid]["name"][:37] if pid in ours else f"#{pid}"
        if o:
            pairs.append((ours_rank[pid], o["rank"]))
            print(f"  {ours_rank[pid]:>5}  {nm:<38}{o['rank']:>11}{o['season']:>8}"
                  f"{attendance[pid]:>16}")
        else:
            missing.append(pid)
            print(f"  {ours_rank[pid]:>5}  {nm:<38}{'-':>11}{'-':>8}"
                  f"{attendance[pid]:>16}")
    print(f"\n  {len(missing)} of our top 100 never appear in a published ranking")

    if pairs:
        rho = _spearman([a for a, _ in pairs], [b for _, b in pairs])
        med = sorted(b for _, b in pairs)[len(pairs) // 2]
        print(f"  median published rank of our top 100: {med}")
        for cut in (10, 25, 50, 100, 200):
            k = sum(1 for _, b in pairs if b <= cut)
            print(f"    within their top {cut:>3}: {k:>3} of {len(pairs)}")

    # Correlation over widening slices. The top-100-only figure is severely
    # range-restricted - every debater in it is elite on both lists - so a
    # near-zero value there is what restriction of range does to a correlation,
    # NOT evidence that the two lists disagree. The number that validates the
    # rating is the one over everybody matched.
    print(f"\n  spearman(our rank, their best published rank) by slice")
    print(f"  {'slice of our list':<26}{'n':>7}{'spearman':>11}")
    wide = [(ours_rank[pid], o["rank"]) for pid, o in best_official.items()
            if pid in ours_rank]
    for label, cut in (("top 100", 100), ("top 300", 300), ("top 1000", 1000),
                       ("everyone matched", 10 ** 9)):
        sl = [(a, b) for a, b in wide if a <= cut]
        if len(sl) >= 20:
            r = _spearman([a for a, _ in sl], [b for _, b in sl])
            print(f"  {label:<26}{len(sl):>7,}{r:>11.3f}")

    # --- the other direction ------------------------------------------------
    print("\nTHEIR TOP 25 TEAM-SEASONS vs OUR RANK")
    flat = []
    for season, rows in by_season.items():
        for t in rows:
            if t["_rank"]:
                flat.append((t["_rank"], season, t))
    flat.sort(key=lambda x: (x[0], x[1]))
    shown = 0
    for rank, season, t in flat:
        if rank > 1 or shown >= 25:
            continue
        shown += 1
    # Every season's #1, which is the least ambiguous slice of their list.
    print(f"  {'season':>7}  {'their #1 team':<34}{'our ranks':>22}")
    for season in sorted(by_season):
        top = [t for t in by_season[season] if t["_rank"] == 1]
        if not top:
            continue
        t = top[0]
        skey = _school_key(t["school"])
        got = []
        for key in ("partner_1", "partner_2"):
            cands = [p for p in index.get((skey, _surname(t[key])), [])
                     if season in ours[p]["seasons"]]
            if len(cands) == 1:
                got.append(str(ours_rank.get(cands[0], "unranked")))
            elif cands:
                got.append("ambig")
            else:
                got.append("nomatch")
        print(f"  {season:>7}  {t['partner_1'] + ' & ' + t['partner_2']:<34}"
              f"{', '.join(got):>22}")

    # --- how much of their list is attendance -------------------------------
    # This is the number that makes a disagreement readable rather than alarming.
    att_pairs = [(attendance[pid], -o["rank"]) for pid, o in best_official.items()
                 if attendance[pid]]
    if att_pairs:
        rho_att = _spearman([a for a, _ in att_pairs], [b for _, b in att_pairs])
        print(f"\n  spearman(team-seasons ranked, their standing) = {rho_att:+.3f} "
              f"over {len(att_pairs):,} debaters")
        print("  (positive means their list rewards showing up, which it is "
              "designed to)")

    REPORTS.mkdir(exist_ok=True)
    json.dump({
        "matching": stats,
        "our_top100": [
            {"our_rank": ours_rank[pid], "person_id": pid,
             "name": ours.get(pid, {}).get("name"),
             "their_best_rank": best_official.get(pid, {}).get("rank"),
             "their_season": best_official.get(pid, {}).get("season"),
             "team_seasons_ranked": attendance[pid]}
            for pid, _ in ranked[:100]],
    }, open(REPORTS / "elite_vs_npdl.json", "w"), indent=1)
    print(f"\nwrote {REPORTS / 'elite_vs_npdl.json'}")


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
    den = math.sqrt(sum((a - mx) ** 2 for a in rx) * sum((b - my) ** 2 for b in ry))
    return num / den if den else float("nan")


if __name__ == "__main__":
    main()
