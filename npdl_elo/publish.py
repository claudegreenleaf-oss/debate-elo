"""Turn the raw ingest into a clean, directly queryable database.

`build` produces normalised but *raw* tables - they still carry Tabroom's
inconsistencies, and the ratings live only in Python. This module does the last
mile:

* a cleaning pass that quarantines the rows which should not be trusted,
* materialised ``debater_ratings`` / ``debater_speaks`` / ``partnerships``
  tables, so ratings can be queried in plain SQL,
* readable views that join the ids away, so nobody has to remember that
  ``entry_debaters`` exists.

After this, answering "who were the best debaters in 2024" is one SELECT.
"""
from __future__ import annotations

import json
import logging
import math
import random
import re
import sqlite3
import statistics
from collections import Counter, defaultdict

from . import config, judges, motions, report, speaks
from .config import CACHE, DATA, REPORTS
from . import config, optout, report, speaks
from .config import DATA, REPORTS
from .ratings import (EloParams, GlickoParams, Match, glicko_rating,
                      load_matches, load_schools, load_speaks,
                      load_leagues, run_elo, run_glicko)

log = logging.getLogger(__name__)

# Tabroom is full of practice and scratch tournaments; they are real data but
# not competition results, and they distort everything downstream.
# Tournaments that are unambiguously the college policy circuit. Deliberately
# SHORT: this is only a seed, and the chapter overlap does the real work, so a
# wrong entry here would propagate. Everything listed is college-only.
COLLEGE_CIRCUIT_SEED_RE = re.compile(
    r"jw patterson|\bndt\b|national debate tournament|west point|"
    r"gonzaga university|\bceda\b", re.I)

# The college PARLI circuit (NPDA / NCFA) never announced itself by name at
# all - "Golden Gate Season Opener", "Keeling Invitational", "Steve Hunt
# Classic", "National Round Robin" - and its entries are community colleges and
# state universities, so the policy seeds above never reached it. Twenty of
# its tournaments were rated as high-school parli, and real alumni who kept
# debating in college connect them to the pool, so no connectivity rule can
# see them either. Two more seeds, both about WHO ENTERS rather than the name:
#
#   - a tournament webname from the circuit's own series, and
#   - a field where a good share of the schools are colleges by name.
#
# Tabroom truncates schools to six letters at many tournaments ("SRJC",
# "CSUEas", "NevRen"), which is why the share is a seed and not the rule: the
# chapter overlap below then finds the siblings whose codes said nothing.
COLLEGE_WEBNAME_SEED_RE = re.compile(
    r"^(ncfa|stevehunt|shc$|nationalrr|parlinrr|keeling|ggo$|goldengate|"
    r"gopherthaw|mnclassic|coyotehowl|bowman|pmds|fallatthebeach|copeland|"
    r"loyolarambler|norcalforassoc)", re.I)
# A school name that is a college. Guarded by the high-school vocabulary:
# "Hunter College HS", "Bard HS Early College", "University HS Charter" and
# "College Prep" are all high schools, and "Berkeley" is a high school too.
COLLEGE_SCHOOL_RE = re.compile(
    r"(\buniv(?:ersity)?\b|\bu\s+of\b|\bcollege\b|\bcc\b|\bjc\b|\bcsu\w*|"
    r"\bcal\s*state\b|\w+\s+state\s+univ|"
    r"\b(?:boise|san\s+jose|san\s+francisco|fresno|sacramento|sac|humboldt|"
    r"colorado|oregon|washington|idaho|nevada|arizona|utah|portland)\s+state\b|"
    r"\bucla\b|\bucsb\b|\bucsd\b|\bucb\b|\bucd\b|"
    r"\buc\s+(?:berkeley|davis|irvine|santa\s+cruz|san\s+diego|riverside)\b|"
    r"\bsdsu\b|\bsfsu\b|\bsjsu\b|\bsrjc\b|\bccsf\b|\bpdab\b|\bcal\s+poly\b|"
    r"\btexas\s+tech\b|\bnevada\s+reno\b|\bchabot\b|\bohlone\b|"
    r"\bdiablo\s+valley\b|\bdvc\b|\bsanta\s+rosa\s+junior\b|\bmodesto\s+junior\b|"
    r"\bfresno\s+city\b|\bpoint\s+loma\b|\bwestern\s+washington\b|"
    r"\bparliamentary\s+debate\s+at\s+berkeley\b|\bcarleton\b|\bst\.?\s+olaf\b|"
    r"\bmacalester\b|\bgustavus\b|\bconcordia\s+univ)", re.I)
HIGH_SCHOOL_WORD_RE = re.compile(
    r"\b(hs|high|charter|prep\w*|academy|school|middle|ms|jr\.?|magnet|"
    r"collegiate|early\s+college)\b", re.I)
# Share of a field's distinct schools that must read as colleges before the
# tournament seeds the circuit. 0.4 keeps every high-school tournament that
# merely has a college-named entrant or two (OCSL's "University" is
# University High, Bethel Park's "State college" is State College Area HS).
COLLEGE_FIELD_SHARE = 0.4


def college_field_share(schools) -> float:
    """Fraction of distinct school names that name a college."""
    names = {s.strip() for s in schools if s and s.strip()}
    if len(names) < 4:
        return 0.0
    hits = sum(1 for s in names
               if COLLEGE_SCHOOL_RE.search(s) and not HIGH_SCHOOL_WORD_RE.search(s))
    return hits / len(names)

# Placeholder COMPETITORS, as distinct from placeholder tournaments. A tab room
# creates these to test a bracket or hold a slot - "Fake Name", "Hi Test", "TBD",
# "Maverick Placeholder" - and they debate real rounds against real people, so
# they reach the leaderboard with a real rating. Two unnamed entries sat at 29-0
# in public forum, ranked 2nd and 3rd all-time, purely because nothing screened
# the competitor's own name.
# Matched against the WHOLE name, not its first token. An earlier version keyed
# on a leading token and caught "Na Kim" - Na is a common Korean and Vietnamese
# name - which would have deleted real debaters. A placeholder is a name that is
# ENTIRELY a placeholder; a real name that merely starts with one of these
# syllables is a real name.
def _delete_tournaments(conn: sqlite3.Connection, ids) -> int:
    """Remove tournaments and everything hanging off them.

    Batched at 500 because SQLite caps host parameters, and ordered children
    first so nothing is left pointing at a deleted parent.
    """
    ids = list(ids)
    for i in range(0, len(ids), 500):
        chunk = ids[i:i + 500]
        marks = ",".join("?" * len(chunk))
        conn.execute(
            f"DELETE FROM speaker_points WHERE ballot_id IN (SELECT ballot_id"
            f" FROM ballots WHERE match_id IN (SELECT match_id FROM matches"
            f" WHERE tourn_id IN ({marks})))", chunk)
        conn.execute(
            f"DELETE FROM ballots WHERE match_id IN (SELECT match_id FROM matches"
            f" WHERE tourn_id IN ({marks}))", chunk)
        conn.execute(
            f"DELETE FROM entry_debaters WHERE entry_id IN (SELECT entry_id"
            f" FROM entries WHERE tourn_id IN ({marks}))", chunk)
        for table in ("matches", "rounds", "entries", "events", "tournaments"):
            conn.execute(f"DELETE FROM {table} WHERE tourn_id IN ({marks})", chunk)
    return len(ids)


def _delete_events(conn: sqlite3.Connection, ids) -> int:
    """Remove events and everything hanging off them, leaving the tournament.

    The tournament-level twin of ``_delete_tournaments``. A tournament that ran
    parli alongside something that is not parli keeps its parli rounds, so the
    cut has to be at the event.
    """
    ids = list(ids)
    for i in range(0, len(ids), 500):
        chunk = ids[i:i + 500]
        marks = ",".join("?" * len(chunk))
        conn.execute(
            f"DELETE FROM speaker_points WHERE ballot_id IN (SELECT ballot_id"
            f" FROM ballots WHERE match_id IN (SELECT match_id FROM matches"
            f" WHERE event_id IN ({marks})))", chunk)
        conn.execute(
            f"DELETE FROM ballots WHERE match_id IN (SELECT match_id FROM matches"
            f" WHERE event_id IN ({marks}))", chunk)
        conn.execute(
            f"DELETE FROM entry_debaters WHERE entry_id IN (SELECT entry_id"
            f" FROM entries WHERE event_id IN ({marks}))", chunk)
        for table in ("matches", "rounds", "entries", "events"):
            conn.execute(f"DELETE FROM {table} WHERE event_id IN ({marks})", chunk)
    return len(ids)


def _drop_non_format_events(conn: sqlite3.Connection) -> tuple[int, int]:
    """Events that a later reading of the rules no longer admits as this format.

    ``config.classify_format`` refuses congress, extemp, oratory, interp and the
    rest through ``NON_FORMAT_RE`` - but a database ingested before a name was
    added to that list keeps every row the older rules let in, and nothing else
    in the pipeline ever revisits the decision. This one carried **8,826
    Extemporaneous Debate matches**, 7.8% of the table and the entirety of NSDA
    Nationals, filed as parliamentary debate. Extemp Debate is a one-on-one
    speech event; its entries are individuals, so they never linked to a
    partnership and the Tournaments screen showed a tournament with 2,518
    debates and zero debaters, with Field Elo, Field top and Per debater all
    rendered as em-dashes. The rounds were essentially unrated already - 16
    person links across 3,765 entries - so this corrects the published counts
    rather than the ratings.

    Only names the rules POSITIVELY reject are dropped. An event called merely
    "Varsity", "Novice" or "Round Robin" does not identify its own format and
    was classified from tournament context at ingest; those are real parli
    rounds and they stay. Returns (events, matches) removed.
    """
    doomed = []
    for row in conn.execute("SELECT event_id, name, abbr FROM events"):
        name = config._GRADE_PREFIX_RE.sub("", (row["name"] or "").strip())
        if config.NON_FORMAT_RE.search(name) or config.COLLEGE_RE.search(name):
            doomed.append(row["event_id"])
    if not doomed:
        return 0, 0
    matches = 0
    for i in range(0, len(doomed), 500):
        chunk = doomed[i:i + 500]
        matches += conn.execute(
            f"SELECT COUNT(*) FROM matches WHERE event_id IN"
            f" ({','.join('?' * len(chunk))})", chunk).fetchone()[0]
    log.info("dropping %d events that are not this format (%d matches)",
             len(doomed), matches)
    _delete_events(conn, doomed)
    return len(doomed), matches


# Summer camp and institute tournaments. Real debates between real debaters, but
# practice rounds under instruction: lab-assigned pairings, fields of beginners,
# and no bearing on the circuit. They are excluded from the rated pool.
#
# The detector is split in two because the obvious single pattern is wrong.
# "Workshop" reads like a camp and is not: the TCFL Fall Open Speech Debate
# Workshop, UIL Debate Meets and half a dozen novice tournaments carry the word
# and are ordinary competition. "Camp" as a whole word IS reliable, and catches
# the winter camps (Camp Smilodon, Outreach Winter Camp, Excel Debate Winter
# Camp) that a summer-months rule would miss. Everything else - institute,
# intensive, and the camp acronyms - only counts in June, July or August, which
# is what keeps the NDF's December round robin as the real competition it is.
# No LEADING word boundary: "Nueva Summercamp Xtravaganza" is a camp and the
# boundary blocked it. The TRAILING boundary is what keeps this safe - "Campus",
# "Campbell" and "Campolindo" all continue with a word character after "camp"
# and so never match.
CAMP_WORD_RE = re.compile(r"camps?\b", re.I)
# "workshop" and "pro bowl" are in the summer-gated half for the same reason
# as "institute": the SCU Summer Debate Workshop is a camp, the TCFL Fall
# Workshop is not, and a July "Pro Bowl" is an exhibition of joke team names.
CAMP_CONTEXT_RE = re.compile(
    r"\b(?:institutes?|intensives?|workshops?|pro\s*bowl)\b"
    r"|\b(?:vbi|nsd|sdi|ddi|endi|tdi|gdi|mndi|jdi|ndf|nsdi|cndi|snfi)\b"
    r"|victory\s+briefs|national\s+symposium", re.I)
# An organisation that runs a camp also runs real tournaments.
NOT_CAMP_RE = re.compile(r"round\s*robin", re.I)
CAMP_MONTHS = ("06", "07", "08")


def is_camp_tournament(name: str | None, start: str | None) -> bool:
    """True for a camp or institute practice tournament."""
    name = name or ""
    if NOT_CAMP_RE.search(name):
        return False
    if CAMP_WORD_RE.search(name):
        return True
    return bool(CAMP_CONTEXT_RE.search(name)) and (start or "")[5:7] in CAMP_MONTHS


# Middle-school tournaments (roadmap 1.27). Real debates between real middle
# schoolers, but a different competition from the high-school circuit this
# project rates - a middle-school league's own best debater is not
# comparable to a high-school novice, any more than the college circuit
# above is comparable to either. Detected two ways, because neither alone
# covers the ground:
#
#   - by TOURNAMENT NAME. Most middle-school leagues say so plainly -
#     "NYCUDL Middle School State Championship", "CHSSA Middle School State
#     Championship" - and say it in the tournament's own name rather than in
#     any one event's, because their events are typically named "Novice" /
#     "Open" / "JV" exactly like a high-school tournament's would be. A
#     tournament whose name ALSO names high school ("CSU Fullerton High
#     School Middle School Invitational", "2021 NYCUDL HS AND MS 4") is
#     mixed, not middle-school-only - both levels are really there.
#   - by EVENT DIVISION. `config.division_of` already tags an event "middle"
#     when ITS OWN name says so ("Middle School Parli", grade markers), which
#     catches the opposite failure: a large high-school tournament (Stanford,
#     NYSDCA) that ran one middle-school event alongside its real ones. The
#     tournament's name says nothing about that - only the one event does -
#     so this is what makes such a tournament MIXED rather than missed
#     entirely.
#
# A tournament naming a school by way of a VENUE ("District 9 State
# Tournament, Shikellamy Middle School") reads identically to one where the
# competitors are middle schoolers, and this cannot tell the two apart from
# the name alone - noted as a known limitation rather than hidden, in
# docs/ROADMAP.md and the wave-2 report.
MIDDLE_SCHOOL_NAME_RE = re.compile(
    r"middle\s*school|\bms\b|junior\s*high|\bjr\.?\s*high\b|"
    r"\b[4-8](?:th)?\s*grade\b|\bgrades?\s*[4-8]\b", re.I)
HIGH_SCHOOL_NAME_RE = re.compile(r"high\s*school|\bhs\b", re.I)


def tournament_level(name: str | None, event_divisions) -> str:
    """'ms', 'mixed' or 'hs' for one tournament.

    ``event_divisions``: the distinct ``division`` values (from
    ``config.division_of``) across the tournament's own rated events - novice
    / jv / middle / open. Tournament name is authoritative when it takes a
    position (most middle-school leagues never tag an EVENT "middle", only
    the tournament); event divisions are what catches a middle-school event
    embedded in an otherwise high-school tournament, which the name says
    nothing about.
    """
    name_says = None
    if MIDDLE_SCHOOL_NAME_RE.search(name or ""):
        name_says = "mixed" if HIGH_SCHOOL_NAME_RE.search(name or "") else "ms"
    if name_says:
        return name_says
    divs = set(event_divisions)
    has_middle = "middle" in divs
    other = divs - {"middle"}
    if has_middle and other:
        return "mixed"
    if has_middle:
        return "ms"
    return "hs"


def classify_tournament_levels(conn: sqlite3.Connection) -> dict[int, str]:
    """tourn_id -> 'hs' / 'ms' / 'mixed', for every tournament still in the DB."""
    by_t: dict[int, set] = defaultdict(set)
    for tid, division in conn.execute("SELECT tourn_id, division FROM events"):
        by_t[tid].add(division)
    levels = {}
    for tid, name in conn.execute("SELECT tourn_id, name FROM tournaments"):
        levels[tid] = tournament_level(name, by_t.get(tid, ()))
    return levels


def partner_locked(conn: sqlite3.Connection) -> dict[int, int]:
    """Debaters whose rating cannot be told apart from their partner's.

    In a two-person format you observe the PARTNERSHIP's result, and splitting it
    between two people is only possible when they are seen apart. A debater who
    competed with exactly one person for their whole career has no individual
    rating the data can distinguish from that pair's - which is why 22.7% of
    rated parliamentary debaters carry a peak identical to a partner's, and why
    the lists are full of tied pairs that read as a bug.

    They are marked rather than merged or hidden. The tie is real and the honest
    thing is to say so, the same way an unresolvable partnership name carries its
    "Browne/Leung? #985322" marker.

    This is NOT a statement that attribution fails in general. Measured on the
    held-out era, individual ratings beat partnership ones by 0.046 log loss on a
    brand-new pairing, and the gap decays to 0.002 once a pairing has sixty
    rounds of its own - the split earns its keep everywhere it is possible.
    """
    partners: dict[int, set] = {}
    entry: dict[int, list] = {}
    for eid, pid in conn.execute("SELECT entry_id, person_id FROM entry_debaters"):
        entry.setdefault(eid, []).append(pid)
    for members in entry.values():
        if len(members) < 2:
            continue
        for a in members:
            for b in members:
                if a != b:
                    partners.setdefault(a, set()).add(b)
    return {p: (1 if len(v) == 1 else 0) for p, v in partners.items()}


def core_anchor(conn: sqlite3.Connection, matches, ratings: dict,
                core_size: int = 200) -> tuple[dict, dict]:
    """How far each debater has been tested against the strongest of the field.

    Elo compares two debaters only through the chain of rounds joining them, so
    a rating built entirely inside one cluster is internally consistent and only
    loosely tied to everyone else's. Four of the parliamentary top forty had
    never debated ANYONE in the top two hundred - Q300's and AN's entries - which
    makes their rating "beat these people", not "would beat the field".

    Glicko's rd cannot express this. It counts how many rounds, not who against,
    so a debater with eighty rounds inside a closed pool looks precisely as well
    determined as one with eighty against the circuit.

    Counted as DISTINCT core opponents rather than rounds: meeting one strong
    debater ten times says far less about where you stand than meeting ten, and
    counting rounds let a single repeated fixture look like a full test.

    Returns (career, by_season); the season core is that season's own top of the
    field, so a standing is judged against who was actually around.
    """
    core = {pid for pid, _ in sorted(ratings.items(), key=lambda kv: -kv[1])
            [:core_size]}
    career: dict[int, set] = {}
    season_core: dict[int, set] = {}
    for m in matches:
        season_core.setdefault(m.season, set())
    by_season: dict[tuple, set] = {}
    for m in matches:
        for side, other in ((m.gov, m.opp), (m.opp, m.gov)):
            met = [q for q in other if q in core]
            if not met:
                continue
            for p in side:
                career.setdefault(p, set()).update(met)
                by_season.setdefault((m.season, p), set()).update(met)
    return ({p: len(v) for p, v in career.items()},
            {k: len(v) for k, v in by_season.items()})


# How many rating deviations below the Glicko estimate the headline ordering
# sits. Fitted against the NPDL table with recency held fixed - 1x scores 0.580,
# 2x 0.622, 3x 0.647, 4x 0.582 - and 3 is also the convention TrueSkill uses for
# a leaderboard, which is a reassuring place for the data to land.
RANK_RD_MULT = 3.0

# A rating is comparable to the field only through the chain of rounds joining
# it to the field. With no rounds against the core there is no chain, so the
# cluster's whole offset from everyone else is unknown - and that unknown is
# shared by every member of it, on top of each member's own rd.
#
# It therefore enters as UNCERTAINTY, not as a penalty:
#
#     rd_effective = sqrt(rd**2 + (ANCHOR_PRIOR_RD / sqrt(1 + core_rounds))**2)
#
# The FORM follows from what rd means; only the width is chosen, and it is
# chosen against what it does rather than by fitting the league - that table
# ranks NPDL members and so cannot tell "weak" from "not in the league", which
# is precisely the population at issue.
#
# Anchoring is counted in DISTINCT core opponents, so meeting one strong debater
# ten times scores 1 rather than 10 - a repeated fixture is not a broad test.
#
#   width  2025-26  2023-24   top 50 with <3 core opponents   with <8
#     0     0.6599   0.6751              12                     16
#   120     0.6685   0.6742               1                      5
#   175     0.6539   0.6612               0                      2   <- chosen
#   250     0.6341   0.6464               0                      0
#   350     0.6157   0.6298               0                      0
#
# 175 is the smallest width that clears the top fifty of anyone who has met
# fewer than three of the field's best, and it costs about 0.014 agreement to do
# it. 250 would clear the under-eights too, at more than twice the cost.
#
# The number is a judgement, not an optimum: 120 actually scores BEST against
# the league, and the league is the wrong referee here - it ranks NPDL members,
# so it cannot tell "weak" from "not in the league", which is the population
# being discounted. A rating built against three opponents is not one we can
# place, and saying so is worth a little agreement with a table that cannot see
# the distinction.
ANCHOR_PRIOR_RD = 175.0


# A school literally named "School 4" or "Team B" is a tab room's synthetic
# bracket, not a school. These reach the leaderboard as a school label - the
# parli all-time list carried "Fakest Fakeriest (School 4)" at rank 13 - and a
# tournament whose entrants are MOSTLY such schools is a test bracket entire.
PLACEHOLDER_SCHOOL_RE = re.compile(
    r"^\s*(?:school|team|club|chapter)\s*[0-9a-z]{1,3}\s*$", re.I)

# A school that is nothing but a number is an opaque CODE, not a placeholder,
# and the difference decides whether a tournament lives. LIFA (the Long Island
# Forensic Association) tabs its entries as "9 BD" - school code, then initials -
# so Debate at Jericho, Schreiber, Syosset and Half Hollow Hills all come through
# with schools "1".."21" across 281 LD tournaments. Those are real tournaments
# with real debaters, several of whom the roster resolves to Jericho or Half
# Hollow Hills by name.
#
# So this pattern is used ONLY to null the meaningless label. It is deliberately
# NOT fed to the synthetic-bracket test above: doing so would put every LIFA
# tournament over the 60% line and delete the lot.
#
# Letters keep a school safe, which is what protects the genuinely numeric New
# York City schools - Q300, MS 50, IS 278, PS 161, I.S.75.
OPAQUE_SCHOOL_RE = re.compile(r"^\s*\d{1,3}\s*$")

JUNK_DEBATER_RE = re.compile(
    r"^\s*(?:"
    r"tbd|tba|n/a|none|null|unknown|placeholder|dummy|do not use"
    r"|fake\s*name|hi\s*test|test(?:\s*\d+|ing)?|maverick\s*placeholder"
    r"|debater\s*\d+|entry\s*\d+|team\s*[a-z0-9]{1,2}"
    # A tab room seeding its own people into a bracket: "Staff 1" went 29-0
    # and held the top two ranks of the PF all-time list. Whole-name anchored,
    # so a real debater surnamed Staff or Coach is untouched.
    r"|(?:staff|coach|judge|scout|demo|sample)\s*\d+"
    r")\s*$", re.I)

# "test" is also matched with up to three letters glued on the front, which is
# how tab staff actually name a scratch tournament ("zstest" sat in the rated
# pool with 42 matches). The lookahead lists the real words that shape makes.
JUNK_NAME_RE = re.compile(
    r"\b(test|testing|practice|scrimmage|demo|sample|training|do not use|delete)\b"
    r"|\b(?!contest|protest|attest|latest|fastest|hottest|cutest|detest)\w{0,3}test\w*\b",
    re.I,
)

CLEAN_SCHEMA = """
CREATE TABLE IF NOT EXISTS debater_ratings (
    person_id   INTEGER PRIMARY KEY,
    name        TEXT,
    last_name   TEXT,
    school      TEXT,
    elo         REAL,
    peak_elo    REAL,
    glicko2     REAL,
    glicko2_rd  REAL,
    rounds      INTEGER,
    wins        REAL,
    win_pct     REAL,
    first_season INTEGER,
    last_season  INTEGER,
    seasons     INTEGER,
    divisions   TEXT,
    pair_locked INTEGER,  -- 1 = only ever partnered one person, so this rating
                          -- is that PARTNERSHIP's and cannot be separated
    open_div    INTEGER,  -- 1 if they ever competed in the open division.
                          -- A career spent entirely in novice or JV is not the
                          -- same competition: 6,320 of 25,346 parli debaters,
                          -- a quarter of the table, never entered open. None of
                          -- them reach the top 200 on merit anyway - the
                          -- highest sits 454th - so this is about not listing
                          -- them rather than about fixing the top.
    name_certain INTEGER,
    sos         REAL,     -- mean opponent rating, at the rating they carried in
    prelim_w    REAL,     -- ballot share won in prelims; prelim_w + elim_w = wins
    prelim_l    REAL,
    elim_w      REAL,
    elim_l      REAL,
    best_break  TEXT,     -- deepest elimination round reached, e.g. 'quarters'
    elo_se      REAL,     -- standard error of measurement of `elo`, in rating
                          -- points: sd_pop * sqrt(1 - elo_rel), falls with rounds
    elo_rel     REAL,     -- split-half reliability at this many rounds, 0..1
    elo_lcb     REAL,     -- elo - C/sqrt(rounds); a rating discounted for a thin record
    -- The RANK model (batch, time-dynamic Bradley-Terry). A different job from
    -- `elo`, which is current form over a trailing window: these answer "how good
    -- were they, ever", using evidence from both sides of each round.
    peak_posterior REAL,  -- max_t E[skill(t)]; no running-maximum selection bias
    peak_sd     REAL,     -- Laplace sd at the peak. NOT a 95% width - see peak_lcb
    peak_date   TEXT,     -- when the fitted peak fell
    peak_lcb    REAL,     -- CONFORMAL 5th percentile. The only one of these that
                          -- may be called a lower bound; coverage was measured
    -- glicko2 - RANK_RD_MULT * glicko2_rd: a conservative lower bound on skill,
    -- and what the headline list is ORDERED by. Glicko's rd already measures how
    -- much evidence stands behind a rating, so a thin record is placed low by
    -- the evidence rather than hidden behind a round floor. Validated against
    -- the NPDL's own table with recency held fixed: 0.647 against peak's 0.575
    -- for debaters last seen in 2025-26, 0.664 against 0.551 for 2023-24.
    rank_stat   REAL,
    drift_band  REAL      -- era-linkage uncertainty of the peak's season.
                          -- DISPLAY ONLY; deliberately not in rank_stat
);

CREATE TABLE IF NOT EXISTS season_ratings (
    season      INTEGER,
    person_id   INTEGER,
    name        TEXT,
    school      TEXT,
    elo         REAL,       -- rating as the season finished
    start_elo   REAL,       -- rating on arrival that season
    change      REAL,
    peak        REAL,
    rounds      INTEGER,
    wins        REAL,
    win_pct     REAL,
    divisions   TEXT,
    rank        INTEGER,    -- rank within the season
    glicko2     REAL,       -- this season's own evidence, frozen at its last
    glicko2_rd  REAL,       -- round rather than aged forward or career-final
    rank_stat   REAL,       -- glicko2 - RANK_RD_MULT*rd; ORDERS the season list
    sos         REAL,       -- mean opponent rating that season, carried in
    provisional INTEGER,    -- 1 = fewer than SEASON_RANK_MIN rounds, so the
                            -- rating is mostly what they carried in and the
                            -- rank is approximate. Ranked after the settled
                            -- batch rather than dropped.
    PRIMARY KEY (season, person_id)
);

CREATE TABLE IF NOT EXISTS debater_speaks (
    person_id    INTEGER PRIMARY KEY,
    z_adj_mean   REAL,
    z_mean       REAL,
    scale        TEXT,
    avg          REAL,
    avg_trimmed  REAL,
    best         REAL,
    ballots      INTEGER,   -- valid ballots; NOT the denominator of avg or z
    dropped      INTEGER,
    avg_n        INTEGER,   -- ballots on `scale`, which is what avg/best average
    z_n          INTEGER,   -- ballots that produced a z, the n behind z_adj_mean
    adjusted_mean REAL      -- avg, judge-corrected: what an average judge would
                            -- have given, in the same points as `avg`
);

CREATE TABLE IF NOT EXISTS judge_profiles (
    judge_id          INTEGER PRIMARY KEY,
    name              TEXT,
    rounds            INTEGER,   -- distinct rounds judged (a ballot exists per
                                 -- side, so this is match_id count, not row count)
    seasons           TEXT,      -- comma-joined seasons judged, ascending
    schools_top5      TEXT,      -- JSON [[school, count], ...], top 5 by count
    gov_actual        REAL,      -- gov win rate across this judge's ballots
    gov_expected      REAL,      -- same rounds' gov win rate expected from the
                                 -- teams' final ratings - the rating-adjusted
                                 -- baseline gov_actual is compared against
    gov_lean          REAL,      -- gov_actual minus gov_expected
    panel_n           INTEGER,   -- non-tied ballots on a panel of 3+
    panel_agreement   REAL,      -- share of panel_n where this judge's vote
                                 -- matched the panel's majority
    speaks_scale      TEXT,      -- this judge's most common point scale
    speaks_mean       REAL,      -- mean points awarded, on speaks_scale
    speaks_sd         REAL,      -- population sd of points awarded, on speaks_scale
    speaks_generosity REAL,      -- speaks_mean minus the mean of every judge at
                                 -- the same tournament-event, on speaks_scale
    speaks_n          INTEGER,   -- valid awards behind speaks_mean/sd/generosity
    elim_share        REAL       -- share of rounds judged that were elimination
);

CREATE TABLE IF NOT EXISTS tournament_speaks_awards (
    tourn_id        INTEGER,
    event_id        INTEGER,
    division        TEXT,
    rank            INTEGER,   -- 1 = highest adjusted_points at this tournament-event
    person_id       INTEGER,
    name            TEXT,
    school          TEXT,
    adjusted_points REAL,      -- mean judge-adjusted points, this tournament-event only
    raw_points      REAL,      -- mean raw points, same ballots
    ballots         INTEGER,
    PRIMARY KEY (tourn_id, event_id, rank)
);

CREATE TABLE IF NOT EXISTS motions (
    motion_id      INTEGER PRIMARY KEY AUTOINCREMENT,
    text           TEXT,      -- normalised motion text, one row per sheet
                              -- occurrence (a repeated motion appears once
                              -- per round it was used in) - see npdl_elo/motions.py
    tournament_raw TEXT,      -- the NPDL sheet's own "Tournament & Season" text
    season         INTEGER,   -- parsed off that text's "20XX-YY" suffix
    tourn_id       INTEGER,   -- matched tournaments.tourn_id, NULL if unmatched
    date           TEXT,      -- matched tournament's start date, '' if unmatched
    round_raw      TEXT,      -- the sheet's own round label (Q/S/F/1/2/3/...)
    gov_raw        TEXT,
    opp_raw        TEXT,
    gov_ballots    REAL,      -- parsed from the sheet's "Gov-Opp" column, e.g. 3 of "3-0"
    opp_ballots    REAL,
    gov_score      REAL,      -- gov_ballots / (gov_ballots + opp_ballots)
    expected_gov   REAL,      -- rating-expected gov score for the matched gov/opp
                              -- entries, NULL unless both teams were matched too
    categories     TEXT,      -- JSON list of category tags, see motions.classify_motion
    region         TEXT,
    source         TEXT       -- the CSV filename this row was read from
);
CREATE INDEX IF NOT EXISTS ix_motions_tourn ON motions(tourn_id);

CREATE TABLE IF NOT EXISTS partnerships (
    person_a  INTEGER,
    person_b  INTEGER,
    team      TEXT,
    school    TEXT,
    team_elo  REAL,
    rounds    INTEGER,
    wins      REAL,
    win_pct   REAL,
    seasons   TEXT,
    PRIMARY KEY (person_a, person_b)
);

CREATE TABLE IF NOT EXISTS data_quality (
    check_name TEXT PRIMARY KEY,
    value      TEXT,
    detail     TEXT
);

-- Middle-school tournaments (roadmap 1.27): rated in their OWN pass, on
-- their own scale, entirely separate from debater_ratings/season_ratings.
-- Same idea as the college pool being its own thing, several formats over -
-- a middle schooler's rating here says nothing about how they would fare on
-- the high-school circuit this database otherwise rates, and mixing the two
-- scales would imply a comparison the data cannot support.
CREATE TABLE IF NOT EXISTS ms_debater_ratings (
    person_id    INTEGER PRIMARY KEY,
    name         TEXT,
    school       TEXT,
    elo          REAL,
    peak_elo     REAL,
    rounds       INTEGER,
    wins         REAL,
    win_pct      REAL,
    first_season INTEGER,
    last_season  INTEGER,
    seasons      INTEGER
);

CREATE TABLE IF NOT EXISTS ms_tournaments (
    tourn_id  INTEGER PRIMARY KEY,
    name      TEXT,
    start     TEXT,
    season    INTEGER,
    state     TEXT,
    matches   INTEGER,
    debaters  INTEGER,
    -- 'ms' (every rated event was middle-school) or 'mixed' (this tournament
    -- also had high-school events, which are rated in the main pool instead -
    -- only its middle-school events' matches/debaters are counted here).
    level     TEXT
);

-- data/optout.txt entries that have been matched to a real person_id, kept
-- across runs. Needed because a name-based entry is matched against
-- debaters.display_name, and clean() overwrites that same field to
-- "Withdrawn debater" once a person is honoured - without this cache, a
-- second run could never re-find them by their original name to confirm they
-- are still the person meant. An id-based entry does not strictly need the
-- cache (the id is stable), but is recorded too, so this table is always the
-- complete, current opt-out set and nothing else has to re-parse the file.
CREATE TABLE IF NOT EXISTS optout_resolved (
    person_id  INTEGER PRIMARY KEY,
    source     TEXT,    -- the exact line value from data/optout.txt that matched
    reason     TEXT
);

CREATE INDEX IF NOT EXISTS ix_ratings_elo ON debater_ratings(elo DESC);
CREATE INDEX IF NOT EXISTS ix_speaks_z    ON debater_speaks(z_adj_mean DESC);
CREATE INDEX IF NOT EXISTS ix_season_rank ON season_ratings(season, rank);
CREATE INDEX IF NOT EXISTS ix_judge_rounds ON judge_profiles(rounds DESC);
CREATE INDEX IF NOT EXISTS ix_tsa_tourn    ON tournament_speaks_awards(tourn_id, event_id);
"""

VIEWS = """
DROP VIEW IF EXISTS v_debaters;
CREATE VIEW v_debaters AS
SELECT r.person_id, r.name, r.school, r.elo, r.peak_elo, r.elo_se, r.elo_rel,
       r.elo_lcb,
       r.glicko2,
       r.glicko2_rd, r.rounds, r.wins, r.win_pct, r.sos,
       r.prelim_w, r.prelim_l, r.elim_w, r.elim_l, r.best_break,
       r.first_season, r.last_season, r.seasons,
       r.divisions, r.name_certain,
       s.z_adj_mean AS speaks_z, s.avg AS speaks_avg, s.scale AS speaks_scale,
       s.ballots AS speaks_ballots, s.avg_n AS speaks_avg_n,
       s.adjusted_mean AS speaks_adj
FROM debater_ratings r
LEFT JOIN debater_speaks s USING (person_id);

DROP VIEW IF EXISTS v_season_ranks;
CREATE VIEW v_season_ranks AS
SELECT season, rank, provisional, name, school, elo, change, peak, rank_stat,
       glicko2, glicko2_rd, sos, rounds, wins, win_pct, divisions, person_id
FROM season_ratings ORDER BY season DESC, rank;

DROP VIEW IF EXISTS v_matches;
CREATE VIEW v_matches AS
SELECT m.match_id, t.name AS tournament, t.season, t.start AS date,
       e.name AS event, e.division, rd.label AS round, rd.type AS round_type,
       rd.is_elim,
       ge.code AS gov_code, ge.name AS gov_team, ge.school AS gov_school,
       oe.code AS opp_code, oe.name AS opp_team, oe.school AS opp_school,
       m.gov_ballots, m.opp_ballots, m.n_ballots, m.gov_score,
       CASE WHEN m.gov_score > 0.5 THEN 'GOV'
            WHEN m.gov_score < 0.5 THEN 'OPP' ELSE 'SPLIT' END AS winner,
       m.gov_entry, m.opp_entry, m.tourn_id, m.event_id, m.round_id
FROM matches m
JOIN tournaments t USING (tourn_id)
JOIN events e USING (event_id)
JOIN rounds rd USING (round_id)
LEFT JOIN entries ge ON ge.entry_id = m.gov_entry
LEFT JOIN entries oe ON oe.entry_id = m.opp_entry;

DROP VIEW IF EXISTS v_debater_rounds;
-- Only rounds the engine rates: both sides must have an identified debater.
-- Without that condition the view counted 2,564 rounds for 1,736 people that
-- no rating, record or win count includes - rounds against an entry Tabroom
-- never named anyone for - so a profile's round list disagreed with its own
-- round count.
CREATE VIEW v_debater_rounds AS
SELECT ed.person_id, d.display_name AS name, d.school,
       v.match_id, v.tournament, v.season, v.date, v.division, v.round,
       v.is_elim, v.n_ballots,
       'GOV' AS side,
       v.gov_score AS score,
       v.opp_team AS opponent
FROM v_matches v
JOIN entry_debaters ed ON ed.entry_id = v.gov_entry
JOIN debaters d USING (person_id)
WHERE EXISTS (SELECT 1 FROM entry_debaters o WHERE o.entry_id = v.opp_entry)
UNION ALL
SELECT ed.person_id, d.display_name, d.school,
       v.match_id, v.tournament, v.season, v.date, v.division, v.round,
       v.is_elim, v.n_ballots,
       'OPP',
       1.0 - v.gov_score,
       v.gov_team
FROM v_matches v
JOIN entry_debaters ed ON ed.entry_id = v.opp_entry
JOIN debaters d USING (person_id)
WHERE EXISTS (SELECT 1 FROM entry_debaters g WHERE g.entry_id = v.gov_entry);

DROP VIEW IF EXISTS v_speaker_points;
CREATE VIEW v_speaker_points AS
SELECT sp.person_id, d.display_name AS name, d.school, sp.points,
       t.name AS tournament, t.season, e.division, e.name AS event,
       b.judge_name, b.judge_id, r.is_elim
FROM speaker_points sp
JOIN ballots b ON b.ballot_id = sp.ballot_id
JOIN matches m ON m.match_id = b.match_id
JOIN rounds r ON r.round_id = m.round_id
JOIN tournaments t ON t.tourn_id = m.tourn_id
JOIN events e ON e.event_id = m.event_id
LEFT JOIN debaters d ON d.person_id = sp.person_id;

DROP VIEW IF EXISTS v_tournaments;
CREATE VIEW v_tournaments AS
SELECT t.tourn_id, t.name, t.season, t.start AS date, t.city, t.state, t.source,
       COUNT(DISTINCT e.event_id) AS events,
       COUNT(DISTINCT m.match_id) AS matches,
       COUNT(DISTINCT ed.person_id) AS debaters
FROM tournaments t
LEFT JOIN events e USING (tourn_id)
LEFT JOIN matches m ON m.event_id = e.event_id
LEFT JOIN entries en ON en.tourn_id = t.tourn_id
LEFT JOIN entry_debaters ed ON ed.entry_id = en.entry_id
GROUP BY t.tourn_id;

DROP VIEW IF EXISTS v_schools;
CREATE VIEW v_schools AS
SELECT school,
       COUNT(*) AS debaters,
       ROUND(AVG(elo), 1) AS avg_elo,
       ROUND(MAX(elo), 1) AS best_elo,
       SUM(rounds) AS rounds
FROM debater_ratings
WHERE school IS NOT NULL AND school <> ''
GROUP BY school;
"""


# --- derived per-debater metrics ---------------------------------------------

# How deep a break was is not in the round label - Tabroom's elimination rounds
# are bare ordinals ("7", "8") whose meaning depends on how many prelims came
# first. What does say it is how many rooms the round ran. Partial breaks are
# common (a 3-room quarterfinal, a 7-room octofinal), so the room count is
# rounded UP to the next power of two: a partial octofinal is still an octofinal.
BREAK_ROUNDS = ((1, "final"), (2, "semis"), (4, "quarters"), (8, "octos"),
                (16, "double octos"), (32, "triple octos"))


def break_label(sections: int | None) -> str | None:
    """Name the elimination round that ran ``sections`` rooms."""
    if not sections or sections < 1:
        return None
    for rooms, label in BREAK_ROUNDS:
        if sections <= rooms:
            return label
    return None


def split_records(matches: list[Match]) -> dict[int, list]:
    """Prelim and elimination record per debater, and the deepest break.

    Wins are ballot share, exactly as ``debater_ratings.wins`` is, so
    ``prelim_w + elim_w`` is that column to the last decimal and there is never
    a second definition of "a win" on the site to reconcile. A 2-1 decision is
    0.67 of a win to one side and 0.33 to the other; a genuinely split panel is
    half a win each. Byes and forfeits never appear here at all - an entry with
    nobody identified on one side is dropped by ``load_matches``, so it is in
    neither the round count nor the record.

    Returns ``pid -> [prelim_w, prelim_l, elim_w, elim_l, fewest_rooms]``.
    """
    out: dict[int, list] = {}
    for m in matches:
        for pids, score in ((m.gov, m.gov_score), (m.opp, 1.0 - m.gov_score)):
            for pid in pids:
                rec = out.setdefault(pid, [0.0, 0.0, 0.0, 0.0, None])
                if m.is_elim:
                    rec[2] += score
                    rec[3] += 1.0 - score
                    if m.elim_sections:
                        rec[4] = (m.elim_sections if rec[4] is None
                                  else min(rec[4], m.elim_sections))
                else:
                    rec[0] += score
                    rec[1] += 1.0 - score
    return out


def strength_of_schedule(state) -> dict[int, float]:
    """Mean rating of the opposition faced, as it stood before each round.

    The engine already accumulates this causally - every round adds the other
    side's team mean at the rating it carried INTO the round - so this reads
    that accumulator rather than making a second, subtly different pass.

    Doing it from final ratings instead, which is what the bundle used to ship,
    leaks the future: a schedule looks strong because the opponents got good
    afterwards. On the real database the two differ by 35 points on average.
    """
    return {pid: state.sos_sum[pid] / n
            for pid, n in state.sos_n.items() if n}


# Buckets for the split-half measurement below. Log-ish, because reliability
# moves fast over the first few rounds and slowly after that.
SE_BUCKETS = ((1, 1), (2, 2), (3, 3), (4, 5), (6, 8), (9, 13), (14, 20),
              (21, 30), (31, 45), (46, 70), (71, 10 ** 9))


def _se_bucket(n: int) -> int:
    for i, (lo, hi) in enumerate(SE_BUCKETS):
        if lo <= n <= hi:
            return i
    return len(SE_BUCKETS) - 1


def fit_elo_se(
    matches: list[Match],
    params: EloParams,
    *,
    schools: dict | None = None,
    leagues: dict | None = None,
    speaks: dict | None = None,
    seeds: int = 3,
    min_bucket: int = 30,
    sd_pop: float | None = None,
) -> dict | None:
    """How much of a published rating is evidence and how much is noise.

    Split the match record into two disjoint random halves and rate everybody
    twice, from scratch, on each. For a debater who appears in both, the two
    ratings are independent estimates of the same quantity. Everything below
    comes out of that one comparison; nothing is a prior or a guess at how
    noisy Elo ought to be. The numbers compared are ``display`` values - the
    fused rating the site actually publishes - because that is what the error
    bar is for.

    Two quantities fall out, and they are NOT interchangeable. Confusing them
    is how an error bar ends up looking inverted, so both are published:

    ``se = sd(A - B) / sqrt(2)`` is the standard error in rating points: how
    far this debater's number would actually move had we seen the other half of
    the results. This is what a plus-or-minus printed beside a rating means,
    and it is ``elo_se``.

    ``rho``, the correlation between the two halves, is reliability: the share
    of the spread in ratings that is signal rather than noise. It is
    scale-free, and it is ``elo_rel``.

    They are one measurement in two units, related by
    ``se = sd_bucket * sqrt(1 - rho)`` - an identity that holds here to three
    decimal places in every bucket. Because ``sd_bucket`` differs enormously by
    group, the two can and do move in opposite directions: an experienced
    debater's ratings range far more widely than a newcomer's clustered near
    1500, so they can carry both a LARGER error in points and a HIGHER
    reliability, with no contradiction. Read ``se`` for "how precise is this
    number" and ``rho`` for "how much of this ranking is real".

    Bucketing by rounds gives both curves, and a smooth function is fitted
    through each so a debater's value moves continuously in rounds rather than
    jumping at a bucket edge.

    Returns the fit and the bucket table it came from, or None if the record is
    too thin to measure anything (which is the case in the unit-test fixtures).
    """
    obs: dict[int, list[tuple[int, float, float]]] = {}
    for seed in range(max(seeds, 0)):
        rng = random.Random(seed)
        left, right = [], []
        for m in matches:
            (left if rng.random() < 0.5 else right).append(m)
        # Both halves keep the chronological order of the full list, so each is
        # a legitimate history in its own right rather than a shuffled one.
        state_l, _ = run_elo(left, params, schools=schools, leagues=leagues,
                             speaks=speaks)
        state_r, _ = run_elo(right, params, schools=schools, leagues=leagues,
                             speaks=speaks)
        for pid in state_l.rating:
            if pid not in state_r.rating:
                continue
            n = min(state_l.games.get(pid, 0), state_r.games.get(pid, 0))
            if n < 1:
                continue
            obs.setdefault(_se_bucket(n), []).append(
                (n, state_l.display(pid), state_r.display(pid)))

    if sd_pop is None:
        # The spread of the published rating across the whole field. Falling
        # back to the half-ratings' own spread keeps the unit tests meaningful.
        every = [v for vals in obs.values() for _, a, b in vals for v in (a, b)]
        sd_pop = statistics.pstdev(every) if len(every) > 1 else 0.0

    points = []
    for i, (lo, hi) in enumerate(SE_BUCKETS):
        vals = obs.get(i, [])
        if len(vals) < min_bucket:
            continue
        left_r = [a for _, a, _ in vals]
        right_r = [b for _, _, b in vals]
        diffs = [a - b for a, b in zip(left_r, right_r)]
        # Clamped to [0, 1]: a negative split-half correlation is noise either
        # side of zero, not evidence that a rating is worse than useless, and
        # letting it through would put the error bar above the whole
        # population's spread.
        rho_raw = _pearson(left_r, right_r)
        rho = min(max(rho_raw, 0.0), 1.0)
        points.append({
            "band": f"{lo}-{hi}" if hi < 10 ** 9 else f"{lo}+",
            "rounds": round(statistics.fmean([n for n, _, _ in vals]), 1),
            "debaters": len(diffs),
            "rho": round(rho, 3),
            "rho_raw": round(rho_raw, 3),
            # The published error bar: rating points, this bucket's own spread.
            "se": round(statistics.pstdev(diffs) / math.sqrt(2), 1),
            # The same thing rescaled onto the whole field's spread, which is
            # the classical standard error of measurement. Kept for reference
            # because it answers a different question and the two get confused.
            "se_pop_scale": round(sd_pop * math.sqrt(1.0 - rho), 1),
            "sd_bucket": round(statistics.pstdev(left_r + right_r), 1),
            "bias": round(statistics.fmean(diffs), 1),
        })
    if len(points) < 2:
        return None

    # Neither curve is a decaying 1/sqrt(n), so neither is fitted as one.
    # The error in points RISES with experience, from about 75 at three rounds
    # to about 100 at forty, because experienced debaters' ratings occupy a much
    # wider range. Reliability rises with experience too, 0.32 to about 0.62.
    # Both are true at once and the identity above is why.
    #
    # Season carry contributes to the shape but is not the main driver: taking
    # it from 0.90 to 1.25 moves reliability at 20+ rounds only from 0.611 to
    # 0.588. Mostly this is just what an exponentially weighted filter does -
    # Elo never converges the way a mean over n observations would.
    #
    # A quadratic in log rounds is used because it can bend either way; forcing
    # a/sqrt(n)+c through these shapes returns a near-constant and throws the
    # measurement away.
    #
    # WHICH curve ships as the error bar. It was the bucket's own split-half
    # spread ("se"), and that reads backwards to anyone looking at the table:
    # 67 points beside a two-round debater, 119 beside a thirty-round one,
    # because a two-round rating sits pinned near 1500 by shrinkage and the two
    # halves agree with each other about that. Its real error is the bias of
    # sitting at 1500, which no split-half spread can see; split-half
    # RELIABILITY there is 0.05. The classical standard error of measurement,
    # sd_pop * sqrt(1 - rho), carries that reliability and runs the right way
    # (153 points at two rounds down to 88 at 250), and it is what ``elo_se``
    # now is. The bucket spread stays in ``points`` as "se" for the record.
    deg = 2 if len(points) >= 3 else 1
    xs = [math.log(p["rounds"]) for p in points]
    ys = [p["se_pop_scale"] for p in points]
    ws = [float(p["debaters"]) for p in points]
    coef = _wpolyfit(xs, ys, ws, deg)
    rel_coef = _wpolyfit(xs, [p["rho"] for p in points], ws, deg)
    if coef is None or rel_coef is None:
        return None

    # C for the conservative rating below, calibrated rather than chosen: the
    # weighted least-squares C for which C/sqrt(rounds) best reproduces the
    # measured curve. Buckets are in rounds per half, so the career-rounds
    # equivalent of bucket n is 2n.
    num = den = 0.0
    for p in points:
        x = 1.0 / math.sqrt(2 * p["rounds"])
        num += p["debaters"] * x * p["se_pop_scale"]
        den += p["debaters"] * x * x
    lcb_c = num / den if den else 0.0
    # How badly a single C fits: 1.0 would mean C/sqrt(n) explains the measured
    # curve exactly, 0 that it explains none of its variation.
    mean_se = sum(p["debaters"] * p["se_pop_scale"] for p in points) / sum(ws)
    ss_res = sum(p["debaters"] * (lcb_c / math.sqrt(2 * p["rounds"])
                                  - p["se_pop_scale"]) ** 2 for p in points)
    ss_tot = sum(p["debaters"] * (p["se_pop_scale"] - mean_se) ** 2 for p in points)
    return {
        "coef": [round(c, 4) for c in coef],
        "rel_coef": [round(c, 5) for c in rel_coef],
        "n_lo": min(p["rounds"] for p in points),
        "n_hi": max(p["rounds"] for p in points),
        "se_lo": min(ys), "se_hi": max(ys),
        "rel_lo": min(p["rho"] for p in points),
        "rel_hi": max(p["rho"] for p in points),
        "sd_pop": round(sd_pop, 1),
        "lcb_c": round(lcb_c, 1),
        "lcb_r2": round(1 - ss_res / ss_tot, 3) if ss_tot else None,
        "seeds": int(seeds), "matches": len(matches), "points": points,
    }


def _pearson(xs: list[float], ys: list[float]) -> float:
    n = len(xs)
    if n < 2:
        return 0.0
    mx, my = sum(xs) / n, sum(ys) / n
    sx = math.sqrt(sum((x - mx) ** 2 for x in xs))
    sy = math.sqrt(sum((y - my) ** 2 for y in ys))
    if sx <= 0 or sy <= 0:
        return 0.0
    return sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / (sx * sy)


def elo_rel_for(fit: dict | None, rounds: int) -> float | None:
    """Split-half reliability at this many rounds: the share of a rating that
    is signal rather than noise. Scale-free, so it is the honest answer to
    "how much should I trust this number" - unlike a figure in rating points,
    it cannot be inflated by the debater simply sitting further from average."""
    if not fit or rounds < 1 or "rel_coef" not in fit:
        return None
    n = min(max(rounds / 2.0, fit["n_lo"]), fit["n_hi"])
    u = math.log(n)
    val = sum(c * u ** i for i, c in enumerate(fit["rel_coef"]))
    return round(min(max(val, fit["rel_lo"]), fit["rel_hi"]), 3)


def _wpolyfit(xs: list[float], ys: list[float], ws: list[float],
              deg: int) -> list[float] | None:
    """Weighted least squares polynomial, by normal equations and elimination.

    Small and self-contained on purpose: publishing should not need a linear
    algebra stack to draw one curve through eleven points.
    """
    n = deg + 1
    a = [[sum(w * x ** (i + j) for x, w in zip(xs, ws)) for j in range(n)]
         + [sum(w * y * x ** i for x, y, w in zip(xs, ys, ws))] for i in range(n)]
    for col in range(n):
        piv = max(range(col, n), key=lambda r: abs(a[r][col]))
        if abs(a[piv][col]) < 1e-12:
            return None
        a[col], a[piv] = a[piv], a[col]
        for r in range(n):
            if r == col:
                continue
            f = a[r][col] / a[col][col]
            for c in range(col, n + 1):
                a[r][c] -= f * a[col][c]
    return [a[i][n] / a[i][i] for i in range(n)]


def se_formula(fit: dict | None) -> str:
    if not fit:
        return "insufficient data"
    terms = ["%+.1f" % fit["coef"][0]]
    for i, c in enumerate(fit["coef"][1:], 1):
        terms.append("%+.1f*ln(n)%s" % (c, f"^{i}" if i > 1 else ""))
    return (f"se(n) = {' '.join(terms)}, n = rounds/2, "
            f"measured {fit['n_lo']}..{fit['n_hi']} rounds per half")


def elo_se_for(fit: dict | None, rounds: int) -> float | None:
    """The standard error of the published rating, in rating points.

    The classical standard error of measurement at this many rounds: the
    field's spread times sqrt(1 - reliability), where reliability is the
    split-half figure ``elo_rel``. It FALLS with experience, from about 150
    points for a debater with a couple of rounds to under 90 for a long
    career, because a thin record's number is mostly the base rating it has
    not yet moved away from. (See fit_elo_se for the curve this replaced and
    why it read backwards.)

    The curve was measured on ratings built from HALF the record, so it is read
    at half this debater's rounds - that is how much evidence each of the two
    ratings being compared actually had. The real rating has twice as much, so
    this is an upper bound on its error rather than a point estimate, which is
    the right way round for something drawn as an error bar.

    It is never extrapolated: outside the range that was measured, and outside
    the range of values that were measured, it is clamped. An error bar
    invented by a polynomial running off the end of its data is worse than no
    error bar.
    """
    if not fit or rounds < 1:
        return None
    n = min(max(rounds / 2.0, fit["n_lo"]), fit["n_hi"])
    u = math.log(n)
    val = sum(c * u ** i for i, c in enumerate(fit["coef"]))
    return round(min(max(val, fit["se_lo"]), fit["se_hi"]), 1)


def elo_lcb_for(fit: dict | None, elo: float, rounds: int) -> float | None:
    """A conservative rating: what a record is worth at least, given its length.

    ``elo - C / sqrt(rounds)``, so a thin record is discounted more than a long
    one and the two can be ranked on the same axis.

    ``C`` is calibrated, not chosen: it is the value for which ``C/sqrt(n)``
    best reproduces the standard error of measurement that was measured, and
    ``lcb_r2`` records how much of that curve a single ``C`` actually explains.

    Read that R2 before labelling this column. The measured error falls only
    gently with experience - reliability rises from 0.32 to about 0.62 by
    twenty rounds and then FALLS BACK to 0.53 for the heaviest competitors, so
    the standard error goes 111 points to 92 and no further. A ``C`` large
    enough to visibly reorder the all-time table is several standard errors of
    discount: a deliberate preference for proven volume, not a confidence
    bound. If that is what is wanted it is one constant, but it must not be
    presented as uncertainty.
    """
    if not fit or elo is None or rounds < 1:
        return None
    return round(elo - fit.get("lcb_c", 0.0) / math.sqrt(rounds), 1)


def _speaks_denominators(conn: sqlite3.Connection,
                         awards: list[dict] | None = None) -> dict[int, int]:
    """How many ballots actually stand behind ``avg`` - which is not ``ballots``.

    ``speaks.by_debater`` counts every valid award in ``ballots``, but averages
    only the ones on the debater's dominant scale, because a career that mixes
    a 30-point tournament with a 100-point one has no meaningful mean. For
    anyone with a mixed record those two numbers differ, and showing the larger
    one beside the average overstates the evidence behind it.

    The judge fit is skipped here: it only ever touches ``z_adj``, never which
    awards are valid or what scale they were on - which is exactly why a caller
    holding the judge-adjusted awards can pass them straight in rather than pay
    for a second pass over every speaker point.
    """
    per: dict[int, dict[str, int]] = {}
    for a in (awards if awards is not None else speaks.collect(conn, adjust_judges=False)):
        if not a["valid"]:
            continue
        counts = per.setdefault(a["person_id"], {})
        counts[a["scale"]] = counts.get(a["scale"], 0) + 1
    return {pid: max(counts.values()) for pid, counts in per.items() if counts}


def _inseparable_partners(matches: list[Match], min_rounds: int = 12) -> int:
    """Debaters with a real record who never once competed without one partner.

    Such a pair cannot be told apart by a rating fitted to team results - every
    round, every K and every update is shared - so they finish on the identical
    number and tie permanently. Counting them makes the ties explainable instead
    of surprising.

    Gated on ``min_rounds`` on purpose. Ungated the count is 8,104 of 12,388, but
    that figure is meaningless: it is mostly debaters who turned up to one
    tournament with one partner and never came back, for whom "inseparable" is
    trivially true and a leaderboard tie is irrelevant. The gate restricts it to
    records long enough to reach a title or a leaderboard, which is where an
    unbreakable tie actually shows.
    """
    mates: dict[int, set[int]] = {}
    rounds: dict[int, int] = {}
    solo: set[int] = set()
    for m in matches:
        for team in (m.gov, m.opp):
            for pid in team:
                others = set(team) - {pid}
                if not others:
                    solo.add(pid)
                mates.setdefault(pid, set()).update(others)
                rounds[pid] = rounds.get(pid, 0) + 1
    return sum(1 for pid, ms in mates.items()
               if len(ms) == 1 and pid not in solo
               and rounds.get(pid, 0) >= min_rounds)


def _name_certain(display: str) -> int:
    """Is this display name actually a resolved person, or just a surname?

    ``identity.py`` marks a name it could not disambiguate with a "?", and that
    used to be the only signal here. It misses a second, quieter failure: 189
    debaters came through as a bare surname with no first name and no school
    ("Gorelik", "Rothrock"), and were being reported as CERTAIN. A surname alone
    does not identify anybody - there is nothing distinguishing that row from any
    other Gorelik - so it is not certain, and the page needs to know in order to
    render it as provisional rather than as a person.
    """
    text = _DECORATION_RE.sub("", display or "").strip()
    if not text or "?" in text:
        return 0
    # A resolved name has at least a forename and a surname. "Debater 12345" is
    # the placeholder for a person with no name material at all. The test is on
    # the UNDECORATED name: "Lee (Los Altos)" has a space and was passing as
    # certain, which is how surname-only rows reached the top 500. An initial
    # borrowed from the NPDL sheet ("R. C. Lee") narrows the surname but does
    # not name a person either.
    if " " not in text or text.startswith("Debater "):
        return 0
    if _INITIAL_ONLY_RE.match(text):
        return 0
    return 1


_DECORATION_RE = re.compile(r"\s*\([^()]*\)\s*$")


def _undecorated(name: str) -> str:
    """The bare name, without the trailing "(school)" or "(?)" marker.

    Identity markers of the form "Liu/Chen? #1234" live in the name itself, not
    in a parenthetical, so they are untouched by this.
    """
    return _DECORATION_RE.sub("", name).strip()


_school_key = config.school_key


def _group_label(variants: list[str], counts: dict[str, int],
                 index: dict | None) -> str:
    """Which of these spellings of one school the site should print.

    The default is the most common EXISTING spelling - the page should show a
    name somebody actually typed - with ties going to the longer, which keeps
    the punctuated "Harvard-Westlake" over "Harvard Westlake".

    Most common is not always most readable, though. Whichever spelling happens
    to lead can be an entry label that grew ("Palos Verdes HS Speech and Debate
    Team" beat "Palos Verdes"), or a word too generic to identify the school
    once several spellings pile up behind it ("Oregon" beat "OES"; "West"
    covers a group whose canonical member is West High School in Torrance). The
    NPDL's own SHORT name is the label the league prints for exactly this
    purpose, so when the group resolves to a directory record, that wins - it is
    still a name somebody typed, just typed by the league. That is what puts
    "West (Torrance)" and "University (Fresno)" on the page instead of the "West"
    and "University" that several different schools all answer to.

    Except when the league's short name is a bare acronym. A third of the
    directory shortens to initials - CCA, OES, GPA, VIP - and "CCA" is a worse
    label than the "Canyon Crest" 70 debaters are actually registered under. An
    acronym only wins if it is also what the tab rooms type, which the fallback
    decides on the numbers.
    """
    if index:
        from . import rankings
        for s in sorted(variants, key=lambda s: (-counts[s], s)):
            rec = _canonicalise(s, index)
            short = rec and (rec["short"] or rec["name"])
            if short and not (short.isupper() and " " not in short):
                return short
    return max(variants, key=lambda s: (counts[s], len(s)))


def _canonicalise(school: str, index: dict | None) -> dict | None:
    """rankings.canonicalise, with one refusal the directory cannot make."""
    if not index or not school:
        return None
    from . import rankings
    rec = rankings.canonicalise(school, index)
    if rec and re.search(r"\bindep", school, re.I):
        # "Manhattan Independent" is an independent entry from Manhattan, not
        # an abbreviation of Manhattan Village Academy. Once "independent" is
        # dropped as noise the remainder is a bare place name, and the
        # abbreviation rule then completes it to the first directory school
        # that starts that way - which is how Hunter's Scheherazade Schonfeld
        # was filed under Manhattan Village. An independent label may only
        # canonicalise to a school it names in full ("Granite Bay HS
        # Independent" -> Granite Bay), never to a longer one.
        if rankings._school_key(rec["name"]) != rankings._school_key(school):
            return None
    return rec


def _canonical_name(school: str, index: dict | None) -> str | None:
    """The NPDL directory's name for this school string, if it knows one."""
    rec = _canonicalise(school, index)
    return rec["name"] if rec else None


_ENTRY_CODE_RE = re.compile(r"^[A-Za-z]{1,2}$")
_NAME_CODE_RE = re.compile(r"\s*\([A-Za-z]{1,2}\)\s*$")
# A whole name that is two to four capitals and nothing else. Deliberately
# requires ALL of them to be capital and the whole string to match: "AJ Patel"
# is a person, "AJ" alone is what a tab room types when it is naming an entry
# rather than a competitor.
_INITIALISM_RE = re.compile(r"^[A-Z]{2,4}$")


def _drop_duplicate_tournaments(conn: sqlite3.Connection) -> list[tuple[int, int]]:
    """A tournament entered twice on Tabroom rates every round twice.

    Brown 2025 exists as id 33388 and again as 35170, named "NOOOOOOOO": same
    webname, same start, the same 93 debaters, 71 identical pairings. Two
    tournaments that start within a day of each other and share 80 percent of
    their identified field are one tournament. The copy with fewer matches
    goes, the lower id on a tie. Returns the (kept, dropped) pairs.
    """
    members: dict[int, set[int]] = {}
    for tid, pid in conn.execute(
            "SELECT e.tourn_id, ed.person_id FROM entries e"
            " JOIN entry_debaters ed USING (entry_id)"):
        members.setdefault(tid, set()).add(pid)
    info = {r[0]: (r[1] or "", r[2] or 0) for r in conn.execute(
        "SELECT tourn_id, substr(start, 1, 10),"
        " (SELECT COUNT(*) FROM matches m WHERE m.tourn_id = t.tourn_id)"
        " FROM tournaments t")}
    by_day: dict[str, list[int]] = {}
    for tid, (day, _) in info.items():
        if day and tid in members:
            by_day.setdefault(day, []).append(tid)
    days = sorted(by_day)
    pairs: list[tuple[int, int]] = []
    dropped: set[int] = set()
    for i, day in enumerate(days):
        near = list(by_day[day])
        for other in days[i + 1:i + 3]:
            if abs((_date(other) - _date(day)).days) <= 1:
                near += by_day[other]
        for a in by_day[day]:
            for b in near:
                if b <= a or a in dropped or b in dropped:
                    continue
                fa, fb = members[a], members[b]
                if min(len(fa), len(fb)) < 8:
                    continue
                overlap = len(fa & fb) / min(len(fa), len(fb))
                if overlap < 0.8:
                    continue
                keep, drop = sorted((a, b), key=lambda t: (-info[t][1], t))
                pairs.append((keep, drop))
                dropped.add(drop)
    for keep, drop in pairs:
        log.info("  duplicate tournament: %s is a copy of %s (%d/%d shared)",
                 drop, keep, len(members[keep] & members[drop]), len(members[drop]))
    _delete_tournaments(conn, sorted(dropped))
    return pairs


def _date(day: str):
    import datetime
    return datetime.date.fromisoformat(day)


def _norm_school(name: str | None) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (name or "").lower()).strip()


def _drop_weakly_attached_tournaments(conn: sqlite3.Connection) -> tuple[int, int]:
    """Tournaments that touch the circuit through a single debater, or nobody.

    _drop_disconnected_pockets cuts on full disconnection in the PERSON graph,
    and explains why a two-meeting threshold there shatters the pool. One link
    is all it takes to defeat it, though, and identity resolution can forge one:
    the "Eastview Invitational / Letterian State" circuit is a fictional league
    - invented debaters at invented schools in California cities that do not
    exist - and it sat in its own island until it grew a "Joshua Vargas", who
    was merged by name with a real 2022 debater. One forged edge put 279
    invented people and 1,202 matches on the leaderboard.

    The threshold that fails between people works between TOURNAMENTS, in two
    steps. First the core: tournaments are linked when they share two or more
    debaters, and the largest linked group is the circuit. Then attachment:
    every other tournament joins the circuit if it shares two debaters with it
    in total, or one debater plus two schools, and a tournament with no
    identified debaters at all joins on two shared schools. Attachment repeats
    until nothing more joins, since each join widens the circuit.

    Schools are the second witness because a forged identity link comes alone:
    the fictional league's one shared name arrived with no shared school,
    while a real small tournament - a Utah league weekend, a Pennsylvania
    district - shares one travelling debater AND the schools the rest of the
    field came from. The first version of this rule had only the pairwise
    step and dropped seven real Utah tournaments while thirteen of their
    siblings stayed.

    Debaters who also have rounds elsewhere keep those. Runs before the pocket
    cut, which then removes the people this strands. Returns (tournaments,
    matches).
    """
    members: dict[int, list[int]] = {}
    for eid, pid in conn.execute("SELECT entry_id, person_id FROM entry_debaters"):
        members.setdefault(eid, []).append(pid)
    attended: dict[int, set[int]] = {}
    schools: dict[int, set[str]] = {}
    for tid, gov, opp in conn.execute(
            "SELECT tourn_id, gov_entry, opp_entry FROM matches"):
        field = attended.setdefault(tid, set())
        field.update(members.get(gov, ()))
        field.update(members.get(opp, ()))
    for tid, school in conn.execute("SELECT tourn_id, school FROM entries"):
        key = _norm_school(school)
        if key:
            schools.setdefault(tid, set()).add(key)
    # A tournament whose dump names neither a debater nor a school - older
    # league days and CHSSA State are like that, entries are bare codes - gives
    # this rule nothing to judge. It moves no rating and ships flagged as
    # roster-less, so it is left alone rather than dropped for lack of
    # witnesses. One named school is not a witness either: CVFL days carry a
    # single stray first name in the school column.
    blind = {tid for tid, field in attended.items()
             if not field and len(schools.get(tid, ())) < 2}
    attended = {tid: field for tid, field in attended.items() if tid not in blind}
    if len(attended) < 2:
        return 0, 0
    series: dict[int, str] = {}
    for tid, name in conn.execute("SELECT tourn_id, name FROM tournaments"):
        key = re.sub(r"\b(\d+(?:st|nd|rd|th)?|20\d\d)\b", " ", (name or "").lower())
        key = re.sub(r"[^a-z]+", " ", key).strip()
        if key:
            series[tid] = key

    # Core: pairwise links on two shared debaters.
    by_person: dict[int, list[int]] = {}
    for tid, field in attended.items():
        for pid in field:
            by_person.setdefault(pid, []).append(tid)
    shared: dict[tuple[int, int], int] = {}
    for tids in by_person.values():
        tids.sort()
        for i, a in enumerate(tids):
            for b in tids[i + 1:]:
                shared[(a, b)] = shared.get((a, b), 0) + 1
    adj: dict[int, set[int]] = {tid: set() for tid in attended}
    for (a, b), n in shared.items():
        if n >= 2:
            adj[a].add(b)
            adj[b].add(a)
    seen: set[int] = set()
    comps: list[list[int]] = []
    for start in adj:
        if start in seen:
            continue
        stack, comp = [start], []
        seen.add(start)
        while stack:
            node = stack.pop()
            comp.append(node)
            for nxt in adj[node]:
                if nxt not in seen:
                    seen.add(nxt)
                    stack.append(nxt)
        comps.append(comp)
    # Ties broken on the smallest id so two publishes of one database agree.
    comps.sort(key=lambda c: (-len(c), min(c)))
    circuit = set(comps[0])

    # Attachment: widen the circuit until it stops growing.
    circuit_people = set().union(*(attended[t] for t in circuit))
    circuit_schools = set().union(*(schools.get(t, set()) for t in circuit))
    circuit_series = {series[t] for t in circuit if t in series}
    outside = sorted(set(attended) - circuit)
    while True:
        joined = []
        for tid in outside:
            people = len(attended[tid] & circuit_people)
            named = schools.get(tid, set())
            common = len(named & circuit_schools)
            # Another edition of a tournament already in the circuit is the
            # same event on a thinner year: one witness of either kind will do.
            sibling = series.get(tid) in circuit_series
            if people >= 2 or (people >= 1 and common >= 2) or \
                    (sibling and (people >= 1 or common >= 1)) or \
                    (not attended[tid] and named and common >= min(2, len(named))):
                joined.append(tid)
        if not joined:
            break
        for tid in joined:
            circuit.add(tid)
            circuit_people |= attended[tid]
            circuit_schools |= schools.get(tid, set())
            if tid in series:
                circuit_series.add(series[tid])
        outside = [t for t in outside if t not in circuit]

    doomed = sorted(outside)
    if not doomed:
        return 0, 0
    marks = ",".join("?" * len(doomed))
    matches = conn.execute(
        f"SELECT COUNT(*) FROM matches WHERE tourn_id IN ({marks})", doomed).fetchone()[0]
    for tid, name in conn.execute(
            f"SELECT tourn_id, name FROM tournaments WHERE tourn_id IN ({marks})", doomed):
        log.info("  weakly attached: %s %s (%d debaters, %d schools in common)",
                 tid, name, len(attended[tid] & circuit_people),
                 len(schools.get(tid, set()) & circuit_schools))
    field = sorted({pid for tid in doomed for pid in attended[tid]})
    _delete_tournaments(conn, doomed)
    # Anyone whose whole career was inside those tournaments now has no entry,
    # so the pocket cut below cannot see them - its graph is built from
    # entries. Remove them here or they ship as debaters with no rounds.
    for i in range(0, len(field), 400):
        chunk = field[i:i + 400]
        pm = ",".join("?" * len(chunk))
        conn.execute(
            f"DELETE FROM debaters WHERE person_id IN ({pm}) AND person_id NOT IN"
            f" (SELECT person_id FROM entry_debaters)", chunk)
    log.info("dropped %d tournaments sharing fewer than two debaters with the"
             " circuit (%d matches)", len(doomed), matches)
    return len(doomed), matches


def _drop_disconnected_pockets(conn: sqlite3.Connection) -> tuple[int, int, int]:
    """Debaters who never met the circuit this table is a table of.

    A rating is a summary of results against the field a debater actually
    faced, so a group that plays only itself carries numbers on a scale nobody
    else shares. Ranking them together implies a comparison the data never
    made: put a self-contained league's best debater beside the circuit's and
    the two numbers look like they mean the same thing, and they do not.

    Take the who-played-whom graph and keep the component everything else hangs
    off. As of writing that is 23,511 of 25,419 people; the other 1,908 sit in
    49 islands, and every one of the large ones names itself:

        521  Northeastern ProAms, UNC, Vassar - COLLEGE parliamentary debate
        475  KC Parliamentary Debate League, entire seasons of it
        239  Eastview Invitational / Letterian State, a 2025 circuit of its own
        201  Thomas S Foley Memorial, self-contained since 2017
         45  UDL Apr 6, and 41 more in a NYC Urban Debate League club
         36  SNFI Week 4 - a summer institute

    Some of those genuinely are parliamentary debate. That is not the point:
    they are not THIS pool, and the rating cannot know how they would fare in
    it.

    "Nearly unconnected" was tested and deliberately not implemented. Requiring
    two meetings on an edge before it counts shatters the main pool as well -
    the giant component falls from 23,511 to 6,865, because most debaters never
    face the same opponent twice - so the threshold cannot tell a weak link from
    an ordinary one. Full disconnection is the only cut this graph supports.

    Their matches go too. Every match of theirs has both sides inside the same
    island, by definition of the component, so nothing in the retained pool
    loses a round; leaving them would inflate tournament debate counts and
    reproduce finding A - a tournament rendering "0 debaters · N debates".
    The tournaments then empty out and step 4 drops them.

    Returns (people, matches, components).
    """
    members: dict[int, list[int]] = {}
    for eid, pid in conn.execute("SELECT entry_id, person_id FROM entry_debaters"):
        members.setdefault(eid, []).append(pid)

    adj: dict[int, set[int]] = {}
    # Partners are connected too, and this is not a nicety. Debating WITH
    # someone is as much a link to the pool as debating against them, and
    # leaving it out let the boundary run straight through a partnership:
    # three entries paired a debater in the main pool with one in an island, so
    # deleting the island partner took the entry's matches - and the retained
    # partner's rounds - with it. An edge on the shared entry keeps a
    # partnership on one side of the cut, whichever side that is.
    for people in members.values():
        for i, a in enumerate(people):
            for b in people[i + 1:]:
                if a != b:
                    adj.setdefault(a, set()).add(b)
                    adj.setdefault(b, set()).add(a)
    for gov, opp in conn.execute(
            "SELECT gov_entry, opp_entry FROM matches"
            " WHERE gov_entry IS NOT NULL AND opp_entry IS NOT NULL"):
        for a in members.get(gov, ()):
            for b in members.get(opp, ()):
                if a != b:
                    adj.setdefault(a, set()).add(b)
                    adj.setdefault(b, set()).add(a)
    if not adj:
        return 0, 0, 0


    seen: set[int] = set()
    comps: list[list[int]] = []
    for start in adj:
        if start in seen:
            continue
        stack, comp = [start], []
        seen.add(start)
        while stack:
            node = stack.pop()
            comp.append(node)
            for nxt in adj[node]:
                if nxt not in seen:
                    seen.add(nxt)
                    stack.append(nxt)
        comps.append(comp)
    if len(comps) < 2:
        # One component is a connected pool, which is zero pockets. Reporting
        # "1 pocket" beside "0 people removed" reads as a silent failure.
        return 0, 0, 0

    comps.sort(key=len, reverse=True)
    doomed = [pid for comp in comps[1:] for pid in comp]
    matches = 0
    for i in range(0, len(doomed), 400):
        chunk = doomed[i:i + 400]
        marks = ",".join("?" * len(chunk))
        entries = [r[0] for r in conn.execute(
            f"SELECT DISTINCT entry_id FROM entry_debaters"
            f" WHERE person_id IN ({marks})", chunk)]
        for j in range(0, len(entries), 400):
            ec = entries[j:j + 400]
            em = ",".join("?" * len(ec))
            mids = [r[0] for r in conn.execute(
                f"SELECT match_id FROM matches WHERE gov_entry IN ({em})"
                f" OR opp_entry IN ({em})", ec + ec)]
            matches += len(mids)
            for k in range(0, len(mids), 400):
                mc = mids[k:k + 400]
                mm = ",".join("?" * len(mc))
                conn.execute(
                    f"DELETE FROM speaker_points WHERE ballot_id IN"
                    f" (SELECT ballot_id FROM ballots WHERE match_id IN ({mm}))", mc)
                conn.execute(f"DELETE FROM ballots WHERE match_id IN ({mm})", mc)
                conn.execute(f"DELETE FROM matches WHERE match_id IN ({mm})", mc)
        # speaker_points is keyed on the PERSON as well as the ballot, so it
        # has to be cleared here too - the placeholder rule at 3d already does
        # this and these two did not, which left 841 rows behind whose debater
        # no longer exists. They still counted toward the judges' speaker
        # histograms, which do ship.
        conn.execute(f"DELETE FROM speaker_points WHERE person_id IN ({marks})", chunk)
        conn.execute(f"DELETE FROM entry_debaters WHERE person_id IN ({marks})", chunk)
        conn.execute(f"DELETE FROM debaters WHERE person_id IN ({marks})", chunk)
    log.info("dropped %d debaters in %d pockets disconnected from the main pool"
             " (%d matches)", len(doomed), len(comps) - 1, matches)
    return len(doomed), matches, len(comps) - 1


def _sweep_orphan_speaks(conn: sqlite3.Connection) -> int:
    """Speaker points whose debater no longer exists.

    Every rule that removes a person is supposed to clear these, and for a while
    two of them did not, which left 841 rows behind - still counted into the
    judges' speaker histograms, which ship. Fixing those rules stops NEW orphans;
    it cannot remove the ones already in a database, because the people they
    point at are long gone and there is nothing left to match on.

    So this sweeps by the condition itself rather than by any particular cause.
    It is cheap, it is idempotent, and it means an orphan cannot outlive the bug
    that made it.
    """
    n = conn.execute(
        "DELETE FROM speaker_points WHERE person_id IS NOT NULL"
        " AND person_id NOT IN (SELECT person_id FROM debaters)").rowcount
    if n:
        log.info("swept %d speaker-point rows whose debater is gone", n)
    return n


def _quarantine_initialism_people(conn: sqlite3.Connection) -> tuple[int, int]:
    """Entries whose CODE was parsed as a competitor.

    The sibling of ``_quarantine_school_codes``, on the other side of the same
    fault. A tab room names an entry after its members' initials - Tabroom holds
    ``"Harvard DH"``, ``"Q300 Farraj & Liang & Wang"`` - and the ingest split
    that into a school and a person, so the archive grew a debater called "DH"
    who sat at Harvard on a rating of 1767, and one called "FWM" whose letters
    are three surnames. The single entry "Harvard DH" produced TWO of them,
    "DH" and "DH (Harvard)".

    **150 of these were rated and 92 reached the site.** They are not people, so
    they are unlinked rather than corrected: there is nothing to correct them
    to, and a phantom partner does real harm beyond its own row - partner credit
    is split with it, so the debater who actually competed is paid half.

    114 of the 150 share their entry with a properly named debater, and those
    rounds stay rated with the real person now holding sole credit. The other 41
    entries are codes end to end; those sides end up with nobody linked, which
    is what "Tabroom never published who debated" should look like, and matches
    the rule ratings already applies - a round needs a person on both sides.

    The test is the whole undecorated name being two to four capitals. It is
    deliberately not "looks like initials": "AJ Patel" keeps its row, and so
    does any name carrying a single lower-case letter. Returns (people, links).
    """
    doomed = []
    for pid, display in conn.execute(
            "SELECT person_id, display_name FROM debaters"
            " WHERE display_name IS NOT NULL"):
        bare = _NAME_CODE_RE.sub("", display)
        bare = re.sub(r"\s*\([^()]*\)\s*$", "", bare).strip()
        if _INITIALISM_RE.match(bare):
            doomed.append(pid)
    if not doomed:
        return 0, 0
    links = 0
    for i in range(0, len(doomed), 500):
        chunk = doomed[i:i + 500]
        marks = ",".join("?" * len(chunk))
        links += conn.execute(
            f"SELECT COUNT(*) FROM entry_debaters WHERE person_id IN ({marks})",
            chunk).fetchone()[0]
        conn.execute(
            f"DELETE FROM speaker_points WHERE person_id IN ({marks})", chunk)
        conn.execute(
            f"DELETE FROM entry_debaters WHERE person_id IN ({marks})", chunk)
        conn.execute(
            f"DELETE FROM debaters WHERE person_id IN ({marks})", chunk)
    log.info("quarantined %d entry codes parsed as debaters (%d entry links)",
             len(doomed), links)
    return len(doomed), links


# Labels a coach typed into the school field as a joke or a club name, that hide
# a real programme. Each one was found with real debaters under it: the
# Stuyvesant pair the NPDL ranked #3 in New York were filed under "Rodda's
# Disciples". Nulled here, then _rehome_debaters fills the school back in from
# the person's other entries. A label is only listed once it has been checked
# against the entries that carry it; a real school that merely sounds odd
# ("Academy of Darn" is fictional, "Rowlings" is real) does not belong here.
JOKE_SCHOOLS = {"rodda's", "papaya valley", "hogwarts", "tropicality", "cornpacobilly"}
PLACEHOLDER_SCHOOLS = {"null", "none", "n/a", "tbd", "independent debater"}

# A six-letter camel-cased code is a tab room's own abbreviation of a school -
# "SalHil" for Salem Hills, "HorMan" for Horace Mann - and reached the page as a
# school in its own right. 76 of them covered 378 debaters.
_TRUNCATED_CODE_RE = re.compile(r"^[A-Z][a-z]{2}[A-Z][a-z]{2}$")


def _null_forename_schools(conn: sqlite3.Connection) -> int:
    """Entries whose "school" is the debater's own first name.

    The code parser reads the trailing token of an entry code as team initials
    and the rest as the school, so a code of "Aisha Khan" files Khan under a
    school called Aisha. identity.resolve_all already declines to give a PERSON
    that school; this clears it from the ENTRY too, where it fed the school
    tables and the per-tournament field counts. The test is exact: the school
    string must equal the first name of someone linked to that very entry.
    """
    firsts: dict[int, set[str]] = {}
    try:
        for r in conn.execute("SELECT person_id, first FROM students WHERE first IS NOT NULL"):
            firsts.setdefault(r["person_id"], set()).add(r["first"].strip().lower())
    except sqlite3.OperationalError:
        pass
    doomed = []
    for r in conn.execute(
            "SELECT e.entry_id, e.school, e.name, ed.person_id FROM entries e"
            " JOIN entry_debaters ed USING (entry_id)"
            " WHERE e.school IS NOT NULL AND e.school NOT LIKE '% %'"):
        school = r["school"].strip().lower()
        own = set(firsts.get(r["person_id"], ()))
        label = (r["name"] or "").strip()
        if label and " " in label and not re.search(r"[&+/,]| and ", label, re.I):
            own.add(label.split()[0].lower())       # a one-person full-name label
        if school in own:
            doomed.append(r["entry_id"])
    doomed = sorted(set(doomed))
    for i in range(0, len(doomed), 400):
        chunk = doomed[i:i + 400]
        conn.execute(
            f"UPDATE entries SET school=NULL WHERE entry_id IN ({','.join('?' * len(chunk))})",
            chunk)
    if doomed:
        log.info("cleared a forename used as the school on %d entries", len(doomed))
    return len(doomed)


def _without_joke(label: str) -> str | None:
    """The label with its joke removed: "Brooklyn Tech/Rodda's Disciples" keeps
    Brooklyn Tech, "Rodda's Discipl" keeps nothing."""
    low = label.strip().lower()
    if low in PLACEHOLDER_SCHOOLS:
        return None
    if not any(j in low for j in JOKE_SCHOOLS):
        return label
    parts = [p.strip() for p in label.split("/")]
    kept = [p for p in parts if p and not any(j in p.lower() for j in JOKE_SCHOOLS)]
    return "/".join(kept) or None


def _null_joke_schools(conn: sqlite3.Connection) -> int:
    n = 0
    for table in ("entries", "debaters"):
        for r in conn.execute(f"SELECT DISTINCT school FROM {table} WHERE school IS NOT NULL").fetchall():
            fixed = _without_joke(r["school"])
            if fixed == r["school"]:
                continue
            n += conn.execute(f"UPDATE {table} SET school=? WHERE school=?",
                              (fixed, r["school"])).rowcount
            if table == "debaters":
                # The label rides in the display name too; _rehome_debaters
                # only re-decorates a name whose school it changes, and it
                # reads a still-decorated name as a deliberate choice.
                conn.execute(
                    "UPDATE debaters SET display_name=TRIM(REPLACE(display_name, ?, ?))"
                    " WHERE display_name LIKE ?",
                    (f"({r['school']})", f"({fixed})" if fixed else "", f"%({r['school']})"))
    if n:
        log.info("nulled or trimmed %d joke or placeholder school labels", n)
    return n


def _split_schools_by_state(conn: sqlite3.Connection) -> int:
    """"Cleveland" is two schools, and the tournament's state says which.

    Cleveland High School in Portland and Cleveland in Los Angeles both register
    as "Cleveland", so one label mixed 77 California entries with 23 Oregon ones
    while a separate "Cleveland (OR)" already carried 140 debaters. Westview and
    Summit have the same shape. Where a state-suffixed sibling exists, an entry
    with the bare label at a tournament in that state is moved to the sibling.
    Only the bare label at a tournament IN the sibling's state moves; everything
    else stays, because the bare label is also a real school somewhere.
    """
    labels = {r["school"] for r in conn.execute(
        "SELECT DISTINCT school FROM entries WHERE school IS NOT NULL")}
    siblings: dict[str, dict[str, str]] = {}
    for label in labels:
        m = re.match(r"^(.*\S)\s*\(([A-Z]{2})\)$", label)
        if m and m.group(1) in labels:
            siblings.setdefault(m.group(1), {})[m.group(2)] = label
    moved = 0
    for bare, by_state in siblings.items():
        for state, full in by_state.items():
            moved += conn.execute(
                "UPDATE entries SET school=? WHERE school=? AND tourn_id IN"
                " (SELECT tourn_id FROM tournaments WHERE UPPER(TRIM(state))=?)",
                (full, bare, state)).rowcount
    if moved:
        log.info("moved %d entries from a bare school label to its state-suffixed"
                 " sibling (%s)", moved, ", ".join(sorted(siblings)[:6]))
    return moved


def _expand_truncated_codes(conn: sqlite3.Connection) -> int:
    """"SalHil" -> "Salem Hills", where exactly one school in the data fits."""
    names = [r["school"] for r in conn.execute(
        "SELECT DISTINCT school FROM entries WHERE school IS NOT NULL")]
    fulls = [n for n in names if " " in n and not _TRUNCATED_CODE_RE.match(n)]
    expanded = 0
    for code in [n for n in names if _TRUNCATED_CODE_RE.match(n)]:
        a, b = code[:3].lower(), code[3:].lower()
        if b in ("deb", "spe", "tea", "for"):
            continue   # "ParDeb", "WesDeb": the second word is not the school
        hits = {n for n in fulls
                if len(n.split()) >= 2
                and n.split()[0].lower().startswith(a)
                and any(w.lower().startswith(b) for w in n.split()[1:])}
        if len(hits) != 1:
            continue
        full = next(iter(hits))
        for table in ("entries", "debaters"):
            expanded += conn.execute(f"UPDATE {table} SET school=? WHERE school=?",
                                     (full, code)).rowcount
        conn.execute("UPDATE debaters SET display_name=REPLACE(display_name, ?, ?)"
                     " WHERE display_name LIKE ?", (f"({code})", f"({full})", f"%({code})"))
    if expanded:
        log.info("expanded truncated school codes on %d rows", expanded)
    return expanded


_INITIAL_ONLY_RE = re.compile(r"^(?:[A-Z]\.\s*)+[^\s]+$")


def _rehome_debaters(conn: sqlite3.Connection) -> dict[str, int]:
    """Give every debater the school of the entries that survived cleaning.

    debaters.school is set at build time from ALL of a person's entries, so a
    real 2022 debater whose name was merged with a fictional 2026 one carried
    the fictional school ("Humbolton") after the fictional tournaments had
    been removed. Re-derived here, at the end, from what is left: a debater
    whose school no longer appears on any surviving entry of theirs takes the
    commonest school over those entries (ties to the most recent), and one with
    no school takes it when the entries agree on one. A school that IS on a
    surviving entry stays, since the directory-based fixes above have already
    had their say on it. The display name's "(School)" decoration is rewritten
    to match, and the literal string "null" never ships.

    Whether the name identifies a person is debater_ratings.name_certain,
    computed by _name_certain when the ratings are written.
    """
    votes: dict[int, Counter] = defaultdict(Counter)
    latest: dict[tuple[int, str], str] = {}
    for r in conn.execute(
            "SELECT ed.person_id AS pid, e.school AS school, t.start AS start"
            " FROM entry_debaters ed JOIN entries e USING (entry_id)"
            " JOIN tournaments t USING (tourn_id)"
            " WHERE e.school IS NOT NULL AND TRIM(e.school) <> ''"
            " AND LOWER(TRIM(e.school)) <> 'null'"):
        votes[r["pid"]][r["school"]] += 1
        key = (r["pid"], r["school"])
        if (r["start"] or "") > latest.get(key, ""):
            latest[key] = r["start"] or ""
    rehomed = 0
    for r in conn.execute(
            "SELECT person_id, display_name, school FROM debaters").fetchall():
        pid = r["person_id"]
        counts = votes.get(pid) or {}
        current = r["school"]
        if current is not None and str(current).strip().lower() == "null":
            current = None
        display = r["display_name"] or ""
        bare = _DECORATION_RE.sub("", display).strip()
        deco = display.strip()[len(bare):].strip().lower()
        decorated = bool(deco) and deco not in ("(null)", "(none)", "(unknown)")
        if current in counts or (current is None and decorated) or not counts:
            school = current
        else:
            school = max(counts, key=lambda s: (counts[s], latest.get((pid, s), "")))
        if school == r["school"]:
            continue                       # nothing moved; leave the name alone
        if "?" in bare:
            new_display = f"{bare} ({school or 'unknown'})"
        elif bare:
            new_display = f"{bare} ({school})" if school else bare
        else:
            new_display = display
        rehomed += 1
        conn.execute(
            "UPDATE debaters SET school=?, display_name=? WHERE person_id=?",
            (school, new_display, pid))
    log.info("rehomed %d debaters to the school of their surviving entries", rehomed)
    return {"debaters_rehomed": rehomed}


def _quarantine_school_codes(conn: sqlite3.Connection) -> int:
    """Drop schools that are really Tabroom's anonymised entry codes.

    Some tab rooms hide school identity: every entry at the CHSSA state
    championship, the GGSA and CFL series and the Yale Invitational is coded
    rather than named, and the code lands in the school field. The result is a
    school called "AN" (96 debaters), "AG" (88), "AB" (86) - 135 of them, 2,210
    debaters, running AA..AZ, BA..BZ and the bare single letters, which is the
    generated sequence rather than anything a coach typed. Confirmed at the
    source: those entries' codes read "AD Lindemuth & Twomey", so the school is
    the code's leading token.

    They are quarantined rather than canonicalised because there is nothing to
    canonicalise to - the code is anonymous by design, and two tournaments'
    "AD" are two different schools. The page shows "-", which is the honest
    answer; "AN" is not.

    Leaving them was worse than cosmetic. ``rankings.canonicalise`` matched a
    code against any canonical name beginning with those letters, so AG became
    Aveson Global Leadership Academy and AB became Abraham Lincoln - complete
    with that school's region - in ``school_c``, in the schools table, and in
    ``identity``'s same-school test for merging duplicate accounts.

    The length cut is safe here: the NPDL directory's shortest short name is
    three characters (BOW, CCA, GPA, OES), so no real school in it can be
    mistaken for a code.
    """
    codes = sorted({row[0] for table in ("entries", "debaters")
                    for row in conn.execute(
                        f"SELECT DISTINCT school FROM {table}"
                        f" WHERE school IS NOT NULL")
                    if _ENTRY_CODE_RE.match(row[0])})
    for code in codes:
        for table in ("entries", "debaters"):
            conn.execute(f"UPDATE {table} SET school=NULL WHERE school=?", (code,))

    # The school rides along in the display name too - "Neel Chatterjee (AF)" -
    # and that is where it was actually visible, because the page prints the
    # name far more often than the school column. Cleared separately, and driven
    # off the NAME rather than off the school column, so that a second run still
    # finds these: the first run nulls the school, after which there is nothing
    # left to derive the code from. 2,442 names carried one.
    #
    # Only a trailing one- or two-letter parenthetical goes. That is the shape
    # `_undecorated` treats as the school decoration, no real school is spelled
    # that way, and an identity marker like "Liu/Chen? #1234" does not match it.
    named = 0
    for pid, display in conn.execute(
            "SELECT person_id, display_name FROM debaters"
            " WHERE display_name IS NOT NULL").fetchall():
        m = _NAME_CODE_RE.search(display)
        if not m:
            continue
        conn.execute("UPDATE debaters SET display_name=? WHERE person_id=?",
                     (display[:m.start()].strip(), pid))
        named += 1
    if named:
        log.info("cleared an entry code from %d display names", named)
    if codes:
        log.info("quarantined %d entry codes used as school names: %s",
                 len(codes), ", ".join(codes[:12]))
    return len(codes)


def _collapse_school_variants(conn: sqlite3.Connection,
                              index: dict | None = None) -> int:
    """Fold "MenloAtherton" and "Menlo Atherton" back into "Menlo-Atherton".

    One school reaches us spelled several ways - "H.H. Dow", "HHDow", "H.HDow",
    "HH Dow" - because every tab room types it afresh. Left alone each spelling
    is a separate school, which inflates the singleton count, undercounts the
    per-school statistics, and quietly weakens identity resolution: the
    duplicate-account and transfer rules compare schools for equality, so two
    records of the same debater that disagree on punctuation never merge.

    Punctuation is only the easy half. ``config.school_key`` folds spelling and
    spacing, so it catches "HHDow" but not "Evergreen" against "Evergreen
    Valley", "Cupert" against "Cupertino", or "Ashland HS Speech and Debate"
    against "Ashland" - different words, same school. Those need the NPDL's own
    directory, which is what ``index`` is, and which already decides ``school_c``
    on the site. Two spellings that resolve to one directory record ARE one
    school, so they are grouped as one here too; without the directory (offline)
    the pass degrades to the punctuation-only behaviour it had before.

    Grouping is transitive - a union of the two rules rather than a choice
    between them - so "Cupert" reaching Cupertino by the directory and
    "cupertino" reaching it by punctuation land in the same group rather than
    two overlapping ones.

    The winner is the most common EXISTING spelling, not a canonical form of our
    own invention - the page should show a name somebody actually typed, and the
    directory's own form is often not one ("Henry M. Gunn Senior High School"
    against the 228 entries that say "Gunn"). Ties go to the longer spelling,
    which keeps the punctuated "Harvard-Westlake" over "Harvard Westlake".

    This does not conflate two genuinely different schools that happen to share
    a name: schools are keyed by name throughout, so a second "St Mary's" was
    already indistinguishable from the first before this ran.
    """
    counts: dict[str, int] = {}
    for table in ("entries", "debaters"):
        for school, n in conn.execute(
                f"SELECT school, COUNT(*) FROM {table}"
                f" WHERE school IS NOT NULL GROUP BY school"):
            counts[school] = counts.get(school, 0) + n

    parent: dict[str, str] = {s: s for s in counts}

    def find(s: str) -> str:
        while parent[s] != s:
            parent[s] = parent[parent[s]]
            s = parent[s]
        return s

    def union(a: str, b: str) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[ra] = rb

    first: dict[str, str] = {}
    for school in counts:
        key = _school_key(school)
        if len(key) < 2:
            continue
        for tag in (("k", key),
                    ("c", _canonical_name(school, index))):
            if tag[1] is None:
                continue
            if tag in first:
                union(school, first[tag])
            else:
                first[tag] = school

    groups: dict[str, list] = {}
    for school in counts:
        if len(_school_key(school)) >= 2:
            groups.setdefault(find(school), []).append(school)
    changed = 0
    for variants in groups.values():
        if len(variants) < 2:
            continue
        best = _group_label(variants, counts, index)
        for other in variants:
            if other == best:
                continue
            for table in ("entries", "debaters"):
                conn.execute(f"UPDATE {table} SET school=? WHERE school=?",
                             (best, other))
            changed += 1
    return changed


def _surnames_for_labels(conn: sqlite3.Connection, table: str) -> dict[str, set]:
    """Surnames of the debaters filed under each entry-label-shaped school."""
    if table == "debaters":
        sql = ("SELECT school, display_name FROM debaters"
               " WHERE school LIKE '% & %' AND display_name IS NOT NULL")
    else:
        sql = ("SELECT e.school, d.display_name FROM entries e"
               " JOIN entry_debaters ed USING (entry_id)"
               " JOIN debaters d USING (person_id)"
               " WHERE e.school LIKE '% & %' AND d.display_name IS NOT NULL")
    out: dict[str, set] = {}
    for school, name in conn.execute(sql):
        clean = re.sub(r"\s*\(.*\)$", "", name).strip()
        toks = [t for t in re.split(r"[^A-Za-z'-]+", clean) if t]
        # EVERY token, forename included, not just the surname. Cutting at the
        # surname alone leaves the forename behind, so "Mayukha Talinki & Tanvi"
        # would yield a school called "Mayukha".
        out.setdefault(school, set()).update(t.lower() for t in toks)
    return out


def _school_before_surname(raw: str, surnames: set) -> str | None:
    """Cut an entry label at the first debater name token in it.

    The directory branch above only recovers schools the NPDL directory knows,
    so a New York City UDL entry - "Q300 Farraj & Liang &" - matches nothing and
    is nulled, losing a school that is right there in the string. The debaters
    linked to the label supply the missing boundary: everything before the first
    of their name tokens is the school. Matching on every token rather than the
    surname is what makes "Yorba Linda Jonathan Chi & Brian" yield "Yorba Linda"
    instead of "Yorba Linda Jonathan".

    Returns None when that leaves nothing, which is the honest answer for a label
    that is only names ("Mayukha Talinki & Tanvi").
    """
    toks = raw.split()
    for i, tok in enumerate(toks):
        bare = re.sub(r"[^A-Za-z'-]", "", tok).lower()
        if bare and bare in surnames:
            head = " ".join(toks[:i]).strip(" &,-")
            if len(head) < 2:
                return None
            # A recovered "School 4" or "9" is no better than nothing.
            if PLACEHOLDER_SCHOOL_RE.search(head) or OPAQUE_SCHOOL_RE.search(head):
                return None
            return head
    return None


def _recover_school_labels(conn: sqlite3.Connection, rankings, index: dict,
                           table: str) -> tuple[int, int]:
    """Pull a real school out of a string that is really a whole entry label.

    Registrations sometimes put "<school> <name> & <name>" in the school field, so
    a debater arrives filed under "Yorba Linda Jonathan Chi & Brian".

    ``rankings.canonicalise`` already resolves these: it falls back to prefix
    matching against the NPDL directory, which is exactly the shape of the problem,
    and returns the canonical record. An earlier version of this function walked
    progressively shorter prefixes itself and asked only whether each *matched* -
    which quietly did nothing, because the full noisy string matches on the very
    first try and the loop then kept the raw text it was supposed to replace. Use
    the returned record, not the fact that one exists.

    ``display_name`` carries the same string in parentheses, so it is rewritten in
    step; otherwise the school is fixed in one column and still wrong in the one
    the page actually prints.

    Returns ``(fixed, nulled)``.
    """
    fixed = nulled = 0
    suspects = [r["school"] for r in conn.execute(
        f"SELECT DISTINCT school FROM {table} WHERE school IS NOT NULL"
        " AND school LIKE '% & %'")]
    has_name = table == "debaters"
    surnames = _surnames_for_labels(conn, table)
    for raw in suspects:
        rec = _canonicalise(raw, index)
        if rec is None:
            # canonicalise's fuzzy branch ignores directory keys shorter than four
            # characters, so a genuinely short school name ("BOW") is only found by
            # its exact-match branch - which needs the school on its own. Walking
            # the prefixes gives it that chance before giving up and nulling.
            toks = raw.split()
            for k in range(len(toks) - 1, 0, -1):
                rec = _canonicalise(" ".join(toks[:k]), index)
                if rec is not None:
                    break
        good = (rec["short"] or rec["name"]) if rec else None
        if not good:
            good = _school_before_surname(raw, surnames.get(raw, set()))
        if good and good != raw:
            conn.execute(f"UPDATE {table} SET school=? WHERE school=?", (good, raw))
            fixed += 1
        elif not good:
            conn.execute(f"UPDATE {table} SET school=NULL WHERE school=?", (raw,))
            nulled += 1
        else:
            continue
        if has_name:
            # Only the exact parenthetical is touched, so "Liu/Chen? #1234" and
            # any other identity marker is left alone.
            conn.execute(
                "UPDATE debaters SET display_name = REPLACE(display_name, ?, ?)"
                " WHERE display_name LIKE ?",
                (f"({raw})", f"({good})" if good else "", f"%({raw})%"))
    if has_name:
        conn.execute("UPDATE debaters SET display_name = TRIM(display_name)")
    return fixed, nulled


def _ensure_columns(conn: sqlite3.Connection, table: str,
                    columns: dict[str, str]) -> list[str]:
    """Add any column the schema has grown since this database was created.

    ``CREATE TABLE IF NOT EXISTS`` silently leaves an existing table alone, so
    a new column would otherwise only appear on a database built from scratch.
    """
    have = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
    added = []
    for name, decl in columns.items():
        if name not in have:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {decl}")
            added.append(name)
    return added


# --- cleaning ---------------------------------------------------------------

def _phase(name: str, t0: float) -> float:
    """Report how long a cleaning phase took, and return a fresh mark.

    Cleaning is the one step here that can run for hours on a large format, and
    it used to print nothing at all until it finished - so a pathological phase
    was indistinguishable from a hung process. It cost eight hours once, on an
    unindexed `UPDATE entries SET school=? WHERE school=?` run per distinct
    school: 16,740 schools over 340,779 public-forum entries, 5.7 billion row
    visits. Whatever the next one turns out to be, it should announce itself.
    """
    import time
    now = time.perf_counter()
    log.info("  clean: %-34s %6.1fs", name, now - t0)
    return now


def clean(conn: sqlite3.Connection) -> dict:
    """Quarantine rows that should not be trusted, and tidy the text fields."""
    import time
    _t0 = time.perf_counter()
    stats: dict[str, int] = {}

    # 1. Practice / test tournaments are not competition results.
    junk = [
        r["tourn_id"] for r in conn.execute("SELECT tourn_id, name FROM tournaments")
        if JUNK_NAME_RE.search(r["name"] or "")
    ]
    _delete_tournaments(conn, junk)
    stats["junk_tournaments_removed"] = len(junk)
    _t = _phase("1 junk tournaments", _t0)

    # 1b. Synthetic brackets and placeholder school labels.
    #
    #     Two separate things, and they want different treatment. A tournament
    #     whose entrants are mostly "School 1", "School 2" ... is a test bracket
    #     and goes entirely. A REAL tournament that happens to carry one such
    #     label keeps its rounds - they were really debated - but loses the
    #     label, because "School 4" tells a reader nothing true.
    #     Measure the placeholder share over the debater's ROSTER-RESOLVED
    #     school, not the entry code. The entry-code version condemned the
    #     California Middle School State Championship - a real tournament whose
    #     entry codes are anonymised but whose debaters resolve to Young Genius,
    #     BASIS Independent and Brooks. The roster school clears it, and catches
    #     far more of the real contamination: the NSDA ships tab-training data
    #     under a fixed synthetic roster (Pedro Francesco, PHIL DAVISON, Francis
    #     Cole ...) which reaches us as "National Qualifying Tournament District
    #     4", "Christmas Speech and Debate" and "The LD Showdown" - 3,495 matches
    #     in that last one alone.
    #
    #     This runs BEFORE the school-name tidying and label recovery below,
    #     and that ordering is load-bearing. Phase 2b nulls any school absent
    #     from the NPDL directory; "School 4" is of course absent, so running
    #     this afterwards sees NULL everywhere, detects nothing, and silently
    #     leaves all 3,495 LD Showdown matches in the ratings.
    ph_by_tourn: dict[int, list[int]] = {}
    for tid, school in conn.execute(
            "SELECT e.tourn_id, COALESCE(d.school, e.school) FROM entry_debaters ed"
            " JOIN entries e USING (entry_id) JOIN debaters d USING (person_id)"):
        if school is None:
            continue
        rec = ph_by_tourn.setdefault(tid, [0, 0])
        rec[1] += 1
        if PLACEHOLDER_SCHOOL_RE.search(school):
            rec[0] += 1
    # Named>=4 so a three-entry fragment cannot be condemned by one label.
    synthetic = [t for t, (ph, named) in ph_by_tourn.items()
                 if named >= 4 and ph / named > 0.6]
    _delete_tournaments(conn, synthetic)
    # Whatever placeholder labels survive at real tournaments become NULL: an
    # absent school is honest, an invented one is not.
    nulled_ph = 0
    def _meaningless(name: str) -> bool:
        return bool(PLACEHOLDER_SCHOOL_RE.search(name)
                    or OPAQUE_SCHOOL_RE.search(name))

    for (school,) in conn.execute(
            "SELECT DISTINCT school FROM entries WHERE school IS NOT NULL").fetchall():
        if _meaningless(school):
            nulled_ph += conn.execute(
                "UPDATE entries SET school=NULL WHERE school=?", (school,)).rowcount
    for (school,) in conn.execute(
            "SELECT DISTINCT school FROM debaters WHERE school IS NOT NULL").fetchall():
        if _meaningless(school):
            conn.execute("UPDATE debaters SET school=NULL WHERE school=?", (school,))
    # REJECTED: propagating "synthetic" along the shared demo roster. The school
    # rule catches the seed brackets but not their siblings, because a demo person
    # picks up a real-looking school ("Al-Hadi", "Strake Jesuit") from another demo
    # event. The obvious next move is to mark the fixed NSDA cast and remove any
    # tournament whose field is mostly that cast, guarded by "these people are seen
    # nowhere else" - a fictional debater cannot compete elsewhere.
    #
    # Measured, that guard selects SUMMER CAMPS: VBI, NSD, the National Symposium
    # for Debate, Michigan Summer Institute, Gonzaga Debate Institute - 7.9k LD,
    # 14.3k PF and 4.5k policy matches. Campers are real people who simply never
    # appear elsewhere in that format, so "seen nowhere else" does not mean
    # fictional. The guard fails in the direction that deletes real results, which
    # is the expensive direction. The residual demo brackets it would have caught
    # are small (the largest is 1,897 matches, ~0.3% of PF) and are left in rather
    # than paid for with real data.
    stats["synthetic_bracket_tournaments_removed"] = len(synthetic)
    stats["placeholder_school_labels_nulled"] = nulled_ph
    _t = _phase("1b synthetic brackets", _t)

    # 1c. Camp and institute tournaments: real debates, but practice under
    #     instruction. Removed from the rated pool - about 2% of matches.
    camps = [t for t, name, start in conn.execute(
        "SELECT tourn_id, name, start FROM tournaments")
        if is_camp_tournament(name, start)]
    _delete_tournaments(conn, camps)
    stats["camp_tournaments_removed"] = len(camps)
    _t = _phase("1c camp tournaments", _t)

    # 1c2. The same tournament entered twice.
    dupes = _drop_duplicate_tournaments(conn)
    stats["duplicate_tournaments_removed"] = len(dupes)
    _t = _phase("1c2 duplicate tournaments", _t)

    # 1d. Events this format's own rules reject. Re-applied on every clean,
    #     because a database ingested under older rules keeps what they let in.
    ev, ev_matches = _drop_non_format_events(conn)
    stats["non_format_events_removed"] = ev
    stats["non_format_matches_removed"] = ev_matches
    _t = _phase("1d non-format events", _t)

    # 2. Tidy school names: stray whitespace and duplicated spacing make the
    #    same school look like three different ones.
    for row in conn.execute(
        "SELECT DISTINCT school FROM entries WHERE school IS NOT NULL"
    ).fetchall():
        raw = row["school"]
        tidy = re.sub(r"\s+", " ", raw).strip(" -–—,")
        if tidy != raw:
            conn.execute("UPDATE entries SET school=? WHERE school=?", (tidy, raw))
    conn.execute("UPDATE entries SET school=NULL WHERE TRIM(COALESCE(school,''))=''")
    _t = _phase("2 tidy school names", _t)

    # 2a. Entry codes that are not schools. Runs before recovery and collapsing,
    #     because both of those ask the directory what a string means and the
    #     directory has an answer for every one of these.
    stats["school_entry_codes_quarantined"] = _quarantine_school_codes(conn)
    _t = _phase("2a quarantine entry codes", _t)


    # 2b. Some registrations put the whole ENTRY LABEL in the school field, so the
    #     school comes through as "Yorba Linda Jonathan Chi & Brian" - a school
    #     followed by the partnership. Left alone it reaches the page as a school
    #     name, which is how a debater ended up filed under "Caleb Wang & Jacob Su".
    #
    #     The fix is data-driven rather than a regex on names: take the longest
    #     PREFIX of the string that matches the NPDL's own school directory. That
    #     recovers "Yorba Linda", "Lowell", "BOW" and so on, and correctly yields
    #     nothing for a label that is only names ("Mayukha Talinki & Tanvi"), where
    #     NULL is the honest answer.
    fixed = nulled = 0
    try:
        from . import rankings
        index = rankings.school_lookup()
    except Exception as exc:                      # offline, or the sheet moved
        log.warning("school directory unavailable (%s); skipping label recovery",
                    exc)
        index = None
    if index:
        # Both tables: `entries.school` is what the ratings fall back to, and
        # `debaters.school` is what the page shows. Fixing only one leaves the
        # other visibly wrong.
        for table in ("entries", "debaters"):
            f, n = _recover_school_labels(conn, rankings, index, table)
            fixed += f
            nulled += n
    # Anything still carrying " & " is an entry label by construction: the two
    # recovery branches above have both declined it. That happens when the names
    # IN the label belong to different people than the ones actually linked to
    # the entry - "PS 85 Avery Rodriguez & Brielle Montero De La" is filed under
    # Cruz and Brito - so there is no boundary to cut at. A wrong school on the
    # page is worse than none, and no real school in any of the four formats has
    # a spaced ampersand (checked: 22 such rows, all of them labels).
    #
    # The TRAILING ampersand is the same fault one character short, and it was
    # slipping through: ingest stores the entry code with its final surname
    # chopped off, so code "AK Hoang & Chen" arrives as school "AK Hoang &" -
    # nothing follows the ampersand, so "% & %" never matched it. 83 of these
    # reached the schools table as programmes, 98 open-division careers filed
    # under names like "Oaks Christian Baird &", "SD Liu &" and "Kefer &". They
    # are the residue of the entry codes handled in step 2a; the recovery branch
    # above still gets first refusal, so a label whose leading tokens are a real
    # school ("Oaks Christian Baird &") is recovered rather than nulled.
    for table in ("entries", "debaters"):
        nulled += conn.execute(
            f"UPDATE {table} SET school=NULL"
            f" WHERE school LIKE '% & %' OR TRIM(school) LIKE '%&'").rowcount
    stats["entry_labels_in_school_fixed"] = fixed
    stats["entry_labels_in_school_nulled"] = nulled
    _t = _phase("2b recover school labels", _t)

    # 2c. One school, several spellings. Runs after recovery so the schools that
    #     recovery just pulled out of entry labels are folded in too.
    stats["school_variants_collapsed"] = _collapse_school_variants(conn, index)
    _t = _phase("2c collapse school variants", _t)

    # 2d. Labels that are not the school at all: a debater's own forename, a
    #     coach's joke, a six-letter tab-room code; and one label that is two
    #     schools in two states.
    stats["forename_schools_nulled"] = _null_forename_schools(conn)
    stats["joke_schools_nulled"] = _null_joke_schools(conn)
    stats["schools_split_by_state"] = _split_schools_by_state(conn)
    stats["truncated_codes_expanded"] = _expand_truncated_codes(conn)
    _t = _phase("2d school label hygiene", _t)

    # 3. Speaker points that no scale can explain are not worth keeping.
    bad = conn.execute(
        "SELECT COUNT(*) FROM speaker_points WHERE points IS NOT NULL"
        " AND (points < 0 OR points > 100)"
    ).fetchone()[0]
    conn.execute(
        "DELETE FROM speaker_points WHERE points IS NOT NULL"
        " AND (points < 0 OR points > 100)"
    )
    stats["impossible_speaks_removed"] = bad
    _t = _phase("3 impossible speaker points", _t)

    # 3b. Tournaments dated outside any plausible season. Tabroom carries the
    #     occasional typo'd year - a policy tournament is recorded as starting
    #     2999-01-04 - and a single one of those invents a whole phantom season
    #     in season_ratings, which then reads as "the current season" to
    #     anything taking MAX(season).
    bad_season = conn.execute(
        "SELECT tourn_id, name, season FROM tournaments"
        " WHERE season IS NOT NULL AND (season < 1990 OR season > 2035)"
    ).fetchall()
    for row in bad_season:
        log.warning("tournament %s (%s) has implausible season %s; dropping",
                    row[0], row[1], row[2])
    if bad_season:
        ids = [r[0] for r in bad_season]
        marks = ",".join("?" * len(ids))
        conn.execute(
            f"DELETE FROM speaker_points WHERE ballot_id IN (SELECT ballot_id"
            f" FROM ballots WHERE match_id IN (SELECT match_id FROM matches"
            f" WHERE tourn_id IN ({marks})))", ids)
        conn.execute(
            f"DELETE FROM ballots WHERE match_id IN (SELECT match_id FROM matches"
            f" WHERE tourn_id IN ({marks}))", ids)
        conn.execute(
            f"DELETE FROM entry_debaters WHERE entry_id IN (SELECT entry_id"
            f" FROM entries WHERE tourn_id IN ({marks}))", ids)
        for table in ("matches", "rounds", "entries", "events", "tournaments"):
            conn.execute(f"DELETE FROM {table} WHERE tourn_id IN ({marks})", ids)
    stats["implausible_season_tournaments_removed"] = len(bad_season)
    _t = _phase("3b implausible seasons", _t)

    # 3c. The college circuit, found structurally rather than by name.
    #
    #     Name matching alone does not work here and the failure is not subtle:
    #     28 of the policy all-time top 50 were college debaters. The college
    #     policy circuit mostly does NOT announce itself - "Texas Open", "Open",
    #     "54th Annual JW Patterson Debates" - while plenty of high-school
    #     tournaments are hosted on campuses and carry a university's name, so a
    #     name rule is wrong in both directions at once.
    #
    #     What separates them is who enters. Seed from the handful of
    #     tournaments that ARE unambiguous (NDT and its qualifiers, CEDA, JW
    #     Patterson, West Point, Gonzaga's Jesuit Debates), take the chapters
    #     that competed there, and flag any tournament whose field is mostly
    #     those same chapters. University teams travel the college circuit and
    #     nowhere else, so the overlap is decisive. From 49 seeds this reaches
    #     211 tournaments - GSU National College, USC Alan Nichols, the West
    #     Point tournament - none of which say "college" in a way a regex would
    #     have caught.
    college_removed = 0
    if config.FORMAT not in config.COLLEGE_FORMATS:
        seeds = [r[0] for r in conn.execute(
                     "SELECT tourn_id, name, webname FROM tournaments")
                 if COLLEGE_CIRCUIT_SEED_RE.search(r[1] or "")
                 or COLLEGE_WEBNAME_SEED_RE.search(r[2] or "")]
        schools_by_tourn: dict[int, list] = {}
        for tid, school in conn.execute("SELECT tourn_id, school FROM entries"):
            schools_by_tourn.setdefault(tid, []).append(school)
        seeds += [tid for tid, schools in schools_by_tourn.items()
                  if college_field_share(schools) >= COLLEGE_FIELD_SHARE]
        seeds = sorted(set(seeds))
        if seeds:
            # One pass over entries, grouped in memory. Asking per tournament
            # was 4,965 separate queries and took 57s.
            by_tourn: dict[int, set] = {}
            for tid, code in conn.execute("SELECT tourn_id, code FROM entries"):
                if not code:
                    continue
                ch = code.rsplit(" ", 1)[0].strip().lower()
                if len(ch) > 2:
                    by_tourn.setdefault(tid, set()).add(ch)
            seed_set = set(seeds)
            college_chapters = set()
            for tid in seed_set:
                college_chapters |= by_tourn.get(tid, set())
            drop = sorted({tid for tid, cs in by_tourn.items()
                           if len(cs) >= 4 and len(cs & college_chapters) / len(cs) > 0.6}
                          | seed_set)
            for tid, name in conn.execute(
                    f"SELECT tourn_id, name FROM tournaments WHERE tourn_id IN"
                    f" ({','.join('?' * len(drop))})", drop):
                log.info("  college circuit: %s %s", tid, name)
            for i in range(0, len(drop), 500):
                chunk = drop[i:i + 500]
                marks = ",".join("?" * len(chunk))
                conn.execute(
                    f"DELETE FROM speaker_points WHERE ballot_id IN (SELECT ballot_id"
                    f" FROM ballots WHERE match_id IN (SELECT match_id FROM matches"
                    f" WHERE tourn_id IN ({marks})))", chunk)
                conn.execute(
                    f"DELETE FROM ballots WHERE match_id IN (SELECT match_id FROM"
                    f" matches WHERE tourn_id IN ({marks}))", chunk)
                conn.execute(
                    f"DELETE FROM entry_debaters WHERE entry_id IN (SELECT entry_id"
                    f" FROM entries WHERE tourn_id IN ({marks}))", chunk)
                for table in ("matches", "rounds", "entries", "events", "tournaments"):
                    conn.execute(f"DELETE FROM {table} WHERE tourn_id IN ({marks})",
                                 chunk)
            college_removed = len(drop)
            log.info("  college circuit: %d seeds -> %d chapters -> %d tournaments",
                     len(seeds), len(college_chapters), college_removed)
    stats["college_tournaments_removed"] = college_removed
    _t = _phase("3c college circuit", _t)

    # 3d. Placeholder competitors. Unlinking them from their entries is enough:
    #     load_matches drops any match whose side has no identified debater, so
    #     the round stops being rated without anything being deleted outright.
    #     Match on the NAME, not the decorated display string. display_name
    #     carries the school in parentheses - "Staff 1 (PFBC Staff)" - and the
    #     junk rule is whole-name anchored (it has to be: an unanchored version
    #     matched inside real names and removed ~510 real people). The suffix
    #     therefore defeated the anchor, and Staff 1 and Staff 2 went 29-0 and
    #     held ranks 1 and 2 of the PF all-time list.
    junk_people = [r[0] for r in conn.execute(
        "SELECT person_id, display_name FROM debaters WHERE display_name IS NOT NULL")
        if JUNK_DEBATER_RE.search(_undecorated(r[1] or ""))]
    if junk_people:
        marks = ",".join("?" * len(junk_people))
        conn.execute(f"DELETE FROM entry_debaters WHERE person_id IN ({marks})",
                     junk_people)
        conn.execute(f"DELETE FROM speaker_points WHERE person_id IN ({marks})",
                     junk_people)
        conn.execute(f"DELETE FROM debaters WHERE person_id IN ({marks})",
                     junk_people)
        for name in [r[0] for r in conn.execute(
                "SELECT display_name FROM debaters WHERE person_id IN"
                f" ({marks})", junk_people)][:5]:
            log.info("  dropped placeholder competitor: %s", name)
    stats["placeholder_competitors_removed"] = len(junk_people)
    _t = _phase("3d placeholder competitors", _t)

    # 3e. Entry codes parsed as competitors - the person-side twin of the school
    #     code quarantine in 2a. Deliberately AFTER the placeholder screen: "TBD"
    #     is two to four capitals and would satisfy this rule too, and it belongs
    #     to the screen that knows it by name and counts it under its own
    #     heading. Still before anything is rated, which is what matters - a
    #     phantom partner splits credit with the debater who actually competed.
    people, links = _quarantine_initialism_people(conn)
    stats["initialism_people_quarantined"] = people
    stats["initialism_entry_links_removed"] = links
    _t = _phase("3e initialism competitors", _t)

    # 3f. Pockets that never met the circuit. Runs after every other removal,
    #     so the graph it reads is the one that will actually be rated, and
    #     before the empty-tournament sweep, which then clears the tournaments
    #     these people were the whole field of.
    weak_tourns, weak_matches = _drop_weakly_attached_tournaments(conn)
    stats["weakly_attached_tournaments_removed"] = weak_tourns
    stats["weakly_attached_matches_removed"] = weak_matches
    people, pocket_matches, pockets = _drop_disconnected_pockets(conn)
    stats["disconnected_people_removed"] = people
    stats["disconnected_matches_removed"] = pocket_matches
    stats["disconnected_pockets"] = pockets
    stats["orphan_speaks_swept"] = _sweep_orphan_speaks(conn)
    _t = _phase("3f disconnected pockets", _t)

    # 4. Tournaments that survived ingest but produced no contested match carry
    #    no information; drop them so counts mean what they say.
    empty = conn.execute(
        "SELECT tourn_id FROM tournaments WHERE tourn_id NOT IN"
        " (SELECT DISTINCT tourn_id FROM matches)"
    ).fetchall()
    # Deleted set-based rather than one tournament at a time. The per-tournament
    # loop issued five statements per tournament - 8,150 of them for public
    # forum's 1,630 empty tournaments - and took 715s, against 86s for phase 1
    # doing strictly more work through `IN (...)`. Chunked because SQLite caps
    # host parameters per statement (999 on older builds).
    empty_ids = [r[0] for r in empty]
    for i in range(0, len(empty_ids), 500):
        chunk = empty_ids[i:i + 500]
        marks = ",".join("?" * len(chunk))
        conn.execute(
            f"DELETE FROM entry_debaters WHERE entry_id IN"
            f" (SELECT entry_id FROM entries WHERE tourn_id IN ({marks}))", chunk)
        conn.execute(f"DELETE FROM entries WHERE tourn_id IN ({marks})", chunk)
        # Rounds reference events, so they have to go first.
        conn.execute(f"DELETE FROM rounds WHERE tourn_id IN ({marks})", chunk)
        conn.execute(f"DELETE FROM events WHERE tourn_id IN ({marks})", chunk)
        conn.execute(f"DELETE FROM tournaments WHERE tourn_id IN ({marks})", chunk)
    stats["empty_tournaments_removed"] = len(empty)
    _t = _phase("4 empty tournaments", _t)

    # 5. Debaters left with no linked entry (all their entries were removed).
    orphans = conn.execute(
        "DELETE FROM debaters WHERE person_id NOT IN"
        " (SELECT DISTINCT person_id FROM entry_debaters)"
    ).rowcount
    stats["orphan_debaters_removed"] = max(0, orphans)
    _t = _phase("5 orphan debaters", _t)

    # 6. Now that every removal has run, the school a debater is shown under
    #    must come from the entries that are still here.
    stats.update(_rehome_debaters(conn))
    _t = _phase("6 rehome debaters", _t)

    # 7. Opt-out: data/optout.txt, honoured. Scrubbed here (identity fields
    #    only - see npdl_elo/optout.py) rather than deleted, because their
    #    MATCHES have to survive for their opponents' ratings; publish()
    #    below is what keeps them out of debater_ratings/season_ratings/
    #    partnerships, since those are rebuilt from scratch on every run.
    optout_ids = optout.resolve(conn)
    optout.scrub_identity(conn, optout_ids)
    stats["optout_honoured"] = len(optout_ids)
    _t = _phase("7 opt-out", _t)

    # 8. Middle-school tournaments (roadmap 1.27). Every tournament gets a
    #    `level` column - stored rather than recomputed by every reader, and
    #    computed fresh on every clean() so a name-classification fix takes
    #    effect without a full rebuild. Exclusion from the MAIN rated pool
    #    happens in publish() (ratings.load_matches's ms_filter), not here:
    #    the raw rows have to survive so the separate middle-school rating
    #    pass (publish_ms) can use them.
    _ensure_columns(conn, "tournaments", {"level": "TEXT"})
    levels = classify_tournament_levels(conn)
    conn.executemany("UPDATE tournaments SET level=? WHERE tourn_id=?",
                     [(level, tid) for tid, level in levels.items()])
    counts = Counter(levels.values())
    stats["ms_only_tournaments"] = counts.get("ms", 0)
    stats["mixed_level_tournaments"] = counts.get("mixed", 0)
    ms_ids = [tid for tid, lv in levels.items() if lv == "ms"]
    stats["ms_only_matches"] = 0
    if ms_ids:
        for i in range(0, len(ms_ids), 500):
            chunk = ms_ids[i:i + 500]
            marks = ",".join("?" * len(chunk))
            stats["ms_only_matches"] += conn.execute(
                f"SELECT COUNT(*) FROM matches WHERE tourn_id IN ({marks})",
                chunk).fetchone()[0]
    _phase("8 middle-school tournaments", _t)

    conn.commit()
    return stats


# --- materialisation --------------------------------------------------------

def publish(conn: sqlite3.Connection, params: EloParams,
            se_seeds: int | None = None, se_min_bucket: int = 30,
            lcb_c: float | None = None) -> dict:
    """Compute ratings and speaker summaries, and write them into the database."""
    # Collected ONCE and threaded through. This is the single most expensive
    # thing publish does - a five-way join over every speaker point plus a
    # 30-sweep judge fit - and it used to run three times over identical data.
    _awards = speaks.collect(conn)
    conn.executescript(CLEAN_SCHEMA)
    # Resolved again here rather than threaded from clean(): cheap (a small
    # file, a couple of indexed lookups), and it means `publish` alone is
    # never wrong even if something one day calls it without `clean` first.
    optout_ids = optout.resolve(conn)
    _ensure_columns(conn, "debater_ratings", {
        "open_div": "INTEGER", "pair_locked": "INTEGER",
        "sos": "REAL", "prelim_w": "REAL", "prelim_l": "REAL", "elim_w": "REAL",
        "elim_l": "REAL", "best_break": "TEXT", "elo_se": "REAL",
        "elo_rel": "REAL", "elo_lcb": "REAL",
        # The RANK model's fields. Listed here as well as in CLEAN_SCHEMA
        # because CREATE TABLE IF NOT EXISTS leaves an existing database alone,
        # so without this the columns appear only on a rebuild from scratch and
        # the INSERT below fails on every already-published copy.
        "peak_posterior": "REAL", "peak_sd": "REAL", "peak_date": "TEXT",
        "peak_lcb": "REAL", "rank_stat": "REAL", "drift_band": "REAL"})
    _ensure_columns(conn, "debater_speaks", {"avg_n": "INTEGER", "z_n": "INTEGER",
                                             "adjusted_mean": "REAL"})
    # season_ratings survives `build` - the shard merge deliberately preserves
    # published tables - so CREATE TABLE IF NOT EXISTS never adds a new column
    # and the INSERT below fails on every already-published copy.
    _ensure_columns(conn, "season_ratings", {
        "provisional": "INTEGER", "glicko2": "REAL", "glicko2_rd": "REAL",
        "rank_stat": "REAL", "sos": "REAL"})
    # Defensive: `level` normally already exists by the time publish() runs
    # (clean()'s phase 8 adds and populates it), but a caller that runs
    # publish() on its own gets COALESCE(t.level,'hs') rather than a SQL
    # error - everything treated as high-school, which is inert rather than
    # wrong, since nothing has been classified as middle-school yet either.
    _ensure_columns(conn, "tournaments", {"level": "TEXT"})
    matches = load_matches(conn, ms_filter="exclude")
    if not matches:
        raise SystemExit("No matches to publish - run `build` first.")

    # speaks= is not optional: without it the fusion parameters sit in
    # elo_params.json doing nothing, which is how home_league_adj nearly
    # shipped inert. The same three arguments have to reach every run_elo in
    # this module, including the split-half fit below - a rating measured
    # under different parameters is not an error bar for this one.
    schools, leagues = load_schools(conn), load_leagues(conn)
    speak_z = load_speaks(conn)
    state, _ = run_elo(matches, params, schools=schools,
                       leagues=leagues, speaks=speak_z)
    # The frozen end-of-career state, not the value aged forward to today:
    # a leaderboard asks how good someone WAS.
    # The Glicko run inherits the Elo engine's tuned team and season handling.
    # Textbook Glicko-2 treats every debater as independent and every season
    # boundary as pure uncertainty, and it showed: it lost 0.024-0.049 log loss
    # to the Elo engine, and ranked worse against the league too. Carrying these
    # two across recovers a fifth of the prediction gap and, more to the point
    # here, lifts agreement from 0.648 to 0.662 (2025-26) and 0.663 to 0.675
    # (2023-24). They are read from the format's own tuned parameters rather
    # than fixed, so each pool keeps its own.
    _, _, players, glicko_season = run_glicko(
        matches, GlickoParams(side_adv=params.side_adv,
                              season_carry=params.season_carry,
                              partner_alpha=params.partner_alpha))
    glicko = {pid: glicko_rating(g) for pid, g in players.items()}

    sos = strength_of_schedule(state)
    anchor, anchor_season = core_anchor(conn, matches, state.peak)
    locked = partner_locked(conn)
    records = split_records(matches)
    # The error bar is expressed on the scale of the published ratings, so the
    # spread of those ratings is what it is measured against.
    shown = [state.display(p) for p in state.rating]
    sd_pop = statistics.pstdev(shown) if len(shown) > 1 else None
    # Seeds average several random half-splits to steady the error estimate, and
    # each seed costs two more replays of the whole history - three seeds is
    # three extra full-equivalent engine passes, which was ~60% of the entire
    # publish. That averaging earns its cost when the data is thin: at parli's
    # original 52k matches one split was visibly noisy. At 660k it is not, and
    # the same precision now comes from the sample size instead.
    if se_seeds is None:
        se_seeds = 1 if len(matches) > 200_000 else 3
    se_fit = fit_elo_se(matches, params, schools=schools, leagues=leagues,
                        speaks=speak_z, seeds=se_seeds,
                        min_bucket=se_min_bucket, sd_pop=sd_pop)
    if se_fit and lcb_c is not None:
        # An explicit C is an editorial choice about how much a long record is
        # worth, which is a legitimate thing to want and a different thing from
        # the measurement. Recorded as such, so the two never get confused.
        se_fit = {**se_fit, "lcb_c": float(lcb_c), "lcb_source": "chosen"}
    elif se_fit:
        se_fit = {**se_fit, "lcb_source": "calibrated"}

    # --- the batch RANK model: built, measured, and NOT shipped -------------
    # A time-dynamic Bradley-Terry fit lives in npdl_elo/rankmodel.py, with a real
    # posterior, a conformally calibrated lower bound and era-drift bands. On the
    # metrics it beat the online rating at its own job. Its LISTS were rejected on
    # inspection, which is the gate that outranks the metrics here, so rankings and
    # displays run on the simplified Elo instead.
    #
    # It is off rather than deleted: the modules and reports/ are the evidence for
    # why, and a measurement that cannot be re-run stops being evidence. Turn it
    # back on by setting RANK_MODEL to a WHRParams config and restoring the columns
    # to bundle.py - the database columns are still there and still NULL.
    rank_fields: dict[int, dict] = {}

    seasons: dict[int, set[int]] = {}
    divisions: dict[int, set[str]] = {}
    for m in matches:
        for pid in m.gov + m.opp:
            seasons.setdefault(pid, set()).add(m.season)
            divisions.setdefault(pid, set()).add(m.division)

    people = {r["person_id"]: r for r in conn.execute("SELECT * FROM debaters")}
    # Fall back to whichever school a debater most often entered under, so the
    # school column is populated even if identity resolution never ran.
    entry_school = {
        r["person_id"]: r["school"]
        for r in conn.execute(
            "SELECT ed.person_id, e.school, COUNT(*) n FROM entry_debaters ed"
            " JOIN entries e USING (entry_id) WHERE e.school IS NOT NULL"
            " GROUP BY ed.person_id, e.school ORDER BY n"
        )
    }

    conn.execute("DELETE FROM debater_ratings")
    for pid in state.rating:
        if pid in optout_ids:
            # Their rounds already shaped every opponent's rating above, in
            # `state` - what stops here is only their OWN row in a published,
            # per-person table. See npdl_elo/optout.py.
            continue
        rating = state.display(pid)
        person = people.get(pid)
        games = state.games.get(pid, 0)
        wins = state.wins.get(pid, 0.0)
        display = (person["display_name"] if person else None) or f"Debater {pid}"
        g_rating, g_rd = glicko.get(pid, (None, None))
        pw, pl, ew, el, rooms = records.get(pid, (0.0, 0.0, 0.0, 0.0, None))
        rk = rank_fields.get(pid, {})
        conn.execute(
            "INSERT OR REPLACE INTO debater_ratings (person_id, name, last_name,"
            " school, elo, peak_elo, glicko2, glicko2_rd, rounds, wins, win_pct,"
            " first_season, last_season, seasons, divisions, open_div,"
            " pair_locked, name_certain, sos,"
            " prelim_w, prelim_l, elim_w, elim_l, best_break, elo_se, elo_rel,"
            " elo_lcb, peak_posterior, peak_sd, peak_date, peak_lcb, rank_stat,"
            " drift_band)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,"
            "?,?,?,?,?,?,?,?)",
            (pid, display, person["last_name"] if person else None,
             (person["school"] if person else None) or entry_school.get(pid),
             round(rating, 1), round(state.peak.get(pid, rating), 1),
             round(g_rating, 1) if g_rating else None,
             round(g_rd, 1) if g_rd else None,
             games, round(wins, 2), round(100 * wins / games, 1) if games else None,
             min(seasons.get(pid, {0})), max(seasons.get(pid, {0})),
             len(seasons.get(pid, ())),
             ",".join(sorted(divisions.get(pid, ()))),
             1 if "open" in divisions.get(pid, ()) else 0,
             locked.get(pid, 0),
             _name_certain(display),
             round(sos[pid], 1) if pid in sos else None,
             round(pw, 2), round(pl, 2), round(ew, 2), round(el, 2),
             break_label(rooms), elo_se_for(se_fit, games),
             elo_rel_for(se_fit, games),
             elo_lcb_for(se_fit, round(rating, 1), games),
             rk.get("peak_posterior"), rk.get("peak_sd"), rk.get("peak_date"),
             rk.get("peak_lcb"),
             (round(g_rating - RANK_RD_MULT * math.sqrt(
                 g_rd ** 2
                 + (ANCHOR_PRIOR_RD / math.sqrt(1.0 + anchor.get(pid, 0))) ** 2
             ), 1) if g_rating and g_rd else None),
             rk.get("drift_band")),
        )

    conn.execute("DELETE FROM season_ratings")
    # Built once for every season rather than rederived inside each call: the
    # per-season scans were O(seasons x matches) and O(seasons x people).
    _season_div = report.season_index(matches)
    _people = report._names(conn)
    _season_rows = []
    for season in sorted({m.season for m in matches}):
        for row in report.season_leaderboard(
            conn, matches, params, season=season, min_games=1, limit=10**9,
            state=state, people=_people, divisions_by_season=_season_div,
            glicko_season=glicko_season, anchor_season=anchor_season,
        ):
            if row["person_id"] in optout_ids:
                continue
            _season_rows.append(
                (season, row["person_id"], row["name"], row["school"], row["elo"],
                 row["start_elo"], row["change"], row["peak"], row["rounds"],
                 row["wins"], row["win_pct"], row["divisions"], row["rank"],
                 row.get("glicko2"), row.get("glicko2_rd"),
                 row.get("rank_stat"), row.get("sos"),
                 row.get("provisional", 0)))
    # One statement rather than 211k of them for public forum.
    conn.executemany(
        # Columns NAMED, never positional. _ensure_columns appends a new column
        # at the END of the physical layout, so a bare VALUES list silently
        # writes glicko2 into provisional on any database that predates them -
        # which is every already-published copy.
        "INSERT OR REPLACE INTO season_ratings"
        " (season, person_id, name, school, elo, start_elo, change, peak,"
        "  rounds, wins, win_pct, divisions, rank, glicko2, glicko2_rd,"
        "  rank_stat, sos, provisional)"
        " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        _season_rows)

    conn.execute("DELETE FROM debater_speaks")
    avg_n = _speaks_denominators(conn, awards=_awards)
    for row in speaks.by_debater(conn, min_ballots=1, awards=_awards):
        if row["person_id"] in optout_ids:
            continue
        conn.execute(
            "INSERT OR REPLACE INTO debater_speaks (person_id, z_adj_mean,"
            " z_mean, scale, avg, avg_trimmed, best, ballots, dropped, avg_n,"
            " z_n, adjusted_mean) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (row["person_id"], row["z_adj_mean"], row["z_mean"], row["scale"],
             row["avg"], row["avg_trimmed"], row["best"], row["ballots"],
             row["dropped"], avg_n.get(row["person_id"]), row["z_n"],
             row["adjusted_mean"]),
        )

    # Roadmap 2.4: judge profiles. Uses `_awards` too, so the same
    # five-way join and ALS judge fit is not paid a third time.
    conn.execute("DELETE FROM judge_profiles")
    for row in judges.build_judge_profiles(conn, params, awards=_awards):
        conn.execute(
            "INSERT OR REPLACE INTO judge_profiles (judge_id, name, rounds,"
            " seasons, schools_top5, gov_actual, gov_expected, gov_lean,"
            " panel_n, panel_agreement, speaks_scale, speaks_mean, speaks_sd,"
            " speaks_generosity, speaks_n, elim_share)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (row["judge_id"], row["name"], row["rounds"],
             ",".join(str(s) for s in row["seasons"]),
             json.dumps(row["schools_top5"]) if row["schools_top5"] is not None else None,
             row["gov_actual"], row["gov_expected"], row["gov_lean"],
             row["panel_n"], row["panel_agreement"], row["speaks_scale"],
             row["speaks_mean"], row["speaks_sd"], row["speaks_generosity"],
             row["speaks_n"], row["elim_share"]),
        )

    # Roadmap 2.17's per-tournament half: who won speaks at each
    # tournament-event once a judge's own generosity is corrected for.
    conn.execute("DELETE FROM tournament_speaks_awards")
    for row in speaks.tournament_awards(conn, awards=_awards):
        conn.execute(
            "INSERT OR REPLACE INTO tournament_speaks_awards (tourn_id,"
            " event_id, division, rank, person_id, name, school,"
            " adjusted_points, raw_points, ballots) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (row["tourn_id"], row["event_id"], row["division"], row["rank"],
             row["person_id"], row["name"], row["school"],
             row["adjusted_points"], row["raw_points"], row["ballots"]),
        )

    # Roadmap 2.6: the motion archive, built from whatever NPDL sheet export
    # sits in data/cache/ (see npdl_elo/motions.py's docstring for why Tabroom
    # itself cannot supply this). Absent on a database that has never had one
    # captured - that is not a publish failure, just an empty archive.
    conn.execute("DELETE FROM motions")
    _motion_result = motions.load_and_match(conn, params, str(CACHE))
    for r in _motion_result["rows"]:
        conn.execute(
            "INSERT INTO motions (text, tournament_raw, season, tourn_id,"
            " date, round_raw, gov_raw, opp_raw, gov_ballots, opp_ballots,"
            " gov_score, expected_gov, categories, region, source)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (r["text"], r["tournament_raw"], r["season"], r["tourn_id"],
             r["date"], r["round_raw"], r["gov_raw"], r["opp_raw"],
             r["gov_ballots"], r["opp_ballots"], r["gov_score"],
             r["expected_gov"], json.dumps(r["categories"]), r["region"],
             _motion_result["stats"]["source"]),
        )

    conn.execute("DELETE FROM partnerships")
    _pairs = []
    for row in report.team_table(conn, matches, params, min_rounds=1, limit=10**9,
                                 state=state):
        a, b = sorted(row["person_ids"])
        if a in optout_ids or b in optout_ids:
            continue
        _pairs.append((a, b, row["team"], row["school"], row["team_elo"],
                       row["rounds"], row["wins"], row["win_pct"], row["seasons"]))
    conn.executemany(
        "INSERT OR REPLACE INTO partnerships VALUES (?,?,?,?,?,?,?,?,?)", _pairs)

    conn.executescript(VIEWS)

    audit = speaks.audit(conn, awards=_awards)
    speaks_adj_check = speaks.validate_adjustment(conn, awards=_awards)
    q = lambda s: conn.execute(s).fetchone()[0]  # noqa: E731
    facts = {
        "tournaments": q("SELECT COUNT(*) FROM tournaments"),
        "matches": q("SELECT COUNT(*) FROM matches"),
        # Not every match can be rated: an entry with nobody identified on it
        # (a bye, or a roster Tabroom never published) leaves the round with
        # only one side, and load_matches drops it. Ratings, records and round
        # counts are all built on this smaller number, so it has to be visible
        # next to the raw match count rather than implied by it.
        "matches_rated": len(matches),
        "debaters": q("SELECT COUNT(*) FROM debater_ratings"),
        "debaters_named": q("SELECT COUNT(*) FROM debater_ratings WHERE name_certain=1"),
        "partnerships": q("SELECT COUNT(*) FROM partnerships"),
        "season_ratings": q("SELECT COUNT(*) FROM season_ratings"),
        "speaker_awards": audit["awards_total"],
        "speaker_awards_valid": audit["awards_valid"],
        "seasons": q("SELECT COUNT(DISTINCT season) FROM tournaments"),
        "gov_win_rate": q("SELECT ROUND(AVG(gov_score),4) FROM matches"),
        # The engine's own side split, over the rounds it actually saw.
        "gov_win_rate_rated": round(
            sum(m.gov_score for m in matches) / len(matches), 4),
        "elo_se_fit": se_formula(se_fit),
        # R^2 below zero means C/sqrt(rounds) tracks the measured curve worse
        # than a flat line does, which is the case here: the split-half error
        # does not fall with rounds, so this discount is a length preference
        # rather than a confidence interval. Published so nobody has to take
        # that on trust.
        "elo_lcb_c": (f"{se_fit['lcb_c']} ({se_fit['lcb_source']}), R2 vs the"
                      f" measured curve {se_fit['lcb_r2']}" if se_fit else "n/a"),
        # Two debaters who never competed apart are not separable by any rating
        # built on team results: they share every round, every K and every delta,
        # so they end on the identical number and will tie forever. That is a
        # property of the evidence, not a bug, but it surprises anyone who reads a
        # leaderboard as a strict order - so it is counted and published rather
        # than left to be discovered.
        "inseparable_partners": _inseparable_partners(matches),
        "speaks_adjustment_n": speaks_adj_check.get("n"),
        "speaks_adjustment_baseline_mae": speaks_adj_check.get("baseline_mae"),
        "speaks_adjustment_adjusted_mae": speaks_adj_check.get("adjusted_mae"),
        "speaks_adjustment_mae_improvement": speaks_adj_check.get("mae_improvement"),
        "speaks_adjustment_baseline_r2": speaks_adj_check.get("baseline_r2"),
        "speaks_adjustment_adjusted_r2": speaks_adj_check.get("adjusted_r2"),
        "judges_profiled": q(
            f"SELECT COUNT(*) FROM judge_profiles WHERE rounds >= {judges.MIN_ROUNDS}"),
        "judges_seen": q("SELECT COUNT(*) FROM judge_profiles"),
        "motions_source": _motion_result["stats"]["source"],
        "motions_sheet_rows": _motion_result["stats"]["sheet_rows"],
        "motions_tournaments_matched": _motion_result["stats"].get("tournaments_matched"),
        "motions_tournaments_unmatched": _motion_result["stats"].get("tournaments_unmatched"),
        "motions_entries_matched": _motion_result["stats"].get("entries_matched"),
        # Rounds published with no motion recorded anywhere - the honest
        # denominator for "how much of the archive is this really".
        "rounds_without_motion": q("SELECT COUNT(*) FROM rounds") - q(
            "SELECT COUNT(DISTINCT tourn_id || ':' || round_raw) FROM motions"
            " WHERE tourn_id IS NOT NULL"),
        "optout_honoured": len(optout_ids),
    }
    conn.execute("DELETE FROM data_quality")
    for k, v in {**facts, **audit}.items():
        conn.execute("INSERT OR REPLACE INTO data_quality VALUES (?,?,?)",
                     (k, str(v), None))
    if se_fit:
        # The measured curve is kept beside the fit, so the error bars on the
        # site can be checked against the split-half table they came from.
        conn.execute("UPDATE data_quality SET detail=? WHERE check_name=?",
                     (json.dumps(se_fit["points"]), "elo_se_fit"))
    conn.commit()

    ms_facts = publish_ms(conn, params, optout_ids)
    facts.update(ms_facts)
    return facts


def publish_ms(conn: sqlite3.Connection, params: EloParams,
               optout_ids: frozenset[int] = frozenset()) -> dict:
    """Rate the middle-school-only pool separately (roadmap 1.27).

    Same engine and the same params as the main pool, over an entirely
    different pool of matches (`ratings.load_matches`'s `ms_filter="only"`):
    every match whose tournament is 'ms', or whose event is division
    'middle' inside an otherwise 'mixed' tournament. A middle schooler's
    rating here says nothing about how they would fare on the high-school
    circuit the main pool rates, so the two are never merged or compared -
    this is its own scale, in its own tables.

    A career that spans both levels is split cleanly rather than double
    counted: this pass sees only that person's middle-school rounds, the
    main pool (`ratings.load_matches`'s `ms_filter="exclude"`) sees only
    their high-school ones, and neither carries the other's rounds into its
    Elo state.
    """
    matches = load_matches(conn, ms_filter="only")
    conn.execute("DELETE FROM ms_debater_ratings")
    conn.execute("DELETE FROM ms_tournaments")
    if not matches:
        conn.commit()
        return {"ms_debaters": 0, "ms_matches": 0, "ms_tournaments_rated": 0}

    schools, leagues = load_schools(conn), load_leagues(conn)
    speak_z = load_speaks(conn)
    state, _ = run_elo(matches, params, schools=schools, leagues=leagues,
                       speaks=speak_z)
    people = {r["person_id"]: r for r in conn.execute("SELECT * FROM debaters")}

    seasons: dict[int, set[int]] = {}
    for m in matches:
        for pid in m.gov + m.opp:
            seasons.setdefault(pid, set()).add(m.season)

    for pid in state.rating:
        if pid in optout_ids:
            continue
        rating = state.display(pid)
        person = people.get(pid)
        games = state.games.get(pid, 0)
        wins = state.wins.get(pid, 0.0)
        display = (person["display_name"] if person else None) or f"Debater {pid}"
        conn.execute(
            "INSERT OR REPLACE INTO ms_debater_ratings (person_id, name, school,"
            " elo, peak_elo, rounds, wins, win_pct, first_season, last_season,"
            " seasons) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (pid, display, person["school"] if person else None,
             round(rating, 1), round(state.peak.get(pid, rating), 1),
             games, round(wins, 2), round(100 * wins / games, 1) if games else None,
             min(seasons.get(pid, {0})), max(seasons.get(pid, {0})),
             len(seasons.get(pid, ()))))

    tourn_matches: Counter = Counter(m.tourn_id for m in matches)
    tourn_people: dict[int, set] = defaultdict(set)
    for m in matches:
        for pid in m.gov + m.opp:
            if pid not in optout_ids:
                tourn_people[m.tourn_id].add(pid)
    for tid, name, start, season, state_abbr, level in conn.execute(
            "SELECT tourn_id, name, start, season, state, level FROM tournaments"):
        if tid not in tourn_matches:
            continue
        conn.execute(
            "INSERT OR REPLACE INTO ms_tournaments (tourn_id, name, start,"
            " season, state, matches, debaters, level) VALUES (?,?,?,?,?,?,?,?)",
            (tid, name, start, season, state_abbr, tourn_matches[tid],
             len(tourn_people.get(tid, ())), level))

    conn.commit()
    return {"ms_debaters": len(state.rating), "ms_matches": len(matches),
            "ms_tournaments_rated": len(tourn_matches)}


def export_csv(conn: sqlite3.Connection) -> list[str]:
    """Dump the useful views to CSV for anyone who would rather not use SQL."""
    written = []
    for view, filename in (
        ("v_debaters", "debaters.csv"),
        ("v_matches", "matches.csv"),
        ("v_tournaments", "tournaments.csv"),
        ("v_schools", "schools.csv"),
        ("partnerships", "partnerships.csv"),
        ("v_season_ranks", "season_rankings.csv"),
        ("v_speaker_points", "speaker_points_raw.csv"),
    ):
        rows = [dict(r) for r in conn.execute(f"SELECT * FROM {view}")]
        if rows:
            written.append(report.write_csv(rows, filename, list(rows[0])))
    return written
