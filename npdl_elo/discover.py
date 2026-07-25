"""Work out which Tabroom tournaments the NPDL recognises, across every season.

Three sources are combined:

1. The NPDL's own sanctioned-tournament calendar (an embedded Google Sheet on
   parliamentarydebate.org) - authoritative, but only ever covers the current
   season.
2. The Tabroom circuit calendars the NPDL runs its rankings off (circuits 179
   and 107) - also current-season only.
3. Back-expansion: for every tournament found above, Tabroom's
   ``past.mhtml?webname=`` page lists every prior edition of that same
   tournament series. This is what turns a one-season list into a decade of
   history, which the ratings need in order to mean anything.

A candidate only survives if its JSON dump actually contains a parliamentary
debate event with recorded ballots.
"""
from __future__ import annotations

import csv
import io
import logging
import re

from . import fetch
from .config import (
    GSHEET_CSV,
    WORKERS,
    GSHEET_TABS,
    NPDL_CALENDAR_PAGE,
    NPDL_CIRCUITS,
    TAB_CIRCUIT,
    classify_event,
    EXCLUDE_NAME_RE,
    season_of,
)

log = logging.getLogger(__name__)

SHEET_RE = re.compile(r"docs\.google\.com/spreadsheets/d/([A-Za-z0-9_-]{20,})")
TOURN_ID_RE = re.compile(r"tourn_id=(\d+)")
WEBNAME_RE = re.compile(r"webname=([A-Za-z0-9_-]+)")


# --- source 1: the NPDL calendar sheet ---------------------------------------

def calendar_sheet_keys(refresh: bool = False) -> list[str]:
    html = fetch.fetch_text(NPDL_CALENDAR_PAGE, "npdl_calendar.html", refresh=refresh)
    if not html:
        return []
    # The iframe embed is the calendar itself; other sheets on the page are
    # rankings/TOC bid tables. Preserve document order, iframe first.
    iframes = re.findall(r"<iframe[^>]+src=\"([^\"]+)\"", html)
    keys: list[str] = []
    for src in iframes:
        keys += SHEET_RE.findall(src)
    for key in SHEET_RE.findall(html):
        if key not in keys:
            keys.append(key)
    return keys


def sheet_tabs(key: str, refresh: bool = False) -> list[str]:
    """Every tab (gid) in the calendar workbook - one per season."""
    html = fetch.fetch_text(
        GSHEET_TABS.format(key=key), f"npdl_sheet_{key}_tabs.html", refresh=refresh
    )
    gids = ["0"]
    if html:
        for gid in re.findall(r"gid=(\d+)", html):
            if gid not in gids:
                gids.append(gid)
    return gids


def _parse_calendar_csv(body: str, tag: str) -> list[dict]:
    reader = list(csv.reader(io.StringIO(body)))
    if not reader:
        return []
    # The first header cell often carries a "LAST UPDATED .." prefix.
    header = [c.strip().lower() for c in reader[0]]
    if not any("tournament" in c for c in header):
        return []
    idx = [(name, i) for i, name in enumerate(header) if name]

    def col(row: list[str], *names: str) -> str:
        for n in names:  # exact header match wins over substring
            for hname, i in idx:
                if hname == n and i < len(row):
                    return row[i].strip()
        for n in names:
            for hname, i in idx:
                if n in hname and i < len(row):
                    return row[i].strip()
        return ""

    rows = []
    for raw in reader[1:]:
        if not any(c.strip() for c in raw):
            continue
        name = col(raw, "tournament name", "tournament")
        # Older season tabs label the link column "Invite".
        link = col(raw, "link", "invite")
        if not name:
            continue
        rows.append({
            "name": name,
            "approval": col(raw, "approval status", "approval"),
            "location": col(raw, "location"),
            "start": col(raw, "start date"),
            "link": link,
            "tourn_id": int(m.group(1)) if (m := TOURN_ID_RE.search(link)) else None,
            "webname": m2.group(1) if (m2 := WEBNAME_RE.search(link)) else None,
            "source": tag,
        })
    return rows


def calendar_rows(refresh: bool = False) -> list[dict]:
    """Every row of every season tab of the NPDL sanctioned-tournament calendar."""
    rows: list[dict] = []
    for key in calendar_sheet_keys(refresh=refresh):
        for gid in sheet_tabs(key, refresh=refresh):
            body = fetch.fetch_text(
                GSHEET_CSV.format(key=key, gid=gid),
                f"npdl_sheet_{key}_{gid}.csv",
                refresh=refresh,
            )
            if body:
                rows += _parse_calendar_csv(body, f"npdl_calendar:{gid}")
    return rows


# --- source 2: Tabroom circuit calendars -------------------------------------

def circuit_tournaments(circuit_id: int, refresh: bool = False) -> set[int]:
    html = fetch.fetch_text(
        TAB_CIRCUIT.format(circuit_id=circuit_id),
        f"circuit_{circuit_id}.html",
        refresh=refresh,
    )
    if not html:
        return set()
    return {int(t) for t in TOURN_ID_RE.findall(html)}


# --- source 3: back-expansion through prior seasons --------------------------

def past_editions(webname: str, refresh: bool = False) -> set[int]:
    html = fetch.past_editions_html(webname, refresh=refresh)
    if not html:
        return set()
    return {int(t) for t in TOURN_ID_RE.findall(html)}


# --- parli verification ------------------------------------------------------

def _tournament_is_parli(dump: dict) -> tuple[bool, list[dict]]:
    """Identify the parliamentary events in a dump, with a whole-tournament fallback.

    Some parli-only tournaments name their events plainly ("Open", "Novice")
    because the tournament itself is the parli context. When the tournament name
    says parli/NPDL, its debate events are parli whether or not they say so.

    That fallback used to run only when *nothing* matched, which silently lost
    the odd event out at a tournament whose other events were named plainly
    enough: NPDL Nationals lists "Open Parli" and "Middle School Parli", so its
    "Round Robin" - eight rounds of the strongest debaters in the league - was
    dropped every time. It now tops up the matched list instead of replacing it.

    Two guards keep this from sweeping in other formats. An event whose own name
    names a different format is never taken, and neither is anything unlabelled
    at a tournament whose *name* advertises a second format - "CFL Parli and PF"
    calls its public forum events "PUFO", which no format pattern would catch.
    Across 806 cached tournaments this admits exactly one event: the Round Robin.
    """
    events: list[dict] = []
    debate_events: list[dict] = []
    for cat in dump.get("categories") or []:
        for ev in cat.get("events") or []:
            rounds = ev.get("rounds") or []
            if not rounds:
                continue
            division = classify_event(ev.get("name"), ev.get("abbr"), ev.get("type"))
            record = {
                "event_id": ev.get("id"),
                "name": ev.get("name"),
                "abbr": ev.get("abbr"),
                "category": cat.get("name"),
                "division": division,
            }
            if (ev.get("type") or "").lower() == "debate":
                debate_events.append(record)
            if division:
                events.append(record)

    tname = f"{dump.get('name', '')} {dump.get('webname', '')}"
    parli_context = bool(re.search(r"parli|parly|parliament|npdl|npda", tname, re.I))
    if parli_context and not EXCLUDE_NAME_RE.search(tname):
        seen = {rec["event_id"] for rec in events}
        for rec in debate_events:
            if rec["event_id"] in seen or EXCLUDE_NAME_RE.search(rec["name"] or ""):
                continue
            rec["division"] = (
                classify_event(f"parli {rec['name']}", rec["abbr"], "debate") or "open"
            )
            events.append(rec)
    if events:
        return True, events
    return False, []


def inspect(tourn_id: int, refresh: bool = False) -> dict | None:
    """Fetch a tournament and summarise it if it holds parliamentary debate."""
    dump = fetch.tournament_dump(tourn_id, refresh=refresh)
    if not dump:
        return None
    ok, events = _tournament_is_parli(dump)
    if not ok:
        return None
    start = dump.get("start")
    return {
        "tourn_id": int(dump.get("id") or tourn_id),
        "name": dump.get("name"),
        "webname": dump.get("webname"),
        "start": start,
        "season": season_of(start),
        "city": dump.get("city"),
        "state": dump.get("state"),
        "events": events,
    }


# --- orchestration -----------------------------------------------------------

def _progress(label: str):
    def cb(done: int, total: int) -> None:
        if done % 25 == 0 or done == total:
            log.info("  %s %d/%d", label, done, total)
    return cb


def discover(
    refresh: bool = False, expand: bool = True, workers: int = WORKERS
) -> list[dict]:
    """Return every NPDL-recognised parli tournament we can find, all seasons.

    Downloading dominates the runtime, so each phase prefetches its whole batch
    concurrently and only then inspects the results from cache.
    """
    seeds: dict[int, str] = {}
    seed_webnames: set[str] = set()

    for row in calendar_rows(refresh=refresh):
        if row["tourn_id"]:
            seeds[row["tourn_id"]] = "npdl_calendar"
        if row["webname"]:
            seed_webnames.add(row["webname"])
    log.info("NPDL calendar: %d tournament ids, %d webnames", len(seeds), len(seed_webnames))

    for cid in NPDL_CIRCUITS:
        for tid in circuit_tournaments(cid, refresh=refresh):
            seeds.setdefault(tid, f"circuit_{cid}")
    log.info("after circuit calendars: %d seed tournaments", len(seeds))

    # The NPDL rankings workbooks are the league's own record of what counted,
    # and they list tournaments the calendar never did.
    from . import rankings as _rankings
    for season, sc in _rankings.all_scopes(refresh=refresh).items():
        for tid in sc["ids"]:
            seeds.setdefault(tid, f"rankings_{season}")
    log.info("after NPDL rankings workbooks: %d seed tournaments", len(seeds))

    log.info("downloading %d seed tournaments (%d workers) ...", len(seeds), workers)
    fetch.prefetch(seeds, workers=workers, refresh=refresh,
                   on_done=_progress("seed"))

    found: dict[int, dict] = {}
    for tid, source in sorted(seeds.items()):
        info = inspect(tid, refresh=False)
        if info:
            info["source"] = source
            found[info["tourn_id"]] = info
            if info["webname"]:
                seed_webnames.add(info["webname"])
    log.info("seeds confirmed as parli: %d (webnames: %d)", len(found), len(seed_webnames))

    if expand:
        # Walk every tournament series back through its earlier editions.
        log.info("fetching prior-edition indexes for %d series ...", len(seed_webnames))
        fetch.prefetch_past(seed_webnames, workers=workers, refresh=refresh)

        candidates: dict[int, str] = {}
        for webname in sorted(seed_webnames):
            for tid in past_editions(webname):
                if tid not in found:
                    candidates.setdefault(tid, webname)
        log.info("downloading %d prior editions ...", len(candidates))
        fetch.prefetch(candidates, workers=workers, on_done=_progress("history"))

        for tid, webname in sorted(candidates.items()):
            info = inspect(tid, refresh=False)
            if info:
                info["source"] = f"past:{webname}"
                found[info["tourn_id"]] = info
        log.info("after historical expansion: %d tournaments", len(found))

    return sorted(found.values(), key=lambda r: (r["start"] or "", r["tourn_id"]))
