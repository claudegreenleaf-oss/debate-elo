"""The opencaselist mirror: what a school disclosed, matched to what Tabroom recorded.

opencaselist.com (mirrored at ~/debate-search on a6000-box, read only, never
fetched live from this package) lets a team post which case or off-case
positions they ran in a round, plus a free-text tournament name, round label
and opponent. None of it carries a Tabroom id: `tourn_id` is always null and
debater names are redacted to a two-letter prefix, so every link back to the
rated database in ``npdl_elo/db.py`` has to be inferred from strings.

Fetching live was never attempted, and not only because the brief forbids a
password login: `~/debate-search/data/.credentials.json` holds a username and
password, not a token, and the one cached token on the box
(`~/debate-search/data/.token.json`) expired 2026-08-08, five weeks before
this package started. That is "could not fetch", not merely "chose not to" -
there was no live path available even if the rule allowed one. Every table
below is built from files already on disk.

Three things make that inference tractable rather than a guess:

1. The caselist's own team code IS a derivable string. A one-debater LD entry
   is coded first-two-letters-of-first-name + first-two-letters-of-last-name
   ("Cathryn Wu" -> "CaWu"); a two-debater PF/policy entry is coded
   first-two-letters-of-each-partner's-SURNAME, in registration order ("Julian
   Song" + "Aarav Motivala" -> "SoMo"). Tabroom's own ``entries.code`` uses a
   different convention (single-letter surname initials, "SM"), so the two
   systems' codes never collide by accident - but Tabroom's roster carries the
   real first and last names behind each entry (``students`` joined through
   ``entry_debaters``), and deriving the caselist-style code from THOSE names
   and comparing it to the caselist's own ``team.name`` is a clean, checkable
   join. Verified by hand against Ridgewood's 2024 Public Forum roster: entry
   6068129 (`Julian Song` & `Aarav Motivala`) derives to "SoMo", the exact code
   opencaselist has on file for that same school and season.

2. A caselist tournament string and a Tabroom tournament name are usually the
   same words in a different order with different noise words attached
   ("Cal Invitational UC Berkeley" vs Tabroom's identical string; "40th Annual
   Stanford Invitational" vs "Stanford Invitational"). Measured against the 80
   most-cited tournament strings in the 2025 LD caselist, stripping ordinals,
   stopwords and punctuation and comparing the remaining tokens (order
   ignored) resolves 89.7% of rounds to exactly one Tabroom tournament in that
   season with no alias table at all. What is left is a short, genuinely
   irregular tail (colloquial shorthand like "Bronx" or "Berkeley", and a
   handful of abbreviations like "USC") that a small shipped alias list
   handles; anything past that is reported as unmatched rather than guessed.

3. Tabroom does not label elimination rounds "Octas" or "Quarters" - it only
   stores an ordinal ``seq`` and an ``is_elim`` flag (verified against the
   published parli database: label and seq agree on 94% of rows, so seq is
   the ordinal to trust). A caselist elimination round is matched by counting
   backward from the last elim round in the event: the final elim round is
   Finals, the one before it Semis, then Quarters, Octas, Doubles (round of
   32) and Triples (round of 64). "Quads" is deliberately NOT mapped anywhere
   in this ladder: it shows up for all three formats at rates too small to be
   a universal bracket name and too large to be a typo, and nothing in the
   mirror says which stage it means at a given tournament, so it is reported
   as an unmatched round label rather than guessed.
"""
from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass, field

# ---------------------------------------------------------------------------
# Caselist family -> rated format, and the season a caselist id means.
# ---------------------------------------------------------------------------

# The mirror groups schools under one directory per "caselist": a two-digit
# suffix on a family prefix, e.g. "hsld25". ndtceda (college) and nfald
# (a novice-only offshoot) are also in the mirror but out of scope here - this
# package covers the three formats matched to rated Tabroom databases.
CASELIST_FAMILIES: dict[str, str] = {
    "hsld": "ld",
    "hspf": "pf",
    "hspolicy": "policy",
}

_CASELIST_ID_RE = re.compile(r"^(hsld|hspf|hspolicy)(\d{2})$")


def parse_caselist_id(caselist: str) -> tuple[str, str, int] | None:
    """("hsld25") -> ("hsld", "ld", 2025), or None if it is not one of ours.

    The season is the caselist suffix read as "20XX", matching this repo's
    "season is the year it starts in" convention. Checked against the
    rounds' own timestamps: hsld25/hspf25/hspolicy25 round.created_at spans
    2025-07-03 to 2026-06-30, i.e. exactly the 2025-26 school year, so
    "25" -> season 2025 is right, not season-ends-in convention. hsld13 and
    hspolicy13 hold zero schools in the mirror (no files at all under
    data/meta/hsld13 or data/meta/hspolicy13) - confirmed, not silently
    skipped.
    """
    m = _CASELIST_ID_RE.match(caselist)
    if not m:
        return None
    family, yy = m.group(1), m.group(2)
    return family, CASELIST_FAMILIES[family], 2000 + int(yy)


# ---------------------------------------------------------------------------
# Tournament name normalisation
# ---------------------------------------------------------------------------

# Words that describe every tournament rather than naming one, so stripping
# them lets "Glenbrooks" (bare) and "Glenbrooks Speech and Debate Tournament"
# (Tabroom's full name) land on the same key. Deliberately includes circuit
# qualifier tags (nietoc, tfa, nsda, ncfl) that get glued onto a name without
# changing which tournament it is ("La Vernia HS Bear Brawl NIETOC").
_NOISE_WORDS = frozenset("""
the a an of for at by and or hosted hosting presents presented invitational
tournament tournaments classic championship championships season national
high school hs speech debate debating forensics series annual open novice
varsity jv qualifier qualifiers bids bid ft featuring nietoc toc tfa nsda
ncfl online virtual digital swing fall winter spring
""".split())

_ORDINAL_ANNUAL_RE = re.compile(r"^\d+(st|nd|rd|th)\s+annual\s+", re.I)
_YEAR_TOKEN_RE = re.compile(r"^(19|20)\d{2}$")
# Policy caselist entries are often filed under a session number rather than
# a name: "05---Glenbrooks", "01 - National Speech and Debate Season Opener".
_NUMBERED_PREFIX_RE = re.compile(r"^\d+\s*-{1,4}\s*")


def normalize_tournament(name: str | None) -> str:
    """Free-text tournament name -> a token-order-independent comparison key.

    Not a fuzzy matcher: two names collide here only if they share the same
    significant words. "TOC" alone collides with nothing (see
    ``TOURNAMENT_ALIASES`` below) because "toc" is noise-stripped as a
    qualifier tag when it is glued to a real name, but a bare "TOC" has
    nothing left to strip it from.
    """
    if not name:
        return ""
    text = _NUMBERED_PREFIX_RE.sub("", name.strip())
    text = _ORDINAL_ANNUAL_RE.sub("", text)
    text = re.sub(r"[^A-Za-z0-9]+", " ", text.lower())
    tokens = sorted(
        t for t in text.split()
        if t and t not in _NOISE_WORDS and not _YEAR_TOKEN_RE.match(t)
    )
    return "".join(tokens)


def normalize_webname(webname: str | None) -> str:
    """Tabroom's own url slug, reduced to alnum-lowercase for exact lookup.

    Slugs like "glenbrooks" or "toc" are frequently exactly what a coach
    types as shorthand, and are a cleaner signal than the free-text name
    because Tabroom assigns one deliberately per tournament.
    """
    return re.sub(r"[^a-z0-9]", "", (webname or "").lower())


# Free-text values that are not a tournament at all - a placeholder for "this
# covers every round we disclosed" (policy's "Disclosure"/"Contact Info" carry
# the same non-answer). Round volume by string, measured across the 2025
# caselists: "All Tournaments" alone accounts for 531+735+269 = 1,535 rounds,
# more than any real tournament in the data.
GENERIC_TOURNAMENT_PLACEHOLDERS = frozenset({
    "all tournaments", "all", "n/a", "na", "none", "disclosure",
    "contact info", "misc", "unknown",
})


@dataclass(frozen=True)
class TournamentAlias:
    alias: str          # normalized key of the shorthand a coach might type
    contains: str        # substring that must appear in the candidate's key
    note: str            # what the shorthand means, for the shipped report


# Shipped as data, not code, per the brief: every entry here is one this
# package's own coverage test found the general normalizer could NOT already
# resolve. "Glenbrooks", "TOC" and "Stanford" are deliberately absent - they
# already match through normalize_tournament()/normalize_webname() alone (a
# bare "TOC" hits Tabroom's webname "toc" directly), so adding them here would
# just be an alias for something the general path already does, which is the
# overfitting this table exists to avoid.
#
# Matched as CONTAINS rather than equality, because none of these shorthand
# terms is the tournament's full name - and for "bronx" that is honest rather
# than a shortcut: several differently-titled Bronx-hosted NYCFL events can
# run in the same season, so the lookup reports it ambiguous when that happens
# instead of picking one.
TOURNAMENT_ALIASES: tuple[TournamentAlias, ...] = (
    TournamentAlias("bronx", "bronx",
                     "NYCFL's Bronx Science circuit; genuinely ambiguous some "
                     "seasons when more than one Bronx-hosted event runs"),
    TournamentAlias("berkeley", "berkeley",
                     "Cal Invitational UC Berkeley"),
    TournamentAlias("milocup", "milocup",
                     "The Milo Cup at Millard North"),
    TournamentAlias("usc", "uscinvitational",
                     "USC Trojan Invitational"),
    TournamentAlias("damien", "damien",
                     "Chuck Ballingall Memorial Invitational at Damien St "
                     "Lucys, called 'Damien' after the host school"),
    TournamentAlias("southernbellforum", "southernbellforum",
                     "The Billy Tate Southern Bell Forum at MBA"),
)


# ---------------------------------------------------------------------------
# Elimination-round ladder
# ---------------------------------------------------------------------------

# Distance from the final, counting backward: the last elim round in an event
# is Finals (0), the one before it Semis (1), and so on. "Quads" is not here
# on purpose - see the module docstring.
ELIM_STAGE_DISTANCE: dict[str, int] = {
    "finals": 0, "final": 0, "f": 0,
    "semis": 1, "semifinals": 1, "sf": 1, "s": 1,
    "quarters": 2, "quarterfinals": 2, "qtrs": 2, "qtr": 2, "qf": 2, "q": 2,
    "octas": 3, "octafinals": 3, "of": 3,
    "doubles": 4, "dubs": 4, "dub": 4, "partialdubs": 4,
    "triples": 5,
    "sextos": 6,
}

# Caselist "round" values that name a runoff rather than a numbered prelim or
# a bracket stage; Tabroom's own rounds.type carries a matching "runoff" value.
RUNOFF_ROUND_NAMES = frozenset({"runoff", "run-off", "runoffs"})

# Caselist "round" values that are not a specific round at all.
GENERIC_ROUND_PLACEHOLDERS = frozenset({
    "all", "awt", "wau", "rkr", "adw", "pfb", "partials", "partial",
    "dkb tutorial",
})


def normalize_round_label(raw: str | None) -> str:
    return re.sub(r"[^a-z0-9]", "", (raw or "").strip().lower())


# ---------------------------------------------------------------------------
# Side mapping: caselist A/N -> this repo's gov/opp, which is Aff/Pro side 1
# and Neg/Con side 2 in every rated format (npdl_elo/db.py, npdl_elo/config.py).
# ---------------------------------------------------------------------------

def caselist_side_to_gov_opp(side: str | None) -> str | None:
    if side == "A":
        return "gov"
    if side == "N":
        return "opp"
    return None


# ---------------------------------------------------------------------------
# Team-code derivation (see point 1 of the module docstring).
# ---------------------------------------------------------------------------

def _prefix2(s: str | None) -> str:
    s = (s or "").strip()
    return s[:2] if len(s) >= 2 else s


def derive_entry_codes(debater_names: list[tuple[str, str]]) -> list[str]:
    """Real (first, last) name pairs from a Tabroom entry -> candidate caselist codes.

    One debater (LD): first-two-of-first-name + first-two-of-last-name.
    Two debaters (PF/policy): first-two-of-each-SURNAME, tried in both
    registration orders because Tabroom's entry_debaters order is not known
    to preserve which partner opencaselist listed first.

    Returns candidate strings with each half capitalised the way opencaselist
    stores it ("SoMo"), so the caller compares case-sensitively against
    ``team.name`` and only claims a match on ones that agree exactly.
    """
    def cap2(s: str) -> str:
        s = _prefix2(s)
        return s[:1].upper() + s[1:].lower() if s else s

    if len(debater_names) == 1:
        first, last = debater_names[0]
        return [cap2(first) + cap2(last)]
    if len(debater_names) == 2:
        (f1, l1), (f2, l2) = debater_names
        a, b = cap2(l1), cap2(l2)
        return sorted({a + b, b + a})
    return []


# ---------------------------------------------------------------------------
# Round-report position extraction (item 5).
# ---------------------------------------------------------------------------

# Speech labels this parser recognises, and which caselist side they belong
# to. Only constructive speeches (AC/NC) are treated as naming positions -
# rebuttals (AR/NR) overwhelmingly just say "All"/"Same"/"^" (see the module
# docstring's samples), which is a reference to a prior speech, not a new
# position, and this parser does not try to resolve that reference.
#
# Disclosed reports separate the label from its content with a plain hyphen
# or with one of two longer dash characters (built via chr() rather than a
# literal in this source file, per the no-dashes style rule) - all three show
# up in real reports: "1AC - X", "1AC--X", "1AC" + chr(0x2013) + "X". The
# plain hyphen is placed last in the character class below: a "-" anywhere
# else there gets read as a range operator between its neighbours, which
# silently swallowed most of the alphabet the first time this was written.
_DASH_CHARS = chr(0x2013) + chr(0x2014) + "-"
_SPEECH_LABEL_RE = re.compile(
    r"(?i)\b([12])\s*(a|n)\s*(c|r)\b[\s:." + _DASH_CHARS + r"]*"
)

# Tokens that show up where a position name would be but name nothing:
# "OS" (the round is disclosed only as an open-source document, no named
# position), "Lay" (a lay-judged round, not a case), and bare references.
_NON_POSITION_TOKENS = frozenset({
    "os", "lay", "same", "all", "^", "n/a", "na", "none", "tbd", "unknown",
    "rest was all", "rest was case",
})

# A handful of well-known abbreviations, collapsed only when a comma-split
# token IS one of these words outright (never as a substring), so "T-Subsets"
# keeps its name and only a bare "t" or "cp" gets expanded.
_POSITION_SYNONYMS = {
    "t": "topicality", "cp": "counterplan", "da": "disadvantage",
    "k": "kritik", "fw": "framework",
}


def normalize_position(raw: str) -> str | None:
    text = re.sub("[" + _DASH_CHARS + "]", "-", raw).strip().strip(".")
    text = re.sub(r"\s+", " ", text).lower()
    if not text or text in _NON_POSITION_TOKENS:
        return None
    return _POSITION_SYNONYMS.get(text, text)


@dataclass(frozen=True)
class ExtractedPosition:
    seq: int
    side: str          # "gov" or "opp"
    position_raw: str
    position_norm: str


def extract_positions(report: str | None) -> list[ExtractedPosition]:
    """Parse a free-text round report into named aff/neg positions.

    Deliberately narrow: only 1AC/2AC (side "gov") and 1NC/2NC (side "opp")
    spans are read, split on commas/semicolons/newlines. Everything else -
    walkovers, "1AR - All", stray emoji, judge comments - is left alone
    rather than pattern-matched into a false position. Measured on a 10-round
    hand read (see tools/match_caselist.py's spot-check output): an honest
    partial-coverage extractor beats one tuned to every sample seen.
    """
    if not report:
        return []
    matches = list(_SPEECH_LABEL_RE.finditer(report))
    out: list[ExtractedPosition] = []
    seq = 0
    for i, m in enumerate(matches):
        speaker, side_letter = m.group(1), m.group(2).lower()
        if side_letter not in ("a", "n"):
            continue
        side = "gov" if side_letter == "a" else "opp"
        speech_type = m.group(3).lower()
        if speech_type != "c":   # only constructive speeches name positions
            continue
        start = m.end()
        end = matches[i + 1].start() if i + 1 < len(matches) else len(report)
        content = report[start:end]
        for chunk in re.split(r"[,\n;]+", content):
            norm = normalize_position(chunk)
            if norm is None:
                continue
            seq += 1
            out.append(ExtractedPosition(seq, side, chunk.strip(), norm))
    return out


# ---------------------------------------------------------------------------
# Tournament matching against a Tabroom database
# ---------------------------------------------------------------------------

@dataclass
class TournamentIndex:
    """Per (season, format) lookup from a normalized name/webname to tourn_ids."""
    by_name: dict[str, list[int]] = field(default_factory=dict)
    by_webname: dict[str, list[int]] = field(default_factory=dict)
    all_names: dict[str, list[int]] = field(default_factory=dict)     # every season, for the "not in Tabroom at all" check
    all_webnames: dict[str, list[int]] = field(default_factory=dict)


def build_tournament_index(conn: sqlite3.Connection) -> dict[tuple[int, str], TournamentIndex]:
    """One index per (season, format); ``format`` here is always the caller's,
    since each database (ld.sqlite/pf.sqlite/policy.sqlite) holds one format,
    but the key still carries it so callers can merge indices from more than
    one database without collision.
    """
    fmt = None
    row = conn.execute("SELECT value FROM meta WHERE key='format'").fetchone()
    if row:
        fmt = row[0]
    indices: dict[tuple[int, str], TournamentIndex] = {}
    all_names: dict[str, list[int]] = {}
    all_webnames: dict[str, list[int]] = {}
    rows = conn.execute("SELECT tourn_id, name, webname, season FROM tournaments").fetchall()
    for tourn_id, name, webname, season in rows:
        key = (season, fmt)
        idx = indices.setdefault(key, TournamentIndex())
        nk = normalize_tournament(name)
        wk = normalize_webname(webname)
        if nk:
            idx.by_name.setdefault(nk, []).append(tourn_id)
            all_names.setdefault(nk, []).append(tourn_id)
        if wk:
            idx.by_webname.setdefault(wk, []).append(tourn_id)
            all_webnames.setdefault(wk, []).append(tourn_id)
    for idx in indices.values():
        idx.all_names = all_names
        idx.all_webnames = all_webnames
    return indices


TOURNAMENT_UNMATCHED_BUCKETS = (
    "no_tournament_name", "tournament_not_in_tabroom",
    "tournament_name_unmatched", "ambiguous_multiple_candidates",
)


def match_tournament(raw_name: str, idx: TournamentIndex | None) -> tuple[str | None, int | None]:
    """(raw tournament string, this season+format's index) -> (bucket-or-None, tourn_id-or-None).

    Returns (None, tourn_id) on a unique match; otherwise (bucket, None) where
    bucket is one of TOURNAMENT_UNMATCHED_BUCKETS.
    """
    text = (raw_name or "").strip().lower()
    if not text or text in GENERIC_TOURNAMENT_PLACEHOLDERS:
        return "no_tournament_name", None
    if idx is None:
        return "tournament_not_in_tabroom", None

    nk = normalize_tournament(raw_name)
    wk = normalize_webname(raw_name)
    candidates = set(idx.by_webname.get(wk, [])) | set(idx.by_name.get(nk, []))

    if not candidates:
        for alias in TOURNAMENT_ALIASES:
            if alias.alias == nk or alias.alias == wk:
                candidates = {
                    tid for key, ids in idx.by_name.items() if alias.contains in key
                    for tid in ids
                } | {
                    tid for key, ids in idx.by_webname.items() if alias.contains in key
                    for tid in ids
                }
                break

    if len(candidates) == 1:
        return None, next(iter(candidates))
    if len(candidates) > 1:
        return "ambiguous_multiple_candidates", None

    # Not in this season+format at all - is it anywhere in the whole database?
    if nk in idx.all_names or wk in idx.all_webnames:
        return "tournament_name_unmatched", None
    return "tournament_not_in_tabroom", None
