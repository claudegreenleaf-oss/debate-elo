"""Shared paths, constants and tunables."""
from __future__ import annotations

import os
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = Path(os.environ.get("NPDL_ELO_DATA", ROOT / "data"))
CACHE = DATA / "cache"
DB_PATH = DATA / "npdl.sqlite"
REPORTS = ROOT / "reports"

for _p in (DATA, CACHE, REPORTS):
    _p.mkdir(parents=True, exist_ok=True)

# --- Tabroom endpoints -------------------------------------------------------
# download_data.mhtml is the only bulk-public Tabroom surface: one request returns
# the entire tournament (entries, rounds, ballots, results) as JSON. Tabroom now
# gates the HTML pages (fields/pairings) behind a login specifically because of
# scrapers, so we deliberately use this endpoint and cache every response.
TAB_DUMP = "https://www.tabroom.com/api/download_data.mhtml?tourn_id={tourn_id}"
TAB_PAST = "https://www.tabroom.com/index/tourn/past.mhtml?webname={webname}"
TAB_CIRCUIT = "https://www.tabroom.com/index/circuit/index.mhtml?circuit_id={circuit_id}"
TAB_TOURN_URL = "https://www.tabroom.com/index/tourn/index.mhtml?tourn_id={tourn_id}"

# NPDL publishes its sanctioned-tournament calendar as an embedded Google Sheet.
NPDL_CALENDAR_PAGE = "https://www.parliamentarydebate.org/tournament-calendar"
GSHEET_CSV = "https://docs.google.com/spreadsheets/d/{key}/gviz/tq?tqx=out:csv&gid={gid}"
# The calendar workbook keeps one tab per season, so it is a multi-year record
# of NPDL sanctioning rather than a snapshot of the current year.
GSHEET_TABS = "https://docs.google.com/spreadsheets/d/{key}/htmlview"

# Circuits whose calendars feed the NPDL national ranking.
#   179 = National Parliamentary Debate League
#   107 = California parli (CHSSA leagues feeding NPDL)
NPDL_CIRCUITS = (179, 107)

# --- Politeness --------------------------------------------------------------
# Requests run concurrently across WORKERS threads but share one global token
# bucket, so raising the worker count never raises the load Tabroom sees beyond
# RATE_LIMIT requests per second.
WORKERS = int(os.environ.get("NPDL_ELO_WORKERS", "8"))
RATE_LIMIT = float(os.environ.get("NPDL_ELO_RATE", "5.0"))  # requests per second
REQUEST_DELAY = 1.0 / RATE_LIMIT if RATE_LIMIT > 0 else 0.0
USER_AGENT = os.environ.get(
    "NPDL_ELO_UA",
    "npdl-elo/1.0 (research project; contact via github.com/claudegreenleaf-oss)",
)

# --- Event classification ----------------------------------------------------
# Tournament event naming on Tabroom is wildly inconsistent across years:
#   "Open Parli", "Parli (Open)", "Open Parliamentary", "Varsity Parliamentary",
#   abbrs "PAR", "OParli", "Open", "Nov"...
# Positive match on the event name is the reliable signal; abbreviations alone
# are ambiguous (a bare "Open" at Yale means Open LD, not parli).
PARLI_NAME_RE = re.compile(
    r"\b(parli|parly|parliamentary|npda|npdl|british\s+parl|worlds?\s+school)",
    re.I,
)
PARLI_ABBR_RE = re.compile(r"^(n?o?v?parli|par|npda|bp|wsd)", re.I)

# Non-parli debate events that must never be swept in.
EXCLUDE_NAME_RE = re.compile(
    r"\b(lincoln|douglas|\bl-?d\b|public\s+forum|\bpu\s*fo\b|\bpf\b|policy|\bcx\b|congress|"
    r"student\s+congress|extemp|oratory|interp|speech|declamation|impromptu|"
    r"big\s*questions|world\s+schools\s+debate\s+academy)",
    re.I,
)

DIVISION_PATTERNS = (
    ("novice", re.compile(r"\b(novice|nov|beginner|rookie)\b", re.I)),
    ("jv", re.compile(r"\b(jv|junior\s*varsity)\b", re.I)),
    ("middle", re.compile(r"\b(middle\s*school|ms|junior\s*high)\b", re.I)),
    ("open", re.compile(r"\b(open|varsity|championship|champ|gold)\b", re.I)),
)


def classify_event(name: str | None, abbr: str | None, etype: str | None) -> str | None:
    """Return a division tag if this event is parliamentary debate, else None."""
    if (etype or "").lower() != "debate":
        return None
    name = (name or "").strip()
    abbr = (abbr or "").strip()
    if EXCLUDE_NAME_RE.search(name):
        return None
    is_parli = bool(PARLI_NAME_RE.search(name)) or bool(PARLI_ABBR_RE.match(abbr))
    if not is_parli:
        return None
    for tag, pat in DIVISION_PATTERNS:
        if pat.search(name) or pat.search(abbr):
            return tag
    return "open"


def season_of(start: str | None) -> int | None:
    """Debate seasons run Aug->Jul; label by the starting calendar year."""
    if not start:
        return None
    try:
        year, month = int(start[:4]), int(start[5:7])
    except (ValueError, TypeError):
        return None
    return year if month >= 8 else year - 1
