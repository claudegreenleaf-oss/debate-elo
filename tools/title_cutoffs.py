"""Re-derive the title cutoffs, per format, preserving the original proportions.

The original cutoffs were chosen to preserve exact POPULATIONS - GM 318, IM 535,
FM 1,051, CM 2,006 out of 4,173 title-eligible parli debaters - so that a change
to the rating scale could not strip anyone of a title they already held. That was
the right invariant when the scale moved under a fixed population.

It is the wrong invariant now, for two reasons. Parli's title-eligible population
went from 4,173 to 8,526 when discovery widened from the NPDL calendar to all of
Tabroom, so holding the COUNT fixed would silently halve the share of debaters
who can hold a title. And there are now four formats, each its own pool on its
own scale, where a shared absolute cutoff means nothing at all: 1746.6 is a
different achievement in policy than in parli.

So the invariant becomes the original PROPORTION - GM 7.6%, IM 12.8%, FM 25.2%,
CM 48.1% of title-eligible debaters - applied within each format separately.
Nobody who held a title under the old scheme loses one on parli, because the
proportion is preserved on a population that only grew.

    python tools/title_cutoffs.py            # print, per format
    python tools/title_cutoffs.py --write    # write data/<fmt>/titles.json
"""
from __future__ import annotations
import argparse, json, sys
sys.path.insert(0, ".")
from npdl_elo import config, db

# The original populations, and the pool they were drawn from.
ORIGINAL = {"GM": 318, "IM": 535, "FM": 1051, "CM": 2006}
ORIGINAL_POOL = 4173
LABELS = {"GM": "Grandmaster", "IM": "International Master",
          "FM": "Master", "CM": "Candidate Master"}
MIN_ROUNDS = 12
ATGM_SHARE = 15 / ORIGINAL_POOL      # "All-Time GM" was the top 15


def cutoffs_for(conn) -> dict:
    peaks = [r[0] for r in conn.execute(
        "SELECT peak_elo FROM debater_ratings WHERE rounds>=? AND peak_elo IS NOT NULL"
        " ORDER BY peak_elo DESC", (MIN_ROUNDS,))]
    n = len(peaks)
    out = {"eligible": n, "min_rounds": MIN_ROUNDS, "titles": [], "atgm_count": 0}
    if not n:
        return out
    for code in ("GM", "IM", "FM", "CM"):
        share = ORIGINAL[code] / ORIGINAL_POOL
        k = max(1, min(n, round(share * n)))
        out["titles"].append({"code": code, "label": LABELS[code],
                              "cutoff": round(peaks[k - 1], 1),
                              "holders": k, "share": round(share, 4)})
    out["atgm_count"] = max(1, round(ATGM_SHARE * n))
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--write", action="store_true")
    a = ap.parse_args()
    for fmt in config.RATED_FORMATS:
        config.set_format(fmt)
        conn = db.connect()
        res = cutoffs_for(conn)
        print(f"\n{fmt}  ({res['eligible']:,} eligible, >= {MIN_ROUNDS} rounds)"
              f"  ATGM top {res['atgm_count']}")
        for t in res["titles"]:
            print(f"    {t['code']:3} {t['label']:22} cutoff {t['cutoff']:7.1f}"
                  f"  {t['holders']:>6,} holders ({t['share']*100:.1f}%)")
        if a.write:
            p = config.data_file("titles.json")
            p.write_text(json.dumps(res, indent=1), encoding="utf-8")
            print(f"    wrote {p}")
        conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
