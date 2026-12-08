"""Link caselist.sqlite rounds to Tabroom matches in this repo's rated databases.

    python tools/match_caselist.py --caselist data/caselist.sqlite \\
        --ld data/ld/ld.sqlite --pf data/pf/pf.sqlite --policy data/policy/policy.sqlite

Writes a ``caselist_matches`` table into caselist.sqlite (one row per caselist
round that reached a Tabroom match_id, plus one row per round that did not,
carrying its bucket instead) and records the summary rates into ``meta``.

Every stage below is measured, not assumed - see npdl_elo/caselist.py's
module docstring for the evidence behind the tournament-name and team-code
matching approach, and the "how to read this" note above ELIM_STAGE_DISTANCE
for the round-label ladder.
"""
from __future__ import annotations

import argparse
import collections
import logging
import pathlib
import sqlite3
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from npdl_elo import caselist  # noqa: E402

log = logging.getLogger("match_caselist")

# Named for the report, not used as a filter: the summary reports every key
# that actually occurred in `reasons` (see `run()`), so a bucket earning zero
# rounds this run still shows as 0 rather than never appearing, and nothing
# a future stage adds is silently dropped by an allowlist that forgot it.
UNMATCHED_BUCKETS = (
    "no_tournament_name",
    "tournament_not_in_tabroom",
    "tournament_name_unmatched",
    "round_label_unmatched",
    "team_code_unmatched",
    "ambiguous_multiple_candidates",
)

MATCHES_SCHEMA = """
DROP TABLE IF EXISTS caselist_matches;
CREATE TABLE caselist_matches (
    round_id      INTEGER PRIMARY KEY,
    caselist      TEXT,
    format        TEXT,
    season        INTEGER,
    tourn_id      INTEGER,
    match_id      INTEGER,
    tabroom_round_id INTEGER,
    entry_id      INTEGER,
    tier          TEXT,       -- 'full' | 'no_opponent_check' | 'side_disagreement' | one of UNMATCHED_BUCKETS
    side_agree    INTEGER     -- 1/0/NULL (NULL when there is no Tabroom match row to compare against)
);
"""


class EventShape:
    """Ordinal position of every round in one Tabroom event, built once."""

    def __init__(self, conn: sqlite3.Connection, event_id: int):
        rows = conn.execute(
            "SELECT round_id, seq, is_elim, type FROM rounds "
            "WHERE event_id=? ORDER BY seq", (event_id,)
        ).fetchall()
        prelims = [r for r in rows if not r[2]]
        elims = [r for r in rows if r[2]]
        self.prelim_by_ordinal = {i + 1: r[0] for i, r in enumerate(prelims)}
        # Distance-from-final, counting the LAST elim round as 0.
        self.elim_by_distance = {
            len(elims) - 1 - i: r[0] for i, r in enumerate(elims)
        }
        self.runoff_round_id = next((r[0] for r in elims if r[3] == "runoff"), None)

    def resolve(self, round_label: str) -> tuple[int | None, str | None]:
        norm = caselist.normalize_round_label(round_label)
        if norm in caselist.GENERIC_ROUND_PLACEHOLDERS:
            return None, "round_label_unmatched"
        if norm in caselist.RUNOFF_ROUND_NAMES:
            return (self.runoff_round_id, None) if self.runoff_round_id else (None, "round_label_unmatched")
        if norm.isdigit():
            rid = self.prelim_by_ordinal.get(int(norm))
            return (rid, None) if rid else (None, "round_label_unmatched")
        dist = caselist.ELIM_STAGE_DISTANCE.get(norm)
        if dist is None:
            return None, "round_label_unmatched"
        rid = self.elim_by_distance.get(dist)
        return (rid, None) if rid else (None, "round_label_unmatched")


def build_entry_code_index(conn: sqlite3.Connection, tourn_id: int) -> dict[str, list[int]]:
    """entry_id's derived caselist-style code -> the entry_ids that produce it,
    across every event at this tournament (division is not known from the
    caselist side, so all of them are searched)."""
    rows = conn.execute(
        "SELECT ed.entry_id, s.first, s.last FROM entry_debaters ed "
        "JOIN students s ON s.person_id = ed.person_id "
        "JOIN entries e ON e.entry_id = ed.entry_id "
        "WHERE e.tourn_id=? ORDER BY ed.entry_id", (tourn_id,)
    ).fetchall()
    by_entry: dict[int, list[tuple[str, str]]] = collections.defaultdict(list)
    for entry_id, first, last in rows:
        by_entry[entry_id].append((first or "", last or ""))
    index: dict[str, list[int]] = collections.defaultdict(list)
    for entry_id, names in by_entry.items():
        for code in caselist.derive_entry_codes(names):
            index[code].append(entry_id)
    return index


def match_format(caselist_conn: sqlite3.Connection, tab_conn: sqlite3.Connection,
                  fmt: str) -> tuple[list[tuple], collections.Counter, int, int]:
    tourn_idx = caselist.build_tournament_index(tab_conn)
    rows = caselist_conn.execute(
        "SELECT round_id, caselist, format, season, side, tournament, "
        "round_label, opponent, team_id FROM rounds WHERE format=? ORDER BY round_id",
        (fmt,),
    ).fetchall()

    out: list[tuple] = []
    reasons: collections.Counter = collections.Counter()
    side_agree_count = 0
    side_total = 0
    entry_code_cache: dict[int, dict[str, list[int]]] = {}
    event_shape_cache: dict[int, EventShape] = {}

    # Loaded once rather than per round: matches.round_id carries no index in
    # npdl_elo/db.py's schema (it was never needed there - publish always
    # walks matches by tourn_id or event_id), so a per-round `WHERE round_id=?`
    # query is a full scan of a table that runs to 688k rows for PF. Reading
    # it once here instead of 110k times was the difference between this
    # taking under a minute and not finishing in a reasonable session.
    matches_by_round: dict[int, list[tuple]] = collections.defaultdict(list)
    for rid, match_id, gov_entry, opp_entry in tab_conn.execute(
        "SELECT round_id, match_id, gov_entry, opp_entry FROM matches"
    ):
        matches_by_round[rid].append((match_id, gov_entry, opp_entry))

    team_names = dict(caselist_conn.execute("SELECT team_id, name FROM teams"))

    for round_id, cl, rfmt, season, side, tournament, round_label, opponent, team_id in rows:
        idx = tourn_idx.get((season, fmt))
        bucket, tourn_id = caselist.match_tournament(tournament, idx)
        if bucket:
            out.append((round_id, cl, rfmt, season, None, None, None, None, bucket, None))
            reasons[bucket] += 1
            continue

        team_name = team_names[team_id]

        code_index = entry_code_cache.get(tourn_id)
        if code_index is None:
            code_index = build_entry_code_index(tab_conn, tourn_id)
            entry_code_cache[tourn_id] = code_index
        candidates = code_index.get(team_name, [])
        if len(candidates) == 0:
            out.append((round_id, cl, rfmt, season, tourn_id, None, None, None,
                        "team_code_unmatched", None))
            reasons["team_code_unmatched"] += 1
            continue
        if len(candidates) > 1:
            out.append((round_id, cl, rfmt, season, tourn_id, None, None, None,
                        "ambiguous_multiple_candidates", None))
            reasons["ambiguous_multiple_candidates"] += 1
            continue
        entry_id = candidates[0]

        event_id = tab_conn.execute(
            "SELECT event_id FROM entries WHERE entry_id=?", (entry_id,)
        ).fetchone()[0]
        shape = event_shape_cache.get(event_id)
        if shape is None:
            shape = EventShape(tab_conn, event_id)
            event_shape_cache[event_id] = shape
        tab_round_id, rbucket = shape.resolve(round_label)
        if rbucket:
            out.append((round_id, cl, rfmt, season, tourn_id, None, None, entry_id,
                        rbucket, None))
            reasons[rbucket] += 1
            continue

        match_row = next(
            (m for m in matches_by_round.get(tab_round_id, [])
             if entry_id in (m[1], m[2])),
            None,
        )
        if match_row is None:
            out.append((round_id, cl, rfmt, season, tourn_id, None, tab_round_id, entry_id,
                        "team_code_unmatched", None))
            reasons["team_code_unmatched"] += 1
            continue

        match_id, gov_entry, opp_entry = match_row
        tabroom_side = "gov" if gov_entry == entry_id else "opp"
        expected_side = caselist.caselist_side_to_gov_opp(side)
        agree = int(tabroom_side == expected_side)
        side_total += 1
        side_agree_count += agree

        opponent_confirmed = False
        if opponent:
            other_entry = opp_entry if tabroom_side == "gov" else gov_entry
            other = tab_conn.execute(
                "SELECT code, school FROM entries WHERE entry_id=?", (other_entry,)
            ).fetchone()
            if other:
                other_key = caselist.normalize_tournament(f"{other[0]} {other[1]}")
                opp_key = caselist.normalize_tournament(opponent)
                opponent_confirmed = bool(opp_key) and opp_key in other_key

        tier = "full" if opponent_confirmed else "no_opponent_check"
        if not agree:
            tier = "side_disagreement"
        out.append((round_id, cl, rfmt, season, tourn_id, match_id, tab_round_id,
                    entry_id, tier, agree))

    return out, reasons, side_total, side_agree_count


def run(caselist_path: pathlib.Path, tab_paths: dict[str, pathlib.Path]) -> dict:
    conn = sqlite3.connect(caselist_path)
    conn.executescript(MATCHES_SCHEMA)

    summary: dict[str, dict] = {}
    all_rows: list[tuple] = []
    for fmt, tab_path in tab_paths.items():
        tab_conn = sqlite3.connect(f"file:{tab_path}?mode=ro", uri=True)
        rows, reasons, side_total, side_agree = match_format(conn, tab_conn, fmt)
        tab_conn.close()
        all_rows.extend(rows)

        n_total = len(rows)
        n_matched = sum(1 for r in rows if r[8] in ("full", "no_opponent_check", "side_disagreement"))
        summary[fmt] = {
            "n_rounds": n_total,
            "n_matched": n_matched,
            "match_rate": n_matched / n_total if n_total else 0.0,
            "unmatched_reasons": {k: reasons.get(k, 0) for k in UNMATCHED_BUCKETS},
            "side_checked": side_total,
            "side_agree": side_agree,
            "side_disagreement_rate": (1 - side_agree / side_total) if side_total else None,
        }
        log.info("%s: %d/%d matched (%.1f%%), side agreement %s/%s",
                 fmt, n_matched, n_total, 100 * summary[fmt]["match_rate"],
                 side_agree, side_total)

    conn.executemany(
        "INSERT INTO caselist_matches VALUES (?,?,?,?,?,?,?,?,?,?)", all_rows
    )
    for fmt, s in summary.items():
        conn.execute(
            "INSERT OR REPLACE INTO meta VALUES (?,?)",
            (f"match_rate_{fmt}", f"{s['match_rate']:.4f}"),
        )
        conn.execute(
            "INSERT OR REPLACE INTO meta VALUES (?,?)",
            (f"side_disagreement_rate_{fmt}",
             "" if s["side_disagreement_rate"] is None else f"{s['side_disagreement_rate']:.4f}"),
        )
    conn.commit()
    conn.close()
    return summary


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--caselist", required=True, type=pathlib.Path)
    p.add_argument("--ld", type=pathlib.Path)
    p.add_argument("--pf", type=pathlib.Path)
    p.add_argument("--policy", type=pathlib.Path)
    p.add_argument("-v", "--verbose", action="store_true")
    args = p.parse_args()
    logging.basicConfig(level=logging.INFO if args.verbose else logging.WARNING,
                         format="%(levelname)-7s %(message)s")

    tab_paths = {}
    if args.ld:
        tab_paths["ld"] = args.ld
    if args.pf:
        tab_paths["pf"] = args.pf
    if args.policy:
        tab_paths["policy"] = args.policy
    if not tab_paths:
        raise SystemExit("give at least one of --ld/--pf/--policy")

    summary = run(args.caselist, tab_paths)
    import json
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
