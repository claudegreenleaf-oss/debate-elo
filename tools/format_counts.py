"""Headline counts and top 25 for every rated format, in one run.

`python -m npdl_elo --format ld rank` only ever looks at one format at a time,
and cross-checking the README's "Four formats" table meant running it four
times by hand and copying numbers out of the terminal. This walks every rated
format, publishes nothing and mutates nothing, and prints one block per format
from the database each already has - so a stale README claim shows up as a
number that disagrees rather than a manual transcription error.

Formats are visited in sorted order, so the output is the same regardless of
`config.RATED_FORMATS`'s own (insertion) order, and every list inside a block
is already sorted by whatever produced it (season ascending, leaderboard rank
ascending).

    PYTHONPATH=. ./.venv/bin/python tools/format_counts.py
    PYTHONPATH=. ./.venv/bin/python tools/format_counts.py --json
    PYTHONPATH=. ./.venv/bin/python tools/format_counts.py --top 10 ld pf

Requires each format's database to already be published (`npdl_elo publish`);
it reads debater_ratings, which only `publish` writes.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from npdl_elo import config, db, report  # noqa: E402
from npdl_elo.ratings import EloParams, load_matches  # noqa: E402


def _params(fmt: str) -> EloParams:
    path = config.data_file("elo_params.json", fmt)
    if path.exists():
        return EloParams(**json.loads(path.read_text()))
    return EloParams()


def collect(formats: list[str], top: int) -> dict[str, dict]:
    """One format_summary block per format, keyed by format and sorted."""
    out: dict[str, dict] = {}
    before = config.FORMAT
    try:
        for fmt in sorted(formats):
            config.set_format(fmt)
            conn = db.connect()
            matches = load_matches(conn)
            if not matches:
                out[fmt] = {"error": "no matches; run `build` for this format first"}
                continue
            out[fmt] = report.format_summary(conn, matches, _params(fmt), top=top)
    finally:
        config.set_format(before)
    return out


def render(blocks: dict[str, dict]) -> str:
    lines = []
    for fmt in sorted(blocks):
        b = blocks[fmt]
        if "error" in b:
            lines.append(f"{fmt}: {b['error']}")
            continue
        sides = "/".join(b["sides"])
        lines.append(
            f"{b['label']} ({fmt})  team size {b['team_size']}  sides {sides}"
        )
        lines.append(
            f"  tournaments {b['tournaments']:,}   matches {b['matches']:,}"
            f"   debaters {b['debaters']:,}   name uncertain {b['name_uncertain']:,}"
            f"   seasons {b['season_min']}-{b['season_max']}"
        )
        lines.append(f"  top {len(b['top'])} (open division, min {10} rounds):")
        for row in b["top"]:
            lines.append(
                f"    {row['rank']:>3}. {row['name']:<28.28} {row['school']:<24.24}"
                f" {row['elo']:>7.1f}  {row['rounds']:>5} rd"
            )
        lines.append("")
    return "\n".join(lines)


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("formats", nargs="*", default=sorted(config.RATED_FORMATS),
                    help="which formats to report on (default: all rated formats)")
    ap.add_argument("--top", type=int, default=25, help="how many debaters per format")
    ap.add_argument("--json", action="store_true", help="machine-readable output")
    args = ap.parse_args(argv)

    unknown = sorted(set(args.formats) - set(config.FORMATS))
    if unknown:
        sys.exit(f"unknown format(s) {unknown}; expected one of {sorted(config.FORMATS)}")

    blocks = collect(args.formats, args.top)
    print(json.dumps(blocks, indent=1, sort_keys=True) if args.json else render(blocks))


if __name__ == "__main__":
    main()
