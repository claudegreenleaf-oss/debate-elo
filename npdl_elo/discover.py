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
import gzip
import io
import json
import logging
import re

from . import config, fetch
from .config import (
    GSHEET_CSV,
    WORKERS,
    GSHEET_TABS,
    NON_FORMAT_RE,
    NPDL_CALENDAR_PAGE,
    NPDL_CIRCUITS,
    TAB_CIRCUIT,
    classify_format,
    division_of,
    formats_named,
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


# --- is this tournament in scope at all? -------------------------------------

def tournament_text(dump: dict) -> str:
    """Every name a tournament goes by, plus its category names.

    Category names carry real signal that event names do not: an APDA
    tournament routinely calls its event "Parliamentary Debate" and only the
    category says APDA.
    """
    parts = [dump.get("name") or "", dump.get("webname") or ""]
    for cat in dump.get("categories") or []:
        parts.append(cat.get("name") or "")
    return " ".join(parts)


def in_scope(dump: dict, fmt: str | None = None) -> bool:
    """Is this tournament in the right population for ``fmt``?

    US only, always: Tabroom hosts GB, CN, CA, IE, PH, MY, AU and NL
    tournaments whose circuits never meet the US ones.

    Beyond that the test is *level*, and it runs in both directions. The four
    high-school formats reject college outright, because those debaters would
    otherwise carry ratings on the same scale as high-schoolers they will never
    face. The two college formats reject nothing on level grounds - APDA and
    NPDA identify themselves by name, and requiring a tournament to look college
    on top of that would only lose the ones that name their events plainly.

    Level is judged on the whole tournament, not per event: a college tournament
    gives itself away through its other events - a room running "Open" beside
    "CEDA Open" is college policy however it is labelled - and admitting half a
    college tournament is worse than admitting none.
    """
    if (dump.get("country") or "US") not in config.ALLOWED_COUNTRIES:
        return False
    fmt = fmt or config.FORMAT
    if fmt in config.COLLEGE_FORMATS:
        return True
    name = f"{dump.get('name', '')} {dump.get('webname', '')}"
    if config.COLLEGE_TOURNAMENT_RE.search(name):
        return False
    for cat in dump.get("categories") or []:
        if config.COLLEGE_RE.search(cat.get("name") or ""):
            return False
        for ev in cat.get("events") or []:
            if config.COLLEGE_RE.search(ev.get("name") or ""):
                return False
    return True


# --- format verification -----------------------------------------------------

def _tournament_events(dump: dict, fmt: str | None = None) -> tuple[bool, list[dict]]:
    """Identify one format's events in a dump, with a whole-tournament fallback.

    Some single-format tournaments name their events plainly ("Open", "Novice")
    because the tournament itself supplies the context. When the tournament name
    advertises exactly one format, its otherwise-unlabelled debate events belong
    to that format whether or not they say so.

    That fallback used to run only when *nothing* matched, which silently lost
    the odd event out at a tournament whose other events were named plainly
    enough: NPDL Nationals lists "Open Parli" and "Middle School Parli", so its
    "Round Robin" - eight rounds of the strongest debaters in the league - was
    dropped every time. It now tops up the matched list instead of replacing it.

    Three guards keep this from sweeping in the wrong events. An event whose own
    name names a *different* format is never taken; neither is anything at a
    tournament whose name advertises two formats - "CFL Parli and PF" calls its
    public forum events "PUFO", which no format pattern would catch; and neither
    is a debate-adjacent non-format (congress, Big Questions, SPAR). Across 806
    cached tournaments this admits exactly one event: the Round Robin.
    """
    fmt = fmt or config.FORMAT
    if not in_scope(dump, fmt):
        return False, []

    # Which circuit does this tournament belong to? Parli, APDA and NPDA share
    # an event vocabulary, so "Parliamentary Debate" alone cannot say. When the
    # tournament names exactly one of them, that one owns every parli-shaped
    # event in it and its siblings take nothing - otherwise high-school parli
    # would claim the APDA circuit's events simply by being the generic name.
    named = config.formats_named(tournament_text(dump))
    siblings = {f for f in named if config.same_family(f, fmt)}
    if len(siblings) == 1 and fmt not in siblings:
        return False, []

    events: list[dict] = []
    unlabelled: list[dict] = []
    for cat in dump.get("categories") or []:
        for ev in cat.get("events") or []:
            if not (ev.get("rounds") or []):
                continue
            name, abbr, etype = ev.get("name"), ev.get("abbr"), ev.get("type")
            record = {
                "event_id": ev.get("id"),
                "name": name,
                "abbr": abbr,
                "category": cat.get("name"),
                "division": None,
            }
            own_format = classify_format(name, abbr, etype)
            if own_format == fmt:
                record["division"] = division_of(name, abbr)
                events.append(record)
            elif (etype or "").lower() == "debate" and not NON_FORMAT_RE.search(name or ""):
                # Either it says nothing about its format, or it names a
                # different circuit of the same game - "Parliamentary Debate" at
                # an APDA tournament. Both are claimable, but only by a
                # tournament that speaks unambiguously; see below.
                if own_format is None or config.same_family(own_format, fmt):
                    unlabelled.append(record)

    # Category names are part of the context, not just the tournament name. An
    # APDA tournament calls its event "Parliamentary Debate" and only the
    # category says APDA, so without this the whole circuit reads as parli.
    # Including them also tightens the guard rather than loosening it: a
    # tournament with both a "Parli" and a "Public Forum" category now names two
    # formats and correctly claims nothing unlabelled.
    if formats_named(tournament_text(dump)) == {fmt}:
        for rec in unlabelled:
            rec["division"] = division_of(rec["name"], rec["abbr"])
            events.append(rec)
    events = [rec for rec in events if not _mostly_solo(dump, rec["event_id"], fmt)]
    if events:
        return True, events
    return False, []


def _mostly_solo(dump: dict, event_id, fmt: str) -> bool:
    """An event of a two-person format whose entries are mostly one person.

    The event name can be silent about the format and the tournament can say
    "parli" while an event inside it is something else: the Harvard-Westlake
    "HW Round Robin" is Lincoln-Douglas, 186 of its 208 entries a single
    student, and the tournament context claimed it for parli. A parli field has
    mavericks, but not a majority of them. Only judged when at least five
    entries carry students, so a dump that lists none is left alone.
    """
    if config.FORMATS[fmt]["team_size"] != 2:
        return False
    sizes = []
    for school in dump.get("schools") or []:
        for entry in school.get("entries") or []:
            if str(entry.get("event")) != str(event_id):
                continue
            n = len(entry.get("students") or [])
            if n:
                sizes.append(n)
    if len(sizes) < 5:
        return False
    return sum(1 for n in sizes if n == 1) / len(sizes) > 0.6


def inspect(tourn_id: int, refresh: bool = False, fmt: str | None = None) -> dict | None:
    """Fetch a tournament and summarise it if it holds events in ``fmt``."""
    dump = fetch.tournament_dump(tourn_id, refresh=refresh)
    if not dump:
        return None
    ok, events = _tournament_events(dump, fmt)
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


# --- sweeping the whole id space ---------------------------------------------

# Tabroom ids are sequential across every activity it hosts, so most of this
# range is speech tournaments, private events, test entries and deletions rather
# than anything rateable. Probing found live data up to ~40,800 and nothing
# above ~40,900; the ceiling is generous so that a sweep run later still reaches
# newly created tournaments.
ID_CEILING = 41_000


def crawl(
    start: int = 1,
    stop: int | None = None,
    workers: int = WORKERS,
    refresh: bool = False,
) -> dict:
    """Download every tournament dump in an id range.

    This is the only way to be *complete*. The calendar and circuit pages only
    ever show the current season, and ``past.mhtml`` only expands series already
    known - so both can only ever widen a set that something else seeded. Asking
    for every id is the difference between "every tournament this project had a
    reason to look at" and "every tournament".

    It is also by far the most expensive thing here: ~40,000 requests where the
    whole project previously made a few thousand. Both caches are therefore
    consulted first, misses included, so the cost is paid once and a resumed or
    repeated sweep is free.
    """
    stop = stop or ID_CEILING
    todo = [t for t in range(start, stop + 1) if refresh or not fetch.is_cached(t)]
    log.info(
        "sweeping ids %d-%d: %d to fetch, %d already settled",
        start, stop, len(todo), (stop - start + 1) - len(todo),
    )
    if not todo:
        return {"requested": 0, "found": 0}

    found = fetch.prefetch(
        todo, workers=workers, refresh=refresh, on_done=_crawl_progress(len(todo))
    )
    log.info("sweep complete: %d ids requested, %d held usable data", len(todo), found)
    return {"requested": len(todo), "found": found}


def _crawl_progress(total: int):
    def cb(done: int, _total: int) -> None:
        if done % 250 == 0 or done == total:
            log.info("  swept %d/%d", done, total)
    return cb


# --- source 4: the cache we already hold -------------------------------------

def cached_tournament_ids() -> list[int]:
    """Every tournament id already downloaded, newest id last.

    One dump carries *every* event at that tournament, so the 806 tournaments
    fetched for parli also hold that tournament's LD, PF and policy. Discovery
    over this source issues no requests at all.
    """
    ids: list[int] = []
    for path in config.CACHE.glob("tourn_*.json.gz"):
        stem = path.name[len("tourn_"):].split(".", 1)[0]
        if stem.isdigit():
            ids.append(int(stem))
    return sorted(ids)


# --- the classification manifest ---------------------------------------------
# Discovering a format means deciding, for all 32,745 cached dumps, which of its
# events are in scope. Classifying is cheap - 2% of the work. Decompressing and
# parsing the JSON is the other 98%, and each format was paying it separately,
# so a four-format rebuild parsed the cache four times over for ~1,275s of pure
# gunzip. One pass that classifies every format at once costs ~324s, and writing
# the answer down means later rebuilds cost nothing at all.
#
# The manifest is keyed by tournament id and rebuilt incrementally: ids already
# in it are never re-parsed, so a sweep that adds new tournaments only pays for
# those. It is derived data and safe to delete at any time.
MANIFEST_PATH_NAME = "classification.json.gz"
MANIFEST_VERSION = 4   # bump when classification logic changes


def manifest_path():
    return config.CACHE / MANIFEST_PATH_NAME


def load_manifest() -> dict:
    path = manifest_path()
    if not path.exists():
        return {"version": MANIFEST_VERSION, "tournaments": {}}
    try:
        with gzip.open(path, "rb") as fh:
            data = fetch._loads(fh.read())
    except (OSError, json.JSONDecodeError):
        log.warning("classification manifest unreadable; rebuilding")
        return {"version": MANIFEST_VERSION, "tournaments": {}}
    if data.get("version") != MANIFEST_VERSION:
        # The rules changed, so every stored answer is suspect. Recomputing is
        # far cheaper than shipping a stale classification.
        log.info("classification manifest is v%s, need v%s - rebuilding",
                 data.get("version"), MANIFEST_VERSION)
        return {"version": MANIFEST_VERSION, "tournaments": {}}
    return data


def save_manifest(man: dict) -> None:
    path = manifest_path()
    tmp = path.with_suffix(".tmp")
    with gzip.open(tmp, "wt", encoding="utf-8") as fh:
        json.dump(man, fh, separators=(",", ":"))
    tmp.replace(path)     # atomic: a half-written manifest is never read


def build_manifest(formats=None, workers: int = WORKERS, force: bool = False) -> dict:
    """Classify every cached dump for every format, in one pass.

    Returns the manifest. Only dumps not already recorded are parsed, so this is
    cheap to re-run after a sweep adds tournaments.
    """
    formats = tuple(formats or config.FORMATS)
    man = {"version": MANIFEST_VERSION, "tournaments": {}} if force else load_manifest()
    known = man["tournaments"]
    ids = cached_tournament_ids()
    todo = [t for t in ids if str(t) not in known]
    log.info("classification manifest: %d cached, %d already classified, %d to parse",
             len(ids), len(ids) - len(todo), len(todo))
    if not todo:
        return man

    for i, tid in enumerate(todo, 1):
        dump = fetch.tournament_dump(tid, refresh=False)
        if not dump:
            known[str(tid)] = None      # settled: nothing usable here
            continue
        start = dump.get("start")
        rec = {
            "tourn_id": int(dump.get("id") or tid),
            "name": dump.get("name"),
            "webname": dump.get("webname"),
            "start": start,
            "season": season_of(start),
            "city": dump.get("city"),
            "state": dump.get("state"),
            "formats": {},
        }
        for fmt in formats:
            ok, events = _tournament_events(dump, fmt)
            if ok:
                rec["formats"][fmt] = events
        known[str(tid)] = rec
        if i % 2000 == 0 or i == len(todo):
            log.info("  classified %d/%d", i, len(todo))
    save_manifest(man)
    return man


def discover_cached(
    fmt: str | None = None, expand: bool = False, workers: int = WORKERS,
    refresh: bool = False,
) -> list[dict]:
    """Discover ``fmt`` tournaments from the local cache, optionally expanding.

    LD, PF and policy have no sanctioning body to inherit a universe from, so
    the cache *is* their universe. After a full id sweep that is no limitation
    at all - the cache holds every tournament Tabroom will serve. Before one, it
    holds whatever parli's discovery happened to reach, which skews badly; see
    the caveat in the README.

    With ``expand``, every tournament series found is walked back through its
    earlier editions via ``past.mhtml``. After a full sweep this finds nothing
    new by construction, and is kept because it is the cheap incremental path:
    it re-reaches a series' new season without sweeping 41,000 ids again.
    """
    fmt = fmt or config.FORMAT
    found: dict[int, dict] = {}
    webnames: set[str] = set()

    # The manifest answers this without touching a single .json.gz. It is built
    # on demand, so the first format to ask pays the parse and the rest are free.
    man = build_manifest(workers=workers)
    for rec in man["tournaments"].values():
        if not rec or fmt not in rec.get("formats", {}):
            continue
        info = {k: rec[k] for k in
                ("tourn_id", "name", "webname", "start", "season", "city", "state")}
        info["events"] = rec["formats"][fmt]
        info["source"] = "cache"
        found[info["tourn_id"]] = info
        if info["webname"]:
            webnames.add(info["webname"])
    log.info("cache holds %d tournaments with %s events", len(found), fmt)

    if expand and webnames:
        log.info("fetching prior-edition indexes for %d series ...", len(webnames))
        fetch.prefetch_past(webnames, workers=workers, refresh=refresh)
        candidates: dict[int, str] = {}
        for webname in sorted(webnames):
            for tid in past_editions(webname):
                if tid not in found:
                    candidates.setdefault(tid, webname)
        log.info("downloading %d prior editions ...", len(candidates))
        fetch.prefetch(candidates, workers=workers, on_done=_progress("history"))
        for tid, webname in sorted(candidates.items()):
            info = inspect(tid, refresh=False, fmt=fmt)
            if info:
                info["source"] = f"past:{webname}"
                found[info["tourn_id"]] = info
        log.info("after historical expansion: %d tournaments", len(found))

    return sorted(found.values(), key=lambda r: (r["start"] or "", r["tourn_id"]))


# --- orchestration -----------------------------------------------------------

def _progress(label: str):
    def cb(done: int, total: int) -> None:
        if done % 25 == 0 or done == total:
            log.info("  %s %d/%d", label, done, total)
    return cb


def discover(
    refresh: bool = False, expand: bool = True, workers: int = WORKERS,
    fmt: str | None = None, from_cache: bool = False,
) -> list[dict]:
    """Return every tournament in ``fmt`` we can find, all seasons.

    Downloading dominates the runtime, so each phase prefetches its whole batch
    concurrently and only then inspects the results from cache.

    The three network sources below are all NPDL artefacts - the league's
    sanctioned-tournament calendar, the two Tabroom circuits its rankings run
    off, and its rankings workbooks - so they define parli's universe and
    nothing else. LD, PF and policy have no equivalent single authority, so they
    discover from the cache instead. Giving them a network universe of their own
    is a scope decision, not a code one; see ``discover_cached``.
    """
    fmt = fmt or config.FORMAT
    if fmt != config.DEFAULT_FORMAT or from_cache:
        # Parli reaches here only when asked to. Its calendar-seeded universe is
        # a real editorial judgement - the NPDL's own list of what counted - and
        # the whole cache is a different, larger question. Both are wanted, and
        # they are not in conflict: build wide, then `scope --apply` narrows the
        # database back to the ranking-counted set whenever that is the question.
        return discover_cached(
            fmt, expand=expand, workers=workers, refresh=refresh)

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
