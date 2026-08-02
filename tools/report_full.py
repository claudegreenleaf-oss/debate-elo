"""Top-20 leaderboards plus the statistics that say how much to trust them.

All-time is ordered by PEAK rating and nothing else - no discount, no posterior,
no uncertainty term. That is deliberate and is what "simplified" means here.
The season board is peak within that season.

The four formats are separate pools on separate scales and are never merged. A
2200 in policy and a 2200 in LD are not the same achievement; the per-format
distribution printed under each table is what makes them comparable at all.

    python tools/report_full.py                 # everything
    python tools/report_full.py --limit 50      # deeper boards
"""
from __future__ import annotations

import argparse
import statistics
import sys

sys.path.insert(0, ".")

from npdl_elo import config, db          # noqa: E402


def q1(conn, sql, args=()):
    row = conn.execute(sql, args).fetchone()
    return row[0] if row else None


def board(conn, season, limit, min_rounds):
    if season is None:
        return conn.execute(
            "SELECT name, elo, peak_elo AS peak, rounds, wins, win_pct,"
            "       first_season, last_season, sos"
            "  FROM debater_ratings WHERE rounds >= ?"
            " ORDER BY peak_elo DESC LIMIT ?", (min_rounds, limit)).fetchall()
    return conn.execute(
        "SELECT name, elo, peak AS peak, rounds, wins, win_pct,"
        "       season AS first_season, season AS last_season, NULL AS sos"
        "  FROM season_ratings WHERE season = ? AND rounds >= ?"
        " ORDER BY peak DESC LIMIT ?", (season, min_rounds, limit)).fetchall()


def render(rows, title):
    print(f"\n  {title}")
    print(f"  {'#':>3} {'peak':>7} {'now':>7} {'rds':>4} {'W-L':>9} {'win%':>6}  debater")
    print("  " + "-" * 76)
    for i, r in enumerate(rows, 1):
        w = r["wins"] or 0
        rec = f"{w:.0f}-{(r['rounds'] or 0) - w:.0f}"
        pct = f"{r['win_pct']:.1f}%" if r["win_pct"] is not None else "-"
        print(f"  {i:>3} {r['peak'] or 0:7.1f} {r['elo'] or 0:7.1f} {r['rounds'] or 0:>4}"
              f" {rec:>9} {pct:>6}  {(r['name'] or '?')[:42]}")


def distribution(conn):
    peaks = [r[0] for r in conn.execute(
        "SELECT peak_elo FROM debater_ratings WHERE rounds>=20 AND peak_elo IS NOT NULL")]
    if len(peaks) < 10:
        return
    peaks.sort()
    def pc(p): return peaks[int(p * (len(peaks) - 1))]
    print(f"\n  rating distribution (>=20 rounds, n={len(peaks):,})")
    print(f"    mean {statistics.fmean(peaks):7.1f}   sd {statistics.pstdev(peaks):6.1f}"
          f"   median {pc(0.5):7.1f}")
    print(f"    p10 {pc(0.10):7.1f}  p50 {pc(0.50):7.1f}  p90 {pc(0.90):7.1f}"
          f"  p99 {pc(0.99):7.1f}  max {peaks[-1]:7.1f}")


def extras(conn, fmt):
    print(f"\n  dataset")
    print(f"    tournaments {q1(conn,'SELECT COUNT(*) FROM tournaments'):>8,}"
          f"   matches {q1(conn,'SELECT COUNT(*) FROM matches'):>9,}"
          f"   ballots {q1(conn,'SELECT COUNT(*) FROM ballots'):>10,}")
    named = q1(conn, "SELECT COUNT(*) FROM debater_ratings WHERE name NOT LIKE '%?%'")
    tot = q1(conn, "SELECT COUNT(*) FROM debater_ratings")
    lo = q1(conn, "SELECT MIN(season) FROM tournaments WHERE season>1990")
    hi = q1(conn, "SELECT MAX(season) FROM tournaments WHERE season<2035")
    print(f"    debaters    {tot:>8,}   named   {named:>9,} ({100*named/max(tot,1):.1f}%)"
          f"   seasons {lo}-{hi}")
    side = config.format_meta(fmt)["side_abbr"][0]
    print(f"    {side.lower()} win rate {q1(conn,'SELECT ROUND(AVG(gov_score),4) FROM matches'):.4f}"
          f"      partnerships {q1(conn,'SELECT COUNT(*) FROM partnerships'):>8,}")

    print(f"\n  schools with the most top-200 debaters")
    rows = conn.execute(
        "SELECT school, COUNT(*) n FROM (SELECT school FROM debater_ratings"
        " WHERE rounds>=20 AND school IS NOT NULL ORDER BY peak_elo DESC LIMIT 200)"
        " GROUP BY school ORDER BY n DESC LIMIT 8").fetchall()
    print("    " + "   ".join(f"{r['school'][:22]} {r['n']}" for r in rows))

    print(f"\n  most rounds debated")
    for r in conn.execute(
        "SELECT name, rounds, peak_elo FROM debater_ratings"
        " ORDER BY rounds DESC LIMIT 3"):
        print(f"    {r['rounds']:>5} rounds  peak {r['peak_elo']:7.1f}  {(r['name'] or '')[:40]}")

    print(f"\n  best speaker points (z-adjusted, >=50 ballots)")
    for r in conn.execute(
        "SELECT d.name, s.z_adj_mean, s.ballots FROM debater_speaks s"
        " JOIN debater_ratings d USING (person_id)"
        " WHERE s.ballots>=50 AND s.z_adj_mean IS NOT NULL"
        " ORDER BY s.z_adj_mean DESC LIMIT 3"):
        print(f"    z {r['z_adj_mean']:+.2f}  {r['ballots']:>4} ballots  {(r['name'] or '')[:40]}")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=20)
    # Career floor, likewise set against the league table: agreement runs
    # 0.595 at 20 rounds, 0.639 at 30, 0.671 at 50, 0.685 at 60. Stopping at
    # 50 rather than chasing the optimum is deliberate - league points reward
    # attendance, so a round-count filter agrees with the target partly by
    # construction, and the gain past 50 is mostly that tautology.
    ap.add_argument("--min-rounds", type=int, default=50, dest="min_rounds")
    ap.add_argument("--season-min-rounds", type=int, default=20, dest="smr")
    a = ap.parse_args()

    for fmt in config.RATED_FORMATS:
        config.set_format(fmt)
        meta = config.format_meta(fmt)
        conn = db.connect()
        try:
            latest = q1(conn, "SELECT MAX(season) FROM season_ratings"
                              " WHERE season BETWEEN 2000 AND 2035")
        except Exception as exc:                              # noqa: BLE001
            print(f"\n{fmt}: unavailable ({exc})")
            continue
        print("\n" + "=" * 80)
        print(f"  {meta['label'].upper()}   ({fmt})")
        print("=" * 80)
        render(board(conn, None, a.limit, a.min_rounds),
               f"ALL-TIME top {a.limit} by peak (min {a.min_rounds} rounds)")
        if latest is not None:
            render(board(conn, latest, a.limit, a.smr),
                   f"{latest}-{str(latest+1)[-2:]} SEASON top {a.limit}"
                   f" (min {a.smr} rounds)")
        distribution(conn)
        extras(conn, fmt)
        conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
