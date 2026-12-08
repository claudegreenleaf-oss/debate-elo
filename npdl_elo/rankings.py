"""The NPDL's own National Rankings workbooks - one per season.

These are the authoritative record of which tournaments actually counted toward
the NPDL rankings, and they also name the teams: school plus both partners'
surnames, with a first initial added wherever the league needed to tell two
people apart. That makes them useful twice over - for scoping the dataset, and
for putting real names on Tabroom's anonymous speaker ids.

What each season's workbook actually provides differs, and the difference
matters:

======== ==================================================================
Season   Tournament scope available
======== ==================================================================
2023-25  A dedicated tournament tab listing every counted tournament with a
         direct Tabroom link - exact ids, no guessing.
2020-22  No tournament tab, but the team matrix carries tournament *names*
         as column headers, which can be matched back to Tabroom.
2017-19  Nothing. The league left those columns unlabelled, so the workbook
         cannot say which tournaments counted.
======== ==================================================================
"""
from __future__ import annotations

import csv
import io
import logging
import re
from collections import defaultdict

from . import fetch

log = logging.getLogger(__name__)

# Season -> Google Sheets key, from parliamentarydebate.org/rankings and
# /historical-rankings. Seasons are labelled by their starting year.
SEASON_SHEETS = {
    2025: "1oz6E9Bxw7d__DmNWJykS3VcRvJivffX7y_Jqtw7YxcU",
    2024: "159edxs16Q3WCVcL8Tz4lcCas1k7DSS-WDhYBv1U8C-A",
    2023: "1PPA7iMBO-EHl5SSuW_61iS0baX0tSd5Yr-CRzRfCc3M",
    2022: "1LVE1VehEpm9hL2flv3NK4fboXm-NlbbC1vidaG6wnCg",
    2021: "1sJb32xvhPzjcUXZKdVJn9fWkeF8zatKcUcF1Hokxh1U",
    2020: "15Z6W_0REsX6x8Eboy8T3NlVKEGYDKSZtKIpLy0cZHcQ",
    # These two were swapped until September 2026. The workbook whose #1 is
    # Bonet and Yuan (Campolindo, graduated 2019) is the 2018-19 season, and
    # the one led by Bodnick and Nori is 2019-20; 90 of the top-100 pairs in
    # each matched site partnerships in the other year. Ratings never read
    # these (surname_index ignores season), but tools/elite_vs_npdl.py did.
    # The cache files are named by season, so a cache that predates the swap
    # has to have its rank_2018_* and rank_2019_* files exchanged too.
    2019: "1RwMr4RrGByPYtPrWjaAmN0wd2ODWOTfvPOLDZkV3mrI",
    2018: "1cgAvPfkDpB4I8pj0zkAL11uGx0vUFP74jSxWwS4Agbc",
    2017: "1YuAUTZnyx03UfpzgxcrzJJ4dyW4nqv7iJMRfFh80QFY",
}

CSV_URL = ("https://docs.google.com/spreadsheets/d/{key}/gviz/tq"
           "?tqx=out:csv&gid={gid}&headers={headers}")

TOURNEY_TAB = "751701561"   # the tournament list, 2023-24 onward
MATRIX_TAB = "510724239"    # team x tournament matrix, through 2022-23
TOURN_ID_RE = re.compile(r"tourn_id=(\d+)")

# Matrix layout: rank, school, partner 1, partner 2, points, unique points,
# region, then two columns per tournament (result code, then points).
MATRIX_FIRST_TOURNEY_COL = 7

# Header labels in the matrix that are bookkeeping, not tournaments.
NOT_A_TOURNAMENT = re.compile(
    r"^(check for duplicates|3/1|3/1 rank|rank|region|area|total|points|"
    r"unique|notes?|sum|count|max|min|\d+/\d+)\s*\d*$", re.I)


def _tab(season: int, gid: str, headers: int = 1, refresh: bool = False,
         verify: bool = True) -> list[list[str]]:
    key = SEASON_SHEETS.get(season)
    if not key:
        return []
    # Google silently serves the *first* sheet when an unknown gid is asked
    # for, which would quietly parse one season's tab as another's layout.
    if verify and gid not in sheet_tabs(season, refresh=refresh):
        return []
    body = fetch.fetch_text(
        CSV_URL.format(key=key, gid=gid, headers=headers),
        f"rank_{season}_{gid}_{headers}.csv",
        refresh=refresh,
    )
    if not body:
        return []
    return list(csv.reader(io.StringIO(body)))


def sheet_tabs(season: int, refresh: bool = False) -> list[str]:
    key = SEASON_SHEETS.get(season)
    if not key:
        return []
    html = fetch.fetch_text(
        f"https://docs.google.com/spreadsheets/d/{key}/htmlview",
        f"rank_{season}_index.html", refresh=refresh,
    )
    return sorted(set(re.findall(r"gid=(\d+)", html or ""))) or ["0"]


# --- tournament scope --------------------------------------------------------

def tournament_rows(season: int, refresh: bool = False) -> list[dict]:
    """The counted-tournament list, where the workbook has one (2023-24 on)."""
    rows = _tab(season, TOURNEY_TAB, refresh=refresh)
    if not rows:
        return []
    header = [c.strip().lower() for c in rows[0]]
    if "tournament" not in header:
        return []
    idx = {name: i for i, name in enumerate(header) if name}

    def col(row, *names):
        for n in names:
            i = idx.get(n)
            if i is not None and i < len(row):
                return row[i].strip()
        return ""

    out = []
    for raw in rows[1:]:
        name = col(raw, "tournament")
        if not name:
            continue
        blob = " ".join(raw)
        m = TOURN_ID_RE.search(blob)
        out.append({
            "season": season,
            "name": name,
            "start": col(raw, "start date"),
            "end": col(raw, "end date"),
            "approval": col(raw, "approval"),
            "location": col(raw, "location"),
            "category": col(raw, "category"),
            "tourn_id": int(m.group(1)) if m else None,
        })
    return out


def tournament_names(season: int, refresh: bool = False) -> list[str]:
    """Tournament names from the matrix column headers (2020-21 .. 2022-23)."""
    rows = _tab(season, MATRIX_TAB, refresh=refresh)
    if not rows:
        return []
    names = []
    for i, cell in enumerate(rows[0]):
        if i < MATRIX_FIRST_TOURNEY_COL:
            continue
        label = cell.strip().strip("*").rstrip("\t").strip()
        if not label or NOT_A_TOURNAMENT.match(label):
            continue
        if label not in names:
            names.append(label)
    return names


def scope(season: int, refresh: bool = False) -> dict:
    """What the workbook can tell us about this season's tournament scope."""
    rows = tournament_rows(season, refresh=refresh)
    if rows:
        ids = {r["tourn_id"] for r in rows if r["tourn_id"]}
        return {"season": season, "kind": "ids", "rows": rows, "ids": ids,
                "names": [r["name"] for r in rows],
                "listed": len(rows), "linked": len(ids)}
    names = tournament_names(season, refresh=refresh)
    if names:
        return {"season": season, "kind": "names", "rows": [], "ids": set(),
                "names": names, "listed": len(names), "linked": 0}
    return {"season": season, "kind": "none", "rows": [], "ids": set(),
            "names": [], "listed": 0, "linked": 0}


def all_scopes(refresh: bool = False) -> dict[int, dict]:
    return {s: scope(s, refresh=refresh) for s in sorted(SEASON_SHEETS)}


# --- team composition --------------------------------------------------------

def _clean_name(value: str) -> str:
    return re.sub(r"\s+", " ", (value or "").replace("\t", " ")).strip().strip('"')


def teams(season: int, refresh: bool = False) -> list[dict]:
    """Every ranked team: school, both partners, region, points.

    Partner cells carry a first initial when the league needed to disambiguate
    ("J. Deutch", "R. C. Lee"), which is exactly the signal Tabroom's entry
    labels lack.
    """
    out: list[dict] = []
    seen: set[tuple] = set()

    def add(school, p1, p2, region="", points=None, rank=None):
        p1, p2, school = _clean_name(p1), _clean_name(p2), _clean_name(school)
        if not school or not (p1 or p2):
            return
        # Unordered: the newer workbooks list a team on a regional tab and
        # again on the Profiles tab with the partners the other way round,
        # which made 841 teams of 834 in 2025. The first sighting wins, and
        # the regional tabs come first.
        sig = (school.lower(), *sorted((p1.lower(), p2.lower())))
        if sig in seen:
            return
        seen.add(sig)
        out.append({"season": season, "school": school, "partner_1": p1,
                    "partner_2": p2, "region": _clean_name(region),
                    "points": points, "rank": rank})

    rows = _tab(season, MATRIX_TAB, refresh=refresh)
    if rows and len(rows[0]) > 4:
        header = [c.strip().lower() for c in rows[0]]
        if "partner 1" in header or "debater 1" in header:
            for raw in rows[1:]:
                if len(raw) < 4:
                    continue
                add(raw[1], raw[2], raw[3],
                    raw[6] if len(raw) > 6 else "",
                    raw[4] if len(raw) > 4 else None,
                    raw[0] if raw else None)

    # Newer workbooks drop the matrix and carry the same information across the
    # regional rank tables and the per-tournament ledger, so sweep every tab.
    if not out:
        for gid in sheet_tabs(season, refresh=refresh):
            rows = _tab(season, gid, refresh=refresh)
            if not rows:
                continue
            header = [c.strip().lower() for c in rows[0]]
            try:
                i_school = header.index("school")
            except ValueError:
                continue
            d1 = next((header.index(h) for h in ("debater 1", "partner 1")
                       if h in header), None)
            d2 = next((header.index(h) for h in ("debater 2", "partner 2")
                       if h in header), None)
            if d1 is None or d2 is None:
                continue
            i_region = header.index("region") if "region" in header else None
            i_pts = header.index("points") if "points" in header else None
            for raw in rows[1:]:
                if max(i_school, d1, d2) >= len(raw):
                    continue
                add(raw[i_school], raw[d1], raw[d2],
                    raw[i_region] if i_region is not None and i_region < len(raw) else "",
                    raw[i_pts] if i_pts is not None and i_pts < len(raw) else None)
    return out


def all_teams(refresh: bool = False) -> list[dict]:
    out = []
    for season in sorted(SEASON_SHEETS):
        out += teams(season, refresh=refresh)
    return out


def surname_index(refresh: bool = False) -> dict[tuple[str, str], set[str]]:
    """(school, bare surname) -> the initialled forms the NPDL used.

    ``("Menlo-Atherton", "deutch") -> {"J. Deutch"}`` lets an ambiguous Tabroom
    entry be resolved to a specific person.
    """
    idx: dict[tuple[str, str], set[str]] = defaultdict(set)
    for team in all_teams(refresh=refresh):
        for key in ("partner_1", "partner_2"):
            full = team[key]
            if not full:
                continue
            bare = full.split()[-1].lower()
            idx[(team["school"].lower(), bare)].add(full)
    return idx


# --- canonical schools -------------------------------------------------------

SCHOOL_TAB = "131979934"   # "Name / Short Name / Region", 2023-24 onward


def school_directory(refresh: bool = False) -> list[dict]:
    """The NPDL's own school list: full name, short name, and region.

    Tabroom school strings are whatever a coach typed at registration, so the
    same programme appears as "Cleveland", "Cleveland HS (OR)" and
    "Cleveland Independent". The league keeps a canonical list, which also
    carries the region each school competes in - a dimension Tabroom does not
    expose at all.
    """
    out: dict[str, dict] = {}
    for season in sorted(SEASON_SHEETS, reverse=True):
        rows = _tab(season, SCHOOL_TAB, refresh=refresh)
        if not rows:
            continue
        header = [c.strip().lower() for c in rows[0]]
        if "name" not in header:
            continue
        i_name = header.index("name")
        i_short = header.index("short name") if "short name" in header else None
        i_region = header.index("region") if "region" in header else None
        for raw in rows[1:]:
            if i_name >= len(raw) or not raw[i_name].strip():
                continue
            full = _clean_name(raw[i_name])
            short = _clean_name(raw[i_short]) if i_short is not None and i_short < len(raw) else ""
            region = _clean_name(raw[i_region]) if i_region is not None and i_region < len(raw) else ""
            key = full.lower()
            if key not in out:
                out[key] = {"name": full, "short": short or full, "region": region}
    return sorted(out.values(), key=lambda r: r["name"])


_SCHOOL_NOISE = re.compile(
    r"\b(high\s+school|highschool|high|school|academy|the|"
    r"independent|indep|hybrid|hs|jv|varsity|novice|team|debate|urban\s+debate\s+league|"
    r"udl|district)\b", re.I)

# Words that vary in spelling but still name the school, so they are FOLDED
# rather than dropped. Deleting them was quietly destructive: "prep" was noise,
# so "West Prep" reduced to "west" and became West High School, and "West
# County" did the same. Folding keeps "Bellarmine College Preparatory" and
# "Bellarmine College Prep" equal without making either of them "Bellarmine".
_SCHOOL_SYNONYMS = {"preparatory": "prep", "cnty": "county"}


def _school_tokens(name: str) -> list[str]:
    """The significant words of a school name, lowercased and de-punctuated."""
    text = re.sub(r"\([^)]*\)", " ", (name or "").lower())
    text = _SCHOOL_NOISE.sub(" ", text)
    return [_SCHOOL_SYNONYMS.get(t, t)
            for t in re.split(r"[^a-z0-9]+", text) if t]


def _school_key(name: str) -> str:
    return "".join(_school_tokens(name))


def _token_prefixes(tokens: list[str]) -> dict[str, int]:
    """Key of every leading run of whole words -> how many words it used.

    "Evergreen Valley High School" gives {"evergreen": 1, "evergreenvalley": 2},
    but "Westfield" gives only {"westfield": 1} - never "west". That distinction
    is the whole point: it is what lets the canonical "Evergreen Valley" absorb
    the spelling "Evergreen" without also absorbing Westfield, Western
    Washington and Westmoore into "West High School".
    """
    out, run = {}, ""
    for i, tok in enumerate(tokens):
        run += tok
        out.setdefault(run, i + 1)
    return out


# Words that describe a team rather than name a school, so a Tabroom string may
# carry them past the canonical name without becoming a different school:
# "Horace Mann Parliamentary Debate", "Lake Oswego Senior", "North Allegheny Sr".
_ROLE_WORDS = frozenset("""
    speech debate debating forensics parliamentary parli policy ld pf congress
    junior senior jr sr and of at for a an ind
""".split())


def _extras_are_harmless(extras: list[str], rec: dict) -> bool:
    """Is what the Tabroom string adds past the canonical name still that school?

    A trailing "Speech and Debate Team" is; a trailing proper noun usually is
    not, because it names a DIFFERENT school that merely starts the same way.
    "Berkeley Carroll" is not Berkeley High, "Hunter Middle" is not Hunter
    College High, "Columbia Secondary" is not Columbia Grammar, and "West
    Sylvan" is not West High - all four were being merged.

    The exception is a place name the directory itself carries, usually in the
    parenthetical the comparison key throws away. "Notre Dame San Jose" IS
    "Notre Dame High School (San Jose)", and "University HS - Fresno" is
    "University (Fresno)" while "University HS, Irvine" is a different school
    altogether - a distinction only the parenthetical can draw.
    """
    if not extras:
        return True
    known = set(re.split(r"[^a-z0-9]+",
                         f"{rec['name']} {rec['short']}".lower()))
    return all(t in _ROLE_WORDS or t in known for t in extras)


# The shortest directory key allowed to claim a longer Tabroom string. "west"
# and "cary" are real canonical keys, and at four characters they match far more
# than they should; six is where the damage stops in this data.
_MIN_STEM = 6
# The shortest Tabroom key allowed to match a longer canonical name. Tabroom
# truncates school names to six characters ("Cypres", "Tualat", "Stuyve"), which
# is the case this exists for; below five it is only ever matching an entry code.
_MIN_TRUNCATION = 5


_QUALIFIER_RE = re.compile(r"\(([^)]*)\)")


def _qualified_key(name: str) -> str | None:
    """``key@qualifier`` when the name carries a parenthetical, else None.

    The comparison key throws parentheticals away, which is right for "(2024)"
    or "(HS)" but destroys the only thing separating Cleveland (CA) from
    Cleveland (OR). Keeping a second, qualified key lets a Tabroom string that
    names its state be matched exactly while a bare one stays ambiguous.
    """
    quals = "".join(re.sub(r"[^a-z0-9]", "", q.lower())
                    for q in _QUALIFIER_RE.findall(name or ""))
    key = _school_key(name)
    return f"{key}@{quals}" if quals and key else None


def school_lookup(refresh: bool = False) -> dict[str, dict | None]:
    """Normalised key -> canonical school record, for matching Tabroom strings.

    A key claimed by two DIFFERENT schools maps to None rather than to one of
    them. Four keys are: the directory holds a Cleveland in California and one
    in Oregon, an Abraham Lincoln and a Lincoln, a Saint Mary's and a St.
    Mary's, and three Tafts - and the comparison key strips exactly the "(CA)"
    and "(OR)" that tell them apart. Keeping whichever sorted first meant every
    bare "Cleveland" in the data was quietly assigned to the Californian one,
    region included, and the Oregon spelling was then merged into it. The
    debaters are genuinely both (77 entries at Californian tournaments, 23 at
    Oregon ones), so no single answer is right and None is the honest one.

    A string that DOES name its state still resolves, through the qualified key.
    """
    index: dict[str, dict | None] = {}
    claims: dict[str, str] = {}
    for rec in school_directory(refresh=refresh):
        for variant in (rec["name"], rec["short"]):
            for key in (_school_key(variant), _qualified_key(variant)):
                if not key:
                    continue
                if claims.setdefault(key, rec["name"]) != rec["name"]:
                    index[key] = None           # two schools, one key
                else:
                    index.setdefault(key, rec)
    return index


def canonicalise(raw_name: str, index: dict[str, dict]) -> dict | None:
    """Best canonical match for a Tabroom school string, or None.

    A Tabroom string is often a prefix or an extension of the canonical one, and
    both directions have to be allowed - but a bare ``startswith`` in either
    direction is far too generous, and was quietly wrong in two ways:

    - **Extensions matched anything sharing a first word.** The canonical key
      for "West High School" is "west", so "Westfield", "Western Washington",
      "West Sylvan" and "Westfield/Watkinson" all became West High School - 155
      debaters filed under a school none of them attended, and the same fault
      put Berkeley Carroll into Berkeley High and Hunter Middle into Hunter
      College High. An extension now has to begin at a word boundary, the
      canonical stem has to be at least ``_MIN_STEM`` characters, and whatever
      the Tabroom string adds past the stem has to be harmless.
    - **Two-letter entry codes matched anything.** "AB" is a prefix of
      "abrahamlincoln", so the anonymised entry code AB resolved to Abraham
      Lincoln, AG to Aveson Global, AR to Archbishop Mitty, and so on down the
      alphabet. Truncations now need ``_MIN_TRUNCATION`` characters, which keeps
      Tabroom's own six-character cut ("Cypres", "Stuyve") and rejects the codes.

    What survives is what should: "Granite Bay HS Independent" -> "Granite Bay",
    "Evergreen" -> "Evergreen Valley", "Notre Dame San Jose", "Cypres".
    """
    if not raw_name:
        return None
    tokens = _school_tokens(raw_name)
    key = "".join(tokens)
    if not key:
        return None
    # A string that names its own state ("Cleveland HS (OR)") beats the bare
    # key, which several schools may answer to.
    qualified = _qualified_key(raw_name)
    if qualified and qualified in index:
        return index[qualified]
    if key in index:
        return index[key]                       # None when two schools claim it
    prefixes = _token_prefixes(tokens)
    best, best_len = None, 0
    for k, rec in index.items():
        if rec is None or "@" in k or len(k) <= best_len:
            continue
        used = prefixes.get(k)
        extension = (used is not None and len(k) >= _MIN_STEM
                     and _extras_are_harmless(tokens[used:], rec))
        truncation = len(key) >= _MIN_TRUNCATION and k.startswith(key)
        if extension or truncation:
            best, best_len = rec, len(k)
    return best
