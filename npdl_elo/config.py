"""Shared paths, constants and tunables."""
from __future__ import annotations

import os
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = Path(os.environ.get("NPDL_ELO_DATA", ROOT / "data"))
CACHE = DATA / "cache"
REPORTS = ROOT / "reports"

# Parliamentary debate was the original and only format, so its artefacts keep
# their original paths: data/npdl.sqlite, reports/, data/elo_params.json. The
# ~35 one-off scripts in tools/ hardcode those, and they are the evidence for
# findings the README cites, so they must keep resolving. Other formats get
# siblings underneath. See ``set_format`` and the accessors below.
DB_PATH = DATA / "npdl.sqlite"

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

# --- Formats -----------------------------------------------------------------
# Four formats are rated, each as its own independent pool. They are never
# pooled or compared: only ~10% of debaters appear in two of them, and the
# crossover is not random (double-entrants skew strong), so a bridge fitted on
# it would measure ambition rather than skill. Each format gets its own
# database, its own tuned parameters and its own leaderboards.
#
# ``sides`` names side 1 and side 2 for display. The database stores every
# match as gov_entry/opp_entry because that is what parli called them and ~35
# scripts in tools/ read those columns; gov == side 1 == aff == pro throughout.
FORMATS: dict[str, dict] = {
    "parli": {
        "label": "Parliamentary",
        "level": "high school",
        "team_size": 2,
        "sides": ("Government", "Opposition"),
        "side_abbr": ("Gov", "Opp"),
    },
    "ld": {
        "label": "Lincoln-Douglas",
        "level": "high school",
        "team_size": 1,
        "sides": ("Affirmative", "Negative"),
        "side_abbr": ("Aff", "Neg"),
    },
    "pf": {
        "label": "Public Forum",
        "level": "high school",
        "team_size": 2,
        "sides": ("Pro", "Con"),
        "side_abbr": ("Pro", "Con"),
    },
    "policy": {
        "label": "Policy",
        "level": "high school",
        "team_size": 2,
        "sides": ("Affirmative", "Negative"),
        "side_abbr": ("Aff", "Neg"),
    },
    # College parliamentary. Two separate national circuits that do not meet
    # each other and never meet high school.
    #
    # NOT RATED, on volume: Tabroom holds 27 APDA tournaments (3,231 matches)
    # and 58 NPDA (4,112), against 1,560 for high-school parli. Below roughly a
    # hundred tournaments a pool is too thin and too weakly connected for a
    # rating to mean much, and APDA's case is worse than the count suggests -
    # the circuit runs its own results system (results.apda.online, ~1,099
    # tournaments since 2004) and mostly tabs on mit-tab rather than Tabroom, so
    # what is here is a small and non-random slice rather than a small league.
    #
    # They are still CLASSIFIED, and that is the point of keeping them. `npda`
    # was a positive parli match from the first commit, and recognising it as
    # its own circuit is what keeps 1,790 college rounds out of the high-school
    # parli pool. Deleting these entries would silently put them back.
    "apda": {
        "label": "APDA (college)",
        "level": "college",
        "rated": False,
        "team_size": 2,
        "sides": ("Government", "Opposition"),
        "side_abbr": ("Gov", "Opp"),
    },
    "npda": {
        "label": "NPDA (college)",
        "level": "college",
        "rated": False,
        "team_size": 2,
        "sides": ("Government", "Opposition"),
        "side_abbr": ("Gov", "Opp"),
    },
}

COLLEGE_FORMATS = {k for k, v in FORMATS.items() if v["level"] == "college"}

# The formats that actually ship. A non-rated format can still be built and
# inspected via `--format`, so the volume judgement above stays re-measurable;
# it is simply not part of the default pipeline.
RATED_FORMATS = tuple(k for k, v in FORMATS.items() if v.get("rated", True))
MIN_TOURNAMENTS_TO_RATE = 100

DEFAULT_FORMAT = "parli"

# The active format. Set once by the CLI; everything downstream reads it
# through the accessors at the bottom of this module rather than importing a
# path constant, so that one flag redirects the whole pipeline.
FORMAT = os.environ.get("NPDL_ELO_FORMAT", DEFAULT_FORMAT)
if FORMAT not in FORMATS:
    raise ValueError(f"unknown format {FORMAT!r}; expected one of {sorted(FORMATS)}")

# --- Event classification ----------------------------------------------------
# Tournament event naming on Tabroom is wildly inconsistent across years:
#   "Open Parli", "Parli (Open)", "Open Parliamentary", "Varsity Parliamentary",
#   abbrs "PAR", "OParli", "Open", "Nov"...
# Positive match on the event *name* is the reliable signal; abbreviations alone
# are ambiguous, so they are only consulted when the name says nothing.
#
# An event belongs to at most one format, so these are tried in order and the
# first hit wins rather than each format deciding independently. Order matters
# only where vocabularies could collide - "British Parliamentary" must not be
# read as policy because it contains no policy token, and does not, but keeping
# one ordered table makes that property checkable instead of emergent.
FORMAT_NAME_RES: tuple[tuple[str, "re.Pattern[str]"], ...] = (
    # The college circuits are tried FIRST and are why `npda` no longer appears
    # in the parli pattern below. NPDA is the National Parliamentary Debate
    # *Association* - college - against NPDL, the high-school league; matching
    # it as parli put 1,790 college rounds from Rice, Western Washington and
    # Mercer into the high-school pool. Order is what keeps them apart.
    ("apda", re.compile(r"\bapda\b", re.I)),
    ("npda", re.compile(r"\b(npda|npte)\b", re.I)),
    # World Schools is NOT parli: three to five speakers a side, its own
    # circuit, and nothing the NPDL counts. It used to be listed here and put a
    # SoCal district WSD tournament and a Dallas middle-school league into the
    # parli pool; NON_FORMAT_RE now rejects it outright.
    ("parli", re.compile(
        r"\b(parli|parly|parliamentary|npdl|british\s+parl)", re.I)),
    ("ld", re.compile(r"\b(lincoln|lincoln[-\s]*douglas|l\.?d\.?)\b", re.I)),
    ("pf", re.compile(r"\b(public\s*forum|pu\s*fo|pufo|po\s*fo|p\.?f\.?)\b", re.I)),
    ("policy", re.compile(r"\b(policy|cross[-\s]*ex(?:amination)?|c\.?x\.?)\b", re.I)),
)

# Abbreviation cores, after any division prefix is stripped. Tabroom abbrs are
# things like "OPF", "VLD", "NCX", "JVParli" - a division letter or two glued to
# the format token. The unstripped abbr is matched first so that "NPDA" is not
# mistaken for a novice "PDA".
FORMAT_ABBR_CORES: tuple[tuple[str, "re.Pattern[str]"], ...] = (
    ("apda", re.compile(r"^apda\b", re.I)),
    ("npda", re.compile(r"^(npda|npte)\b", re.I)),
    ("parli", re.compile(r"^(parli|parly|par|npdl|pda|bp)\b", re.I)),
    ("ld", re.compile(r"^(ld|lnd|linc)\b", re.I)),
    ("pf", re.compile(r"^(pf|pufo|puf|pofo)\b", re.I)),
    ("policy", re.compile(r"^(cx|policy|poli|pol)\b", re.I)),
)

_DIV_PREFIX_RE = re.compile(
    r"^(?:novice|nov|jv|junior|open|var|varsity|middle|ms|champ|nv|n|j|o|v|c)[-_\s]?",
    re.I,
)

# --- what is out of scope entirely -------------------------------------------
# This project rates US *high-school* debate. Sweeping the whole Tabroom id
# space reaches two populations it must not mix in, neither of which existed in
# the NPDL calendar the classifier was originally written against.
#
# College debate is the dangerous one, because it shares this project's
# vocabulary. NPDA is the National Parliamentary Debate *Association* - the
# college body - against NPDL, the high-school league; CEDA and NFA-LD are
# college policy and college LD. An NPDA event was a positive parli match here
# from the beginning and stayed harmless only because the NPDL calendar never
# pointed at a college tournament. It does now.
# APDA, NPDA and NPTE are deliberately NOT here: they are rated, as their own
# college pools, so this pattern covers only the college formats that are not.
COLLEGE_RE = re.compile(
    r"\b(ceda|nfa[-\s]?ld|nfa\b|ipda|collegiate|intercollegiate|"
    r"college\s+(?:round\s+robin|nationals|open|parli|policy|ld))\b",
    re.I,
)

# Parliamentary debate is one game played on three circuits that never meet:
# high school (NPDL and friends), college APDA, and college NPDA. They share an
# event vocabulary - an APDA tournament calls its event "Parliamentary Debate" -
# so the circuit is decided by the tournament, not the event name, and an event
# may be reassigned within this family when the tournament says so. Nothing is
# ever reassigned across families: an LD event is never claimed by a parli one.
FORMAT_FAMILIES: dict[str, str] = {
    "parli": "parli", "apda": "parli", "npda": "parli",
    "ld": "ld", "pf": "pf", "policy": "policy",
}


def same_family(a: str | None, b: str | None) -> bool:
    if a is None or b is None:
        return False
    return FORMAT_FAMILIES.get(a) == FORMAT_FAMILIES.get(b)

# Detected on the tournament as a whole rather than per event: a college
# tournament's *other* events give it away even when one event is named
# ambiguously, and taking half a college tournament is worse than taking none.
# NOT the bare word "college": a large share of the best high-school
# tournaments are *hosted at* universities and carry their name. "Vassar College
# Invitational", "Harvard College Debating Union Season Opener" and "Jean Ward
# Invitational hosted by Lewis Clark College" are all high-school tournaments
# already in the parli dataset, and a bare match on "college" threw out all
# three. Only names that identify a college *organisation* count.
COLLEGE_TOURNAMENT_RE = re.compile(
    r"\b(ceda|npte|nfa[-\s]?ld|ipda|collegiate|intercollegiate|"
    r"npda\s+nationals?)\b",
    re.I,
)

# Only US high-school results are rated. Tabroom hosts GB, CA, IE, CN, MY, PH
# and AU tournaments whose circuits never meet the US ones, so including them
# would add debaters who are unrateable against the rest of the field.
ALLOWED_COUNTRIES = {"US", "", None}

# Debate-adjacent events that are none of the four formats and must never be
# swept in by a tournament-context fallback.
# Anchored with a trailing \w* rather than \b on the words that have longer
# forms. "\bextemp\b" does not match "Extemporaneous Debate" - the boundary
# falls inside the word - and that one silent miss let 8,826 Extemporaneous
# Debate matches into the parli database, NSDA Nationals among them. "congress"
# missed "Congressional Debate" and "interp" missed "Interpretation" the same
# way. Only words with a genuine longer form get the \w*; "spar" does not,
# because it would swallow Sparta.
NON_FORMAT_RE = re.compile(
    r"\b(congress\w*|student\s+congress\w*|senate|house|presiding\s+officer|"
    r"extemp\w*|orator\w*|interp\w*|speech|declamation|impromptu|spar|"
    r"big\s*questions?|mock\s*trial|worlds?\s+schools?\w*|\bwsdc?\b)\b",
    re.I,
)

# Some tournaments prefix the grade onto the event name - "10Parliamentary
# Debate", "11Policy", "10Public Forum". The digit runs straight into the word,
# so there is no word boundary for the format patterns to anchor on and the
# event classified as nothing at all. This affected parli before any of the
# other formats existed; stripping the prefix recovers ~28 events across the
# cache, in all four formats.
_GRADE_PREFIX_RE = re.compile(r"^\d{1,2}(?=[A-Za-z])")

DIVISION_PATTERNS = (
    ("novice", re.compile(r"\b(novice|nov|beginner|rookie)\b", re.I)),
    ("jv", re.compile(r"\b(jv|junior\s*varsity)\b", re.I)),
    ("middle", re.compile(r"\b(middle\s*school|ms|junior\s*high)\b", re.I)),
    ("open", re.compile(r"\b(open|varsity|championship|champ|gold)\b", re.I)),
)


def classify_format(name: str | None, abbr: str | None, etype: str | None) -> str | None:
    """Return which of the four formats this event is, or None.

    Only ``type == "debate"`` events are considered at all, which already drops
    speech and congress at most tournaments; ``NON_FORMAT_RE`` catches the ones
    Tabroom mislabels.
    """
    etype = (etype or "").lower()
    name = _GRADE_PREFIX_RE.sub("", (name or "").strip())
    abbr = _GRADE_PREFIX_RE.sub("", (abbr or "").strip())
    if etype == "wsdc":
        # Tabroom's World Schools event type is also what the CVFL sets on its
        # parli events, ballots and all. The name decides: "Parliamentary"
        # typed wsdc is parli, and a wsdc event that does not say so is World
        # Schools and is not rated.
        if not FORMAT_NAME_RES[2][1].search(name):
            return None
    elif etype != "debate":
        return None
    if NON_FORMAT_RE.search(name) or COLLEGE_RE.search(name):
        return None
    for fmt, pat in FORMAT_NAME_RES:
        if pat.search(name):
            return fmt
    if not abbr:
        return None
    stripped = _DIV_PREFIX_RE.sub("", abbr, count=1)
    for candidate in (abbr, stripped):
        if not candidate:
            continue
        for fmt, pat in FORMAT_ABBR_CORES:
            if pat.match(candidate):
                return fmt
    return None


def formats_named(text: str | None) -> set[str]:
    """Every format whose vocabulary appears in a piece of free text.

    Used on *tournament* names to decide whether a tournament unambiguously
    advertises one format, which is what licenses the unlabelled-event fallback
    in discovery. A tournament naming two formats ("CFL Parli and PF") licenses
    nothing.
    """
    text = _GRADE_PREFIX_RE.sub("", (text or "").strip())
    return {fmt for fmt, pat in FORMAT_NAME_RES if pat.search(text)}


def division_of(name: str | None, abbr: str | None) -> str:
    """Novice / jv / middle / open, defaulting to open when unmarked."""
    name = (name or "").strip()
    abbr = (abbr or "").strip()
    for tag, pat in DIVISION_PATTERNS:
        if pat.search(name) or pat.search(abbr):
            return tag
    return "open"


def classify_event(
    name: str | None, abbr: str | None, etype: str | None, fmt: str | None = None
) -> str | None:
    """Return a division tag if this event is in ``fmt``, else None.

    ``fmt`` defaults to the active format, so existing parli callers that pass
    three arguments keep their original meaning.
    """
    fmt = fmt or FORMAT
    if classify_format(name, abbr, etype) != fmt:
        return None
    return division_of(name, abbr)


# --- Per-format artefact paths -----------------------------------------------
# Parli resolves to the original locations so that tools/ and the published
# reports keep working untouched; every other format lands in a subdirectory.


def set_format(fmt: str) -> str:
    """Point the whole pipeline at one format. Returns the format set."""
    global FORMAT
    if fmt not in FORMATS:
        raise ValueError(f"unknown format {fmt!r}; expected one of {sorted(FORMATS)}")
    FORMAT = fmt
    data_dir().mkdir(parents=True, exist_ok=True)
    reports_dir().mkdir(parents=True, exist_ok=True)
    return FORMAT


def format_meta(fmt: str | None = None) -> dict:
    return FORMATS[fmt or FORMAT]


def data_dir(fmt: str | None = None) -> Path:
    fmt = fmt or FORMAT
    return DATA if fmt == DEFAULT_FORMAT else DATA / fmt


def reports_dir(fmt: str | None = None) -> Path:
    fmt = fmt or FORMAT
    return REPORTS if fmt == DEFAULT_FORMAT else REPORTS / fmt


def data_file(name: str, fmt: str | None = None) -> Path:
    """A per-format artefact under data/ (params, bundle, manifest)."""
    return data_dir(fmt) / name


def report_file(name: str, fmt: str | None = None) -> Path:
    return reports_dir(fmt) / name


def db_path(fmt: str | None = None) -> Path:
    """The database for one format.

    The HTTP cache is deliberately *not* per-format: it is keyed by tournament
    id and one dump carries every event at that tournament, so all four formats
    read the same 156 MB of cached JSON rather than four copies of it.
    """
    fmt = fmt or FORMAT
    return DATA / "npdl.sqlite" if fmt == DEFAULT_FORMAT else DATA / fmt / f"{fmt}.sqlite"


def season_of(start: str | None) -> int | None:
    """Debate seasons run Aug->Jul; label by the starting calendar year."""
    if not start:
        return None
    try:
        year, month = int(start[:4]), int(start[5:7])
    except (ValueError, TypeError):
        return None
    return year if month >= 8 else year - 1

_SCHOOL_KEY_RE = re.compile(r"[^a-z0-9]+")


def school_key(name: str) -> str:
    """Comparison form of a school name: case, spacing and punctuation removed.

    One school reaches us spelled several ways - "H.H. Dow", "HHDow", "H.HDow",
    "HH Dow" - because every tab room types it afresh. Anything that compares
    two schools for equality has to compare these, not the raw strings: the
    duplicate-account and transfer rules in `identity` do exactly that, and two
    records of one debater that disagree only on a hyphen never merged.
    """
    return _SCHOOL_KEY_RE.sub("", (name or "").lower())
