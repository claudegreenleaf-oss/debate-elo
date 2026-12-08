"""Schedule planner engine (roadmap 2.12).

For every tournament on the current season's NPDL calendar sheet, estimate
what past editions of the same series looked like - field size, break
percentage, number of prelims - and the historical spread of NPDL points
earned at that field size, broken down by how strong a team was going in
(peak Elo, 50-point bands). This is a historical average, not a promise: see
`NOTE` below, which ships with every row.

Matching an upcoming tournament to its past editions is done by `webname`
(Tabroom's stable per-series slug, carried on both the calendar row and
`tournaments.webname`) where the calendar links one, and otherwise by the
same name-token matcher `scope.py` already uses to match the NPDL's
name-only rankings tabs to Tabroom - "port the rules, don't reinvent them"
applies to matching heuristics already vetted elsewhere in this project too.
"""
from __future__ import annotations

import datetime as _dt
import logging
import sqlite3
from collections import defaultdict

from . import config, discover, scope

log = logging.getLogger(__name__)

NOTE = (
    "Historical average from past editions of this tournament, not a promise: "
    "a team's actual result depends on who else shows up, the exact bracket, "
    "and its own performance on the day."
)

RATING_BAND_WIDTH = 50


_DATE_FORMATS = ("%m/%d/%Y", "%Y-%m-%d", "%m/%d/%y")


def _iso_date(raw: str | None) -> str | None:
    """The calendar sheet writes dates as "9/17/2021" (US, no leading
    zeros) - `config.season_of` and everything else in this project expects
    ISO "YYYY-MM-DD", so every date coming off that sheet is normalised here,
    once, rather than each caller guessing the format."""
    if not raw:
        return None
    raw = raw.strip()
    for fmt in _DATE_FORMATS:
        try:
            return _dt.datetime.strptime(raw, fmt).date().isoformat()
        except ValueError:
            continue
    return None


def _current_season_calendar(rows: list[dict]) -> tuple[int | None, list[dict]]:
    """The calendar rows for the latest season present, per tournament's start
    date - "the 2026-27 tab; fall back to the latest tab" when the current
    season is not yet on the sheet."""
    by_season: dict[int, list[dict]] = defaultdict(list)
    for r in rows:
        iso = _iso_date(r.get("start"))
        season = config.season_of(iso)
        if season is not None:
            by_season[season].append({**r, "start": iso})
    if not by_season:
        return None, []
    season = max(by_season)
    return season, by_season[season]


def _past_editions(conn: sqlite3.Connection, row: dict) -> list[int]:
    """Prior Tabroom tourn_ids for the same series as one calendar row.

    The NPDL calendar sheet links tournaments by `tourn_id`, not `webname`
    (see discover._parse_calendar_csv), so the calendar row itself never
    carries a webname. If the row's own tourn_id is already in our database
    (a school registered early, or the tab is showing a tournament that
    already ran), its `tournaments.webname` is the real series key and is
    used to find every other edition; otherwise the series is found by
    matching its name against Tabroom titles, the same matcher scope.py uses
    for the NPDL's name-only rankings tabs.
    """
    this_id = row.get("tourn_id")
    webname = row.get("webname")
    if not webname and this_id:
        r = conn.execute("SELECT webname FROM tournaments WHERE tourn_id=?",
                          (this_id,)).fetchone()
        webname = r["webname"] if r else None
    if webname:
        ids = [r["tourn_id"] for r in conn.execute(
            "SELECT tourn_id FROM tournaments WHERE webname=? AND tourn_id != ?",
            (webname, this_id or -1))]
        if ids:
            return ids
    candidates = {r["tourn_id"]: r["name"] for r in conn.execute(
        "SELECT tourn_id, name FROM tournaments WHERE tourn_id != ?", (this_id or -1,))}
    tid, score = scope.match_name(row["name"], candidates)
    return [tid] if tid and score >= 1.0 else []


def _event_stats(conn: sqlite3.Connection, tourn_id: int) -> list[dict]:
    """One row per open-division event at a past tourn_id: field size, break
    percentage, prelim count, and each entry's points + team rating, pulled
    from what `npdl_elo points` already materialised (see npdl_points_db.py)
    rather than recomputed here."""
    out = []
    for ev in conn.execute(
        "SELECT DISTINCT event_id FROM npdl_points WHERE tourn_id=?", (tourn_id,)
    ):
        event_id = ev["event_id"]
        num_prelims = conn.execute(
            "SELECT COUNT(*) FROM rounds WHERE event_id=? AND is_elim=0", (event_id,)
        ).fetchone()[0]
        open_field = conn.execute(
            "SELECT COUNT(*) FROM entries WHERE event_id=?", (event_id,)
        ).fetchone()[0]
        first_round = conn.execute(
            "SELECT round_id FROM rounds WHERE event_id=? AND is_elim=1"
            " ORDER BY seq LIMIT 1", (event_id,)
        ).fetchone()
        first_elim_size = 0
        if first_round:
            first_elim_size = conn.execute(
                "SELECT COUNT(DISTINCT entry) FROM ("
                " SELECT gov_entry AS entry FROM matches WHERE round_id=?"
                " UNION ALL SELECT opp_entry FROM matches WHERE round_id=?)",
                (first_round["round_id"], first_round["round_id"]),
            ).fetchone()[0]
        entries = [dict(r) for r in conn.execute(
            "SELECT entry_id, person_a, person_b, points FROM npdl_points"
            " WHERE tourn_id=? AND event_id=? AND eligible=1", (tourn_id, event_id))]
        out.append({
            "event_id": event_id, "num_prelims": num_prelims, "open_field": open_field,
            "first_elim_size": first_elim_size, "entries": entries,
        })
    return out


def _team_rating(conn: sqlite3.Connection, person_a: int | None, person_b: int | None,
                  peak: dict[int, float]) -> float | None:
    vals = [peak[p] for p in (person_a, person_b) if p is not None and p in peak]
    return sum(vals) / len(vals) if vals else None


def _rating_band(rating: float) -> tuple[int, int]:
    low = int(rating // RATING_BAND_WIDTH) * RATING_BAND_WIDTH
    return low, low + RATING_BAND_WIDTH


def build_planner(conn: sqlite3.Connection, refresh: bool = False) -> dict:
    """The `planner` bundle table (roadmap 2.12).

    Row: [name, date, webname, editions_used, expected_open_field,
          expected_break_pct, expected_prelims, rating_bands, note], where
    `rating_bands` is itself a list of
    [band_low, band_high, n_teams, mean_points, min_points, max_points].
    """
    fields = ["name", "date", "webname", "editions_used", "expected_open_field",
              "expected_break_pct", "expected_prelims", "rating_bands", "note"]
    if not conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name='npdl_points'"
    ).fetchone():
        return {"fields": fields, "rows": []}

    peak = {r["person_id"]: r["peak_elo"] for r in conn.execute(
        "SELECT person_id, peak_elo FROM debater_ratings")}

    calendar = discover.calendar_rows(refresh=refresh)
    season, current = _current_season_calendar(calendar)
    if season is None:
        return {"fields": fields, "rows": []}

    rows = []
    seen_names: set[str] = set()
    for row in sorted(current, key=lambda r: (r.get("start") or "", r["name"])):
        if row["name"] in seen_names:
            continue    # a tournament can appear on more than one calendar tab
        seen_names.add(row["name"])
        past_ids = _past_editions(conn, row)
        if not past_ids:
            continue    # nothing to estimate from; not an error, just no history

        stats = [s for tid in past_ids for s in _event_stats(conn, tid)]
        stats = [s for s in stats if s["open_field"] >= 10]   # XXI.1.D floor
        if not stats:
            continue

        fields_seen = [s["open_field"] for s in stats]
        breaks = [s["first_elim_size"] / s["open_field"] * 100 for s in stats
                  if s["open_field"]]
        prelims = [s["num_prelims"] for s in stats]

        bands: dict[tuple[int, int], list[float]] = defaultdict(list)
        for s in stats:
            for e in s["entries"]:
                rating = _team_rating(conn, e["person_a"], e["person_b"], peak)
                if rating is None:
                    continue
                bands[_rating_band(rating)].append(e["points"])

        band_rows = [
            [lo, hi, len(vals), round(sum(vals) / len(vals), 1), min(vals), max(vals)]
            for (lo, hi), vals in sorted(bands.items()) if vals
        ]

        rows.append([
            row["name"], row.get("start") or "", row.get("webname") or "",
            len(past_ids), round(sum(fields_seen) / len(fields_seen), 1),
            round(sum(breaks) / len(breaks), 1) if breaks else None,
            round(sum(prelims) / len(prelims), 1) if prelims else None,
            band_rows, NOTE,
        ])

    return {"fields": fields, "rows": rows}
