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

from . import config, report, speaks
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
CAMP_CONTEXT_RE = re.compile(
    r"\b(?:institutes?|intensives?)\b"
    r"|\b(?:vbi|nsd|sdi|ddi|endi|tdi|gdi|mndi|jdi|ndf|nsdi|cndi)\b"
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


def core_anchor(conn: sqlite3.Connection, matches, ratings: dict,
                core_size: int = 200) -> dict[int, int]:
    """Rounds each debater has played against the strongest part of the field.

    Elo compares two debaters only through the chain of rounds joining them, so
    a rating built entirely inside one cluster is internally consistent and only
    loosely tied to everyone else's. Four of the parliamentary top forty had
    never debated ANYONE in the top two hundred - Q300's and AN's entries - which
    makes their rating "beat these people", not "would beat the field".

    Glicko's rd cannot express this. It counts how many rounds, not who against,
    so a debater with eighty rounds inside a closed pool looks precisely as well
    determined as one with eighty against the circuit.
    """
    core = {pid for pid, _ in sorted(ratings.items(), key=lambda kv: -kv[1])
            [:core_size]}
    anchor: dict[int, int] = {}
    for m in matches:
        for side, other in ((m.gov, m.opp), (m.opp, m.gov)):
            hits = sum(1 for q in other if q in core)
            if hits:
                for p in side:
                    anchor[p] = anchor.get(p, 0) + hits
    return anchor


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
#   width   2025-26  2023-24   unanchored left in the top 40
#     0      0.6599   0.6751        4
#    60      0.6695   0.6801        2
#   120      0.6676   0.6719        0     <- chosen
#   200      0.6453   0.6528        0
#   350      0.6139   0.6270        0
#
# 120 is the smallest width that clears the top 40 of debaters who have never
# met it, and it costs nothing to do so - better than no anchoring in one era
# and a shade worse in the other. Going to the full prior width of 350 was the
# first attempt and was simply too blunt: it also demotes debaters with modest
# but real anchoring, and the agreement collapses.
#
# At 120 the added uncertainty is 120 at zero anchoring rounds, 26 at twenty,
# 12 at a hundred - it disappears for anyone who meets the field at all.
ANCHOR_PRIOR_RD = 120.0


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

JUNK_NAME_RE = re.compile(
    r"\b(test|testing|practice|scrimmage|demo|sample|training|do not use|delete)\b",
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
    name_certain INTEGER,
    sos         REAL,     -- mean opponent rating, at the rating they carried in
    prelim_w    REAL,     -- ballot share won in prelims; prelim_w + elim_w = wins
    prelim_l    REAL,
    elim_w      REAL,
    elim_l      REAL,
    best_break  TEXT,     -- deepest elimination round reached, e.g. 'quarters'
    elo_se      REAL,     -- split-half standard error of `elo`, in rating points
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
    z_n          INTEGER    -- ballots that produced a z, the n behind z_adj_mean
);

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

CREATE INDEX IF NOT EXISTS ix_ratings_elo ON debater_ratings(elo DESC);
CREATE INDEX IF NOT EXISTS ix_speaks_z    ON debater_speaks(z_adj_mean DESC);
CREATE INDEX IF NOT EXISTS ix_season_rank ON season_ratings(season, rank);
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
       s.ballots AS speaks_ballots, s.avg_n AS speaks_avg_n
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
UNION ALL
SELECT ed.person_id, d.display_name, d.school,
       v.match_id, v.tournament, v.season, v.date, v.division, v.round,
       v.is_elim, v.n_ballots,
       'OPP',
       1.0 - v.gov_score,
       v.gov_team
FROM v_matches v
JOIN entry_debaters ed ON ed.entry_id = v.opp_entry
JOIN debaters d USING (person_id);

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
    deg = 2 if len(points) >= 3 else 1
    xs = [math.log(p["rounds"]) for p in points]
    ys = [p["se"] for p in points]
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
        num += p["debaters"] * x * p["se"]
        den += p["debaters"] * x * x
    lcb_c = num / den if den else 0.0
    # How badly a single C fits: 1.0 would mean C/sqrt(n) explains the measured
    # curve exactly, 0 that it explains none of its variation.
    mean_se = sum(p["debaters"] * p["se"] for p in points) / sum(ws)
    ss_res = sum(p["debaters"] * (lcb_c / math.sqrt(2 * p["rounds"]) - p["se"]) ** 2
                 for p in points)
    ss_tot = sum(p["debaters"] * (p["se"] - mean_se) ** 2 for p in points)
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

    How far this debater's number would actually move had the other half of
    the results been the ones we saw. It RISES with experience, and that is
    correct rather than inverted: an experienced debater's rating ranges over a
    far wider band than a newcomer's, which sits pinned near the base rating.
    ``elo_rel`` is the companion figure that answers "how much of this is
    signal", and it rises with experience too.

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
    text = (display or "").strip()
    if not text or "?" in text:
        return 0
    # A resolved name has at least a forename and a surname. "Debater 12345" is
    # the placeholder for a person with no name material at all.
    if " " not in text or text.startswith("Debater "):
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


def _collapse_school_variants(conn: sqlite3.Connection) -> int:
    """Fold "MenloAtherton" and "Menlo Atherton" back into "Menlo-Atherton".

    One school reaches us spelled several ways - "H.H. Dow", "HHDow", "H.HDow",
    "HH Dow" - because every tab room types it afresh. Left alone each spelling
    is a separate school, which inflates the singleton count, undercounts the
    per-school statistics, and quietly weakens identity resolution: the
    duplicate-account and transfer rules compare schools for equality, so two
    records of the same debater that disagree on punctuation never merge.

    The winner is the most common EXISTING spelling, not a canonical form of our
    own invention - the page should show a name somebody actually typed. Ties go
    to the longer spelling, which keeps the punctuated "Harvard-Westlake" over
    "Harvard Westlake".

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
    groups: dict[str, list] = {}
    for school in counts:
        key = _school_key(school)
        if len(key) >= 2:
            groups.setdefault(key, []).append(school)
    changed = 0
    for variants in groups.values():
        if len(variants) < 2:
            continue
        best = max(variants, key=lambda s: (counts[s], len(s)))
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
        rec = rankings.canonicalise(raw, index)
        if rec is None:
            # canonicalise's fuzzy branch ignores directory keys shorter than four
            # characters, so a genuinely short school name ("BOW") is only found by
            # its exact-match branch - which needs the school on its own. Walking
            # the prefixes gives it that chance before giving up and nulling.
            toks = raw.split()
            for k in range(len(toks) - 1, 0, -1):
                rec = rankings.canonicalise(" ".join(toks[:k]), index)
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
    if junk:
        marks = ",".join("?" * len(junk))
        conn.execute(
            f"DELETE FROM speaker_points WHERE ballot_id IN (SELECT ballot_id"
            f" FROM ballots WHERE match_id IN (SELECT match_id FROM matches"
            f" WHERE tourn_id IN ({marks})))", junk)
        conn.execute(
            f"DELETE FROM ballots WHERE match_id IN (SELECT match_id FROM matches"
            f" WHERE tourn_id IN ({marks}))", junk)
        for table in ("matches", "rounds", "entry_debaters", "entries", "events"):
            col = "entry_id IN (SELECT entry_id FROM entries WHERE tourn_id IN" \
                  f" ({marks}))" if table == "entry_debaters" else f"tourn_id IN ({marks})"
            conn.execute(f"DELETE FROM {table} WHERE {col}", junk)
        conn.execute(f"DELETE FROM tournaments WHERE tourn_id IN ({marks})", junk)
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
    for table in ("entries", "debaters"):
        nulled += conn.execute(
            f"UPDATE {table} SET school=NULL WHERE school LIKE '% & %'").rowcount
    stats["entry_labels_in_school_fixed"] = fixed
    stats["entry_labels_in_school_nulled"] = nulled
    _t = _phase("2b recover school labels", _t)

    # 2c. One school, several spellings. Runs after recovery so the schools that
    #     recovery just pulled out of entry labels are folded in too.
    stats["school_variants_collapsed"] = _collapse_school_variants(conn)
    _t = _phase("2c collapse school variants", _t)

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
        seeds = [r[0] for r in conn.execute("SELECT tourn_id, name FROM tournaments")
                 if COLLEGE_CIRCUIT_SEED_RE.search(r[1] or "")]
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
            drop = [tid for tid, cs in by_tourn.items()
                    if len(cs) >= 4 and len(cs & college_chapters) / len(cs) > 0.6]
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
    _phase("5 orphan debaters", _t)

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
    _ensure_columns(conn, "debater_ratings", {
        "sos": "REAL", "prelim_w": "REAL", "prelim_l": "REAL", "elim_w": "REAL",
        "elim_l": "REAL", "best_break": "TEXT", "elo_se": "REAL",
        "elo_rel": "REAL", "elo_lcb": "REAL",
        # The RANK model's fields. Listed here as well as in CLEAN_SCHEMA
        # because CREATE TABLE IF NOT EXISTS leaves an existing database alone,
        # so without this the columns appear only on a rebuild from scratch and
        # the INSERT below fails on every already-published copy.
        "peak_posterior": "REAL", "peak_sd": "REAL", "peak_date": "TEXT",
        "peak_lcb": "REAL", "rank_stat": "REAL", "drift_band": "REAL"})
    _ensure_columns(conn, "debater_speaks", {"avg_n": "INTEGER", "z_n": "INTEGER"})
    # season_ratings survives `build` - the shard merge deliberately preserves
    # published tables - so CREATE TABLE IF NOT EXISTS never adds a new column
    # and the INSERT below fails on every already-published copy.
    _ensure_columns(conn, "season_ratings", {
        "provisional": "INTEGER", "glicko2": "REAL", "glicko2_rd": "REAL",
        "rank_stat": "REAL", "sos": "REAL"})
    matches = load_matches(conn)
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
    anchor = core_anchor(conn, matches, state.peak)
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
            " first_season, last_season, seasons, divisions, name_certain, sos,"
            " prelim_w, prelim_l, elim_w, elim_l, best_break, elo_se, elo_rel,"
            " elo_lcb, peak_posterior, peak_sd, peak_date, peak_lcb, rank_stat,"
            " drift_band)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,"
            "?,?,?,?,?,?)",
            (pid, display, person["last_name"] if person else None,
             (person["school"] if person else None) or entry_school.get(pid),
             round(rating, 1), round(state.peak.get(pid, rating), 1),
             round(g_rating, 1) if g_rating else None,
             round(g_rd, 1) if g_rd else None,
             games, round(wins, 2), round(100 * wins / games, 1) if games else None,
             min(seasons.get(pid, {0})), max(seasons.get(pid, {0})),
             len(seasons.get(pid, ())),
             ",".join(sorted(divisions.get(pid, ()))),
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
            glicko_season=glicko_season,
        ):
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
        conn.execute(
            "INSERT OR REPLACE INTO debater_speaks (person_id, z_adj_mean,"
            " z_mean, scale, avg, avg_trimmed, best, ballots, dropped, avg_n,"
            " z_n) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (row["person_id"], row["z_adj_mean"], row["z_mean"], row["scale"],
             row["avg"], row["avg_trimmed"], row["best"], row["ballots"],
             row["dropped"], avg_n.get(row["person_id"]), row["z_n"]),
        )

    conn.execute("DELETE FROM partnerships")
    _pairs = []
    for row in report.team_table(conn, matches, params, min_rounds=1, limit=10**9,
                                 state=state):
        a, b = sorted(row["person_ids"])
        _pairs.append((a, b, row["team"], row["school"], row["team_elo"],
                       row["rounds"], row["wins"], row["win_pct"], row["seasons"]))
    conn.executemany(
        "INSERT OR REPLACE INTO partnerships VALUES (?,?,?,?,?,?,?,?,?)", _pairs)

    conn.executescript(VIEWS)

    audit = speaks.audit(conn, awards=_awards)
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
    return facts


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
