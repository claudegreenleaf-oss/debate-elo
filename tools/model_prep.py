"""Warm the input cache and print the shape of the three eras.

Run this first on a fresh checkout: everything else in the modelling harness
assumes `tools/model_protocol.load_inputs` is a fast call.
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from tools.model_protocol import TEST_START, VAL_END, VAL_START, load_inputs


def main() -> int:
    matches, ctx = load_inputs()
    dates = sorted(m.date[:10] for m in matches if m.date)
    print(f"{len(matches):,} matches, {dates[0]} .. {dates[-1]}")
    eras = [("train", "0000-00-00", VAL_START), ("val", VAL_START, VAL_END),
            ("test", TEST_START, "9999-99-99")]
    for name, lo, hi in eras:
        sel = [m for m in matches if lo <= m.date[:10] < hi]
        tourns = {m.tourn_id for m in sel}
        print(f"  {name:6s} {lo} .. {hi}: {len(sel):,} matches, {len(tourns):,} tournaments")
    divisions: dict[str, int] = {}
    for m in matches:
        divisions[m.division] = divisions.get(m.division, 0) + 1
    print("divisions:", sorted(divisions.items(), key=lambda kv: -kv[1]))
    print(f"speak scores: {len(ctx['speaks']):,}, schools: {len(ctx['schools']):,}, "
          f"leagues: {len(ctx['leagues']):,}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
