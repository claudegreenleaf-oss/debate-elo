"""Build the topic calendar for one format, materialise it, and report skew.

    python tools/topic_skew.py --format ld
    python tools/topic_skew.py --format pf --json /tmp/pf_topics.json
    python tools/topic_skew.py --format policy --top 10

Reads the cached NSDA page (`data/cache/nsda_topics.json` - see
`tools/fetch_nsda_topics.py`), writes that format's `topics` table into its
database, and prints the attribution rate, the most skewed topics, and the
sanity checks the wave-2 brief asks for. `--json` also writes the bundle-shaped
table (`npdl_elo.topics.topic_rows`) to a file, independent of `npdl_elo site`.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from npdl_elo import config, db, topics
from npdl_elo.cli import _load_params  # the one place elo_params.json is loaded


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    # Parli has no NSDA-published resolution - its motion is set per round by
    # the tournament, not a national wording committee - so only the three
    # resolution-based formats have a topic calendar at all.
    ap.add_argument("--format", required=True, choices=("ld", "pf", "policy"))
    ap.add_argument("--db", type=Path, help="override the database path")
    ap.add_argument("--json", type=Path, help="write the bundle-shaped table here too")
    ap.add_argument("--top", type=int, default=5, help="how many topics to print per side")
    args = ap.parse_args(argv)

    config.set_format(args.format)
    if not topics.cache_path().exists():
        sys.exit(f"topic_skew: {topics.cache_path()} is missing - run "
                 "tools/fetch_nsda_topics.py first")
    html, meta = topics.load_cached_html()
    cal = topics.parse_calendar(html, meta["source_url"])
    windows = [w for w in cal["windows"] if w.format == args.format]

    db_path = args.db or config.db_path(args.format)
    conn = db.connect(db_path)
    n_written = topics.materialize(conn, args.format, windows)

    params = _load_params()
    result = topics.compute_stats(conn, args.format, params, windows=windows)
    stats = result["stats"]

    cal = result["calibration"]
    print(f"calibration: elo_params.json side_adv={cal['side_adv_shipped']}  "
          f"mean expected before={cal['mean_expected_before']}  "
          f"mean observed={cal['mean_observed']}  "
          f"correction applied={cal['side_adv_delta']:+.2f} pts  "
          f"mean expected after={cal['mean_expected_after']}")
    if abs(cal["side_adv_delta"]) >= 5.0:
        print(f"  NOTE: shipped side_adv looks stale against this database (off by "
              f"{cal['side_adv_delta']:+.1f} rating points) - every topic's expected_aff "
              f"below is the RECALIBRATED figure, not elo_params.json's raw prediction.")

    positions, disclosed_n, caselist_available = topics.load_positions(
        windows, result["dates"], args.format)
    table = topics.topic_rows(stats, positions, disclosed_n)
    mc = topics.multiple_comparison_note(stats)

    dr = result["date_resolution"]
    print(f"date resolution: round time converted={dr['round_converted']} "
          f"round time (timezone unknown)={dr['round_no_tz']} "
          f"tournament-date fallback (converted)={dr['tournament_converted']} "
          f"tournament-date fallback (timezone unknown)={dr['tournament_no_tz']} "
          f"no date at all={dr['no_date']}")
    if not topics.tourn_tz_cache_path().exists():
        print("  NOTE: data/cache/tourn_timezones.json is missing - every date above fell back "
              "to the naive (UTC-as-local) reading. Run tools/build_tourn_timezones.py first.")

    n_total = result["n_total"]
    n_unattr = result["n_unattributed"]
    n_amb = result["n_ambiguous"]
    n_attr = n_total - n_unattr - n_amb
    print(f"format={args.format}  windows materialised={n_written}")
    print(f"matches: {n_total}  attributed: {n_attr} ({n_attr / n_total:.1%})  "
          f"unattributed: {n_unattr} ({n_unattr / n_total:.1%})  "
          f"ambiguous: {n_amb} ({n_amb / n_total:.1%})" if n_total else "no matches")

    fields = table["fields"]
    i_n = fields.index("n")
    i_obs_num = fields.index("aff_wins")
    i_obs = fields.index("observed")
    i_exp = fields.index("expected_aff")
    i_skew = fields.index("skew")
    i_lo, i_hi = fields.index("ci_low"), fields.index("ci_high")
    with_data = [r for r in table["rows"] if r[i_n] and r[i_skew] is not None]
    print(f"topics with data: {len(with_data)} / {len(table['rows'])}")

    # Sanity check: summing per-topic observed rates should reproduce the
    # database's own raw side balance, since every attributed match is
    # counted in exactly one topic and the arithmetic is the same sum either
    # way - a real discrepancy would mean a match was double-counted or
    # dropped between the two paths. Two different definitions of "won", both
    # reported: this module's fractional gov_score (a 2-1 panel counts 0.667),
    # and the whole-ballot majority w2-formats measured directly on the
    # database (a 2-1 panel counts 1, a tie counts as neither and is dropped) -
    # they will not match exactly, and the gap between them is exactly the
    # share of matches decided by a split panel, not an attribution bug.
    all_matches = topics.load_matches(conn)
    raw_aff_rate = sum(m.gov_score for m in all_matches) / len(all_matches) if all_matches else None
    topic_n = sum(r[i_n] for r in table["rows"])
    topic_aff_rate = (sum(r[i_obs_num] for r in table["rows"]) / topic_n) if topic_n else None
    maj_row = conn.execute(
        "SELECT AVG(CASE WHEN gov_ballots > opp_ballots THEN 1.0 "
        "WHEN gov_ballots < opp_ballots THEN 0.0 END) AS r FROM matches").fetchone()
    if raw_aff_rate is not None and topic_aff_rate is not None:
        print(f"raw side-1 win rate, fractional ballots (all rated matches): {raw_aff_rate:.4f}")
        print(f"side-1 win rate, fractional ballots (attributed matches only): {topic_aff_rate:.4f}")
    if maj_row["r"] is not None:
        print(f"raw side-1 win rate, whole-ballot majority (all matches, ties dropped): "
              f"{maj_row['r']:.4f}")
    print(f"multiple comparison: tested={mc['tested']} flagged={mc['flagged']} "
          f"expected_by_chance={mc['expected_by_chance']} (alpha={mc['alpha']})")
    print(f"caselist positions available: {caselist_available}")

    def _fmt_row(r):
        return (f"  {r[0]:<24} n={r[i_n]:<5} observed={r[i_obs]:.3f} "
                f"expected={r[i_exp]:.3f} skew={r[i_skew]:+.3f} "
                f"ci=[{r[i_lo]:.3f},{r[i_hi]:.3f}]")

    most_skewed = sorted(with_data, key=lambda r: abs(r[i_skew]), reverse=True)[:args.top]
    print(f"\ntop {args.top} most skewed topics:")
    for r in most_skewed:
        print(_fmt_row(r))

    if args.json:
        args.json.write_text(json.dumps(table, indent=2), encoding="utf-8")
        print(f"\nwrote {args.json}")

    conn.close()


if __name__ == "__main__":
    main()
