"""Top-50 leaderboards per format: all-time, and the most recent season.

All-time is ordered by PEAK rating and nothing else - no discount, no posterior,
no uncertainty term. That is what "simplified" means in this project and it is
deliberate; see the README. The season board is peak within that season.

The four formats are separate pools with separate scales and are never merged,
so this prints four tables rather than one. A 1750 in policy and a 1750 in LD
are not the same achievement and nothing here implies they are.

    python tools/top50.py            # all rated formats
    python tools/top50.py --format ld --limit 25
"""
from __future__ import annotations

import argparse
import sys

sys.path.insert(0, ".")

from npdl_elo import config, db          # noqa: E402


def board(conn, season: int | None, limit: int, min_rounds: int) -> list:
    """Peak-ordered leaderboard, all-time or within one season."""
    if season is None:
        return conn.execute(
            "SELECT name, school, peak_elo AS peak, elo, rounds, wins,"
            "       win_pct, first_season, last_season"
            "  FROM debater_ratings"
            " WHERE rounds >= ?"
            " ORDER BY peak_elo DESC LIMIT ?", (min_rounds, limit)).fetchall()
    return conn.execute(
        "SELECT name, school, peak AS peak, elo, rounds, wins, win_pct,"
        "       season AS first_season, season AS last_season"
        "  FROM season_ratings"
        " WHERE season = ? AND rounds >= ?"
        " ORDER BY peak DESC LIMIT ?", (season, min_rounds, limit)).fetchall()


def render(rows, title: str) -> None:
    print(f"\n{title}")
    print(f"  {'#':>3}  {'peak':>7} {'now':>7} {'rds':>4} {'W-L':>9} {'win%':>6}  debater")
    print("  " + "-" * 78)
    for i, r in enumerate(rows, 1):
        w = r["wins"] or 0
        losses = (r["rounds"] or 0) - w
        rec = f"{w:.0f}-{losses:.0f}"
        pct = f"{r['win_pct']:.1f}%" if r["win_pct"] is not None else "-"
        print(f"  {i:>3}  {r['peak'] or 0:7.1f} {r['elo'] or 0:7.1f} {r['rounds'] or 0:>4}"
              f" {rec:>9} {pct:>6}  {(r['name'] or '?')[:44]}")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--format", dest="fmts", action="append",
                    choices=sorted(config.FORMATS))
    ap.add_argument("--limit", type=int, default=50)
    ap.add_argument("--min-rounds", type=int, default=20, dest="min_rounds",
                    help="all-time floor; a peak off three rounds is a prior, "
                         "not a measurement (default: %(default)s)")
    ap.add_argument("--season-min-rounds", type=int, default=10,
                    dest="season_min_rounds")
    a = ap.parse_args()

    for fmt in (a.fmts or config.RATED_FORMATS):
        config.set_format(fmt)
        meta = config.format_meta(fmt)
        try:
            conn = db.connect()
            # Bounded: Tabroom carries the odd typo'd date (a policy tournament
            # is recorded as starting in the year 3000), which would otherwise
            # make the "current" season 2999 and print an empty table.
            latest = conn.execute(
                "SELECT MAX(season) FROM season_ratings"
                " WHERE season BETWEEN 2000 AND 2035").fetchone()[0]
        except Exception as exc:                      # noqa: BLE001
            print(f"\n{fmt}: unavailable ({exc})")
            continue

        print("\n" + "=" * 82)
        print(f"  {meta['label'].upper()}  -  {fmt}")
        print("=" * 82)
        render(board(conn, None, a.limit, a.min_rounds),
               f"ALL-TIME top {a.limit} by peak rating (min {a.min_rounds} rounds)")
        if latest is not None:
            render(board(conn, latest, a.limit, a.season_min_rounds),
                   f"{latest}-{str(latest + 1)[-2:]} SEASON top {a.limit} by peak "
                   f"(min {a.season_min_rounds} rounds)")
        conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
