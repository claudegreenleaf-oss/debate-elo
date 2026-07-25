"""Restrict the dataset to the tournaments the NPDL rankings actually counted.

The rankings workbooks are the league's own record of what counted, so they -
not a calendar or a circuit listing - define the dataset. How well they can be
applied depends on the season:

* **2023-24 onward** the workbook links every counted tournament directly to
  Tabroom, so scoping is exact.
* **2017-18 .. 2022-23** it names them as column headers but never links them,
  so names have to be matched back to Tabroom. That match is reported honestly
  rather than assumed: anything unmatched is listed, not quietly dropped.

Names in the workbook are the league's shorthand - "Howe", "ND", "Cal Parli" -
against Tabroom's full titles like "Jack Howe Memorial Invitational", so the
matcher strips boilerplate, expands known shorthands, and requires a clear
unique winner before it will claim a match.
"""
from __future__ import annotations

import logging
import re
import sqlite3
from collections import defaultdict

from . import rankings

log = logging.getLogger(__name__)

# Boilerplate that appears in Tabroom titles but carries no identity.
STOP = {
    "the", "invitational", "invite", "tournament", "tourney", "annual", "memorial",
    "classic", "championship", "championships", "champs", "hs", "high", "school",
    "debate", "debates", "parli", "parly", "parliamentary", "speech", "and", "of",
    "at", "in", "for", "a", "an", "online", "virtual", "ol", "i", "p",
    "swing", "series", "league", "district", "qualifier", "rr", "roundrobin",
}

# League shorthand -> the words that identify the same tournament on Tabroom.
ALIASES = {
    "nd": "notre dame", "csulb": "jack howe long beach", "howe": "jack howe",
    "uop": "pacific", "uo": "oregon", "mlk": "logan martin luther king",
    "npdi": "national parliamentary debate", "ggsa": "golden gate",
    "svudl": "svudl silicon valley", "iw": "washington irvington",
    "tft": "tournament of the forest", "krfl": "kern river",
    "cvfl": "central valley", "cfl": "catholic forensic",
    "stewart": "stephen stewart", "berkeley": "berkeley cal",
    "cal parli": "cal parli berkeley", "logan": "james logan",
    "nypdl": "nypdl new york parliamentary",
}

NUM_PREFIX = re.compile(r"^\s*\d+\s*(st|nd|rd|th)?\s+", re.I)


def _tokens(name: str) -> set[str]:
    text = NUM_PREFIX.sub(" ", (name or "").lower())
    text = re.sub(r"[^a-z0-9 ]", " ", text)
    words = [w for w in text.split() if w]
    expanded: list[str] = []
    for w in words:
        expanded += ALIASES.get(w, w).split()
    joined = " ".join(words)
    for short, long in ALIASES.items():
        if " " in short and short in joined:
            expanded += long.split()
    return {w for w in expanded if w and w not in STOP and not w.isdigit()}


def match_name(name: str, candidates: dict[int, str]) -> tuple[int | None, float]:
    """Best Tabroom tournament for a workbook name, with a confidence score."""
    want = _tokens(name)
    if not want:
        return None, 0.0
    scored: list[tuple[float, int]] = []
    for tid, title in candidates.items():
        have = _tokens(title)
        if not have:
            continue
        overlap = want & have
        if not overlap:
            continue
        # Reward covering the workbook's shorthand fully; a short name that is
        # entirely contained in the Tabroom title is the strong signal.
        cover = len(overlap) / len(want)
        precision = len(overlap) / len(have)
        scored.append((cover + 0.25 * precision, tid))
    if not scored:
        return None, 0.0
    scored.sort(reverse=True)
    best, tid = scored[0]
    runner = scored[1][0] if len(scored) > 1 else 0.0
    # Require a clear winner: ambiguity means we do not claim a match.
    if best < 1.0 or (runner and best - runner < 0.05):
        return (tid, best) if best >= 1.0 else (None, best)
    return tid, best


def resolve(conn: sqlite3.Connection, refresh: bool = False) -> dict:
    """Work out the ranked tournament set, season by season."""
    have: dict[int, dict] = {
        r["tourn_id"]: {"name": r["name"], "season": r["season"]}
        for r in conn.execute("SELECT tourn_id, name, season FROM tournaments")
    }
    by_season: dict[int, dict[int, str]] = defaultdict(dict)
    for tid, info in have.items():
        by_season[info["season"]][tid] = info["name"]

    keep: set[int] = set()
    report: dict[int, dict] = {}

    for season, sc in rankings.all_scopes(refresh=refresh).items():
        if sc["kind"] == "ids":
            ids = sc["ids"]
            present = ids & set(have)
            keep |= present
            report[season] = {
                "mode": "linked", "listed": sc["listed"], "resolved": len(present),
                "missing_from_db": sorted(ids - set(have)),
                "unmatched_names": [],
            }
        elif sc["kind"] == "names":
            candidates = by_season.get(season, {})
            matched, unmatched, used = {}, [], set()
            for name in sc["names"]:
                pool = {t: n for t, n in candidates.items() if t not in used}
                tid, score = match_name(name, pool)
                if tid:
                    matched[name] = (tid, round(score, 2))
                    used.add(tid)
                else:
                    unmatched.append(name)
            keep |= set(t for t, _ in matched.values())
            report[season] = {
                "mode": "name-matched", "listed": sc["listed"],
                "resolved": len(matched), "missing_from_db": [],
                "unmatched_names": unmatched, "matches": matched,
            }
        else:
            report[season] = {"mode": "none", "listed": 0, "resolved": 0,
                              "missing_from_db": [], "unmatched_names": []}

    dropped = sorted(t for t in have if t not in keep)
    return {"keep": keep, "drop": dropped, "seasons": report}


def apply(conn: sqlite3.Connection, keep: set[int]) -> dict:
    """Delete every tournament outside the ranked set."""
    drop = [r[0] for r in conn.execute("SELECT tourn_id FROM tournaments")
            if r[0] not in keep]
    if not drop:
        return {"dropped": 0}
    marks = ",".join("?" * len(drop))
    conn.execute(
        f"DELETE FROM speaker_points WHERE ballot_id IN (SELECT ballot_id FROM ballots"
        f" WHERE match_id IN (SELECT match_id FROM matches WHERE tourn_id IN ({marks})))",
        drop)
    conn.execute(
        f"DELETE FROM ballots WHERE match_id IN (SELECT match_id FROM matches"
        f" WHERE tourn_id IN ({marks}))", drop)
    conn.execute(f"DELETE FROM matches WHERE tourn_id IN ({marks})", drop)
    conn.execute(
        f"DELETE FROM entry_debaters WHERE entry_id IN (SELECT entry_id FROM entries"
        f" WHERE tourn_id IN ({marks}))", drop)
    conn.execute(f"DELETE FROM entries WHERE tourn_id IN ({marks})", drop)
    conn.execute(f"DELETE FROM rounds WHERE tourn_id IN ({marks})", drop)
    conn.execute(f"DELETE FROM events WHERE tourn_id IN ({marks})", drop)
    conn.execute(f"DELETE FROM tournaments WHERE tourn_id IN ({marks})", drop)
    conn.execute(
        "DELETE FROM debaters WHERE person_id NOT IN"
        " (SELECT DISTINCT person_id FROM entry_debaters)")
    conn.commit()
    return {"dropped": len(drop)}
