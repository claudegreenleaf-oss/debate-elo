"""Build the rating snapshot the Chrome extension ships with.

The extension annotates Tabroom's own pairing pages, so it has to turn an entry
code like "AE Karshner & Rose-Berman" into two rated debaters, offline and
instantly. Everything needed for that lives here:

  debaters   one row each, rating and record, for all of them - the user asked
             for full depth rather than only the top few thousand
  codes      normalised entry code -> the debaters who competed under it, per
             season, because a school's code is reused by different people
             year to year
  h2h        every pair who have actually met, with the record between them.
             Sparse by construction: only pairs that occurred.

Output is one JSON file. It is written pretty-printed only when --debug is
passed; otherwise it is minified, because it is shipped.

    .venv/bin/python tools/build_snapshot.py extension/data/snapshot.json
"""
from __future__ import annotations

import argparse
import collections
import json
import pathlib
import re
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from npdl_elo import db
from npdl_elo.ratings import load_matches

# Tabroom writes codes with inconsistent spacing, ampersands and case.
_WS = re.compile(r"\s+")
_PUNCT = re.compile(r"[^a-z0-9&' -]")


def norm_code(s: str) -> str:
    s = (s or "").lower().replace(" and ", " & ")
    s = _PUNCT.sub("", s)
    return _WS.sub(" ", s).strip()


def surnames(code: str) -> list[str]:
    """The surnames inside an entry code, school prefix dropped.

    "AE Karshner & Rose-Berman" -> ["karshner", "rose-berman"]. A single-entry
    code like "GDI26 Kiekhaefer" yields one name, which is still matchable.
    """
    c = norm_code(code)
    parts = [p.strip() for p in c.split("&")]
    out = []
    for i, p in enumerate(parts):
        toks = p.split()
        if not toks:
            continue
        # Only the first fragment carries the school prefix.
        out.append(toks[-1] if i == 0 and len(toks) > 1 else toks[-1])
    return [t for t in out if t]


def cols(conn, table: str) -> set[str]:
    return {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("out", nargs="?", default="extension/data/snapshot.json")
    ap.add_argument("--db", default="data/npdl.sqlite")
    ap.add_argument("--debug", action="store_true")
    args = ap.parse_args()

    conn = db.connect(args.db)
    have = cols(conn, "debater_ratings")

    # --- debaters ---------------------------------------------------------
    # Optional columns are written by a separate job; degrade rather than fail
    # if this snapshot is built before they exist.
    extra = [c for c in ("sos", "elo_se", "prelim_w", "prelim_l", "elim_w",
                         "elim_l", "best_break") if c in have]
    sel = ", ".join(["person_id", "name", "school", "elo", "peak_elo", "rounds",
                     "wins", "win_pct", "last_season"] + extra)
    people, order = {}, []
    for r in conn.execute(f"SELECT {sel} FROM debater_ratings ORDER BY elo DESC"):
        d = {"n": r["name"], "s": r["school"] or "", "e": round(r["elo"], 1),
             "pk": round(r["peak_elo"], 1) if r["peak_elo"] else None,
             "r": r["rounds"], "w": round(r["wins"], 1) if r["wins"] else 0,
             "wp": round(r["win_pct"], 1) if r["win_pct"] is not None else None,
             "ls": r["last_season"]}
        for c in extra:
            v = r[c]
            d[c] = round(v, 1) if isinstance(v, float) else v
        people[r["person_id"]] = d
        order.append(r["person_id"])
    rank = {p: i + 1 for i, p in enumerate(order)}
    for p, i in rank.items():
        people[p]["rk"] = i

    # --- entry codes ------------------------------------------------------
    codes: dict[str, dict[str, list[int]]] = collections.defaultdict(dict)
    q = """SELECT e.code, e.school, t.season, group_concat(ed.person_id) AS ids
           FROM entries e
           JOIN tournaments t USING (tourn_id)
           JOIN entry_debaters ed ON ed.entry_id = e.entry_id
           WHERE e.code IS NOT NULL AND e.code != ''
           GROUP BY e.entry_id"""
    for r in conn.execute(q):
        ids = [int(x) for x in (r["ids"] or "").split(",") if x]
        if not ids:
            continue
        codes[norm_code(r["code"])][str(r["season"])] = ids

    # A surname index is the fallback when a code does not match exactly -
    # Tabroom codes drift between tournaments far more than names do.
    by_surname: dict[str, list[int]] = collections.defaultdict(list)
    for r in conn.execute("SELECT person_id, last_name FROM debaters"
                          " WHERE last_name IS NOT NULL AND last_name != ''"):
        if r["person_id"] in people:
            by_surname[norm_code(r["last_name"])].append(r["person_id"])

    # --- head to head -----------------------------------------------------
    matches = load_matches(conn)
    h2h: dict[tuple[int, int], list[float]] = collections.defaultdict(
        lambda: [0.0, 0])          # [wins for the lower id, meetings]
    for m in matches:
        for a in m.gov:
            for b in m.opp:
                if a not in people or b not in people:
                    continue
                key = (a, b) if a < b else (b, a)
                rec = h2h[key]
                rec[1] += 1
                won_low = m.gov_score if key[0] in m.gov else 1.0 - m.gov_score
                rec[0] += won_low
    flat = {f"{a}-{b}": [round(v[0], 1), v[1]] for (a, b), v in h2h.items()}

    snap = {
        "built": conn.execute("SELECT MAX(start) FROM tournaments").fetchone()[0],
        "people": {str(k): v for k, v in people.items()},
        "codes": codes,
        "surnames": {k: v for k, v in by_surname.items() if len(v) <= 12},
        "h2h": flat,
        "fields": ["n name", "s school", "e elo", "pk peak", "r rounds",
                   "w wins", "wp win%", "rk rank", "ls last season"] +
                  [f"{c} (see PAGE-API)" for c in extra],
    }
    out = pathlib.Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    text = (json.dumps(snap, indent=1) if args.debug
            else json.dumps(snap, separators=(",", ":")))
    out.write_text(text, encoding="utf-8")
    mb = out.stat().st_size / 1e6
    print(f"{out}  {mb:.1f} MB")
    print(f"  {len(people):,} debaters, {len(codes):,} entry codes, "
          f"{len(flat):,} head-to-head pairs, {len(extra)} optional columns")
    if not extra:
        print("  NOTE: sos / elo_se / prelim-elim columns not in the database "
              "yet - rebuild once they land")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
