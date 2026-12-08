"""Build `npdl_points.py`'s pure-function inputs from `data/npdl.sqlite`, and
materialise `npdl_points` (per team per tournament) and `npdl_season_points`
(per team per season).

Everything in `npdl_points.py` is a pure function of explicit facts; this
module is where those facts come from. Two things the cleaned `matches`
table cannot supply are read straight from the cached tournament dump
instead:

- **Walkovers and closeouts (XXI.5)**: `ingest.py` drops the raw ballot's
  `bye`/`forfeit` flags when it builds a match row, because a rated match
  only needs the decision, not how it was reached. A walkover IS how it was
  reached, so `detect_walkovers_and_closeouts` re-reads the dump directly for
  elimination-round sections.
- Everything else - field sizes, prelim records, which elim round a team was
  eliminated in - comes from `matches`/`entries`/`rounds`/`events` and is
  deterministic given the database.

A team's `elim_reached` is derived, not stored: it is the elimination round
in which the team LOST (or, for the tournament winner, the final it won),
found by walking every elim match an entry played and keeping the one with
the fewest rooms (the deepest they got). See `entry_elim_results`.

Anything this module cannot classify with confidence - a bracket wider than
64 teams, an entry that won its deepest recorded elim match without a
further round on file, an event with neither prelims nor elims worth the
name - is reported, not guessed at: it comes back with `value=None` and a
reason, and the caller (`materialise`) puts it in the `unscored` list instead
of scoring it.
"""
from __future__ import annotations

import csv
import json
import logging
import re
import sqlite3
from collections import Counter, defaultdict
from dataclasses import dataclass, field

from . import config
from . import fetch
from . import npdl_points as pts
from . import rankings
from . import scope as scope_mod
from .rankings import _school_key as _raw_school_key

log = logging.getLogger(__name__)

# Whether this engine's output has been checked against the NPDL's own
# published rank sheets closely enough to trust an individual number in
# public (roadmap 2.11).
#
# As of the 2026-09-17 forensic pass, measured by tools/verify_npdl_rows.py
# against the league's per-team-per-tournament tab: 88.8% of joined 2025 rows
# and 76.7% of joined 2024 rows agree on calc_points, against a bar of 95%.
# At the tournament level the 2025 sheet agrees on 97.1% of open fields and
# 94.9% of N/JV fields, against a bar of essentially all of them. The exact
# residual, cause by cause, is in docs/npdl/README.md under "Verification
# status"; the short version is two NYPDL first-elim rounds whose byes the
# sheet counts and the dump does not, the NPDL's own elim points table being
# read a row high for octos and doubles on 36 rows, and XXI.4.C qualifier
# rows Tabroom cannot classify. Flip this to True only after a fresh run of
# all three verify tools clears both bars on 2024 and 2025.
VERIFIED_AGAINST_NPDL_SHEETS = False

SCHEMA = """
CREATE TABLE IF NOT EXISTS npdl_points (
    tourn_id     INTEGER,
    event_id     INTEGER,
    entry_id     INTEGER,
    season       INTEGER,
    tournament   TEXT,
    school       TEXT,
    person_a     INTEGER,
    person_b     INTEGER,
    points       REAL,
    rule         TEXT,     -- 'invitational' | 'toc' | 'chssa_league' | 'qualifier'
    eligible     INTEGER,
    reason       TEXT,
    counts_toward_toc INTEGER,
    PRIMARY KEY (tourn_id, event_id, entry_id)
);

CREATE TABLE IF NOT EXISTS npdl_season_points (
    season     INTEGER,
    person_a   INTEGER,
    person_b   INTEGER,
    school     TEXT,
    total      REAL,
    rank       INTEGER,
    breakdown  TEXT,       -- JSON list of {tourn_id, tournament, points, rule}
    PRIMARY KEY (season, person_a, person_b)
);

CREATE INDEX IF NOT EXISTS ix_npdl_points_season ON npdl_points(season);
CREATE INDEX IF NOT EXISTS ix_npdl_season_points_season ON npdl_season_points(season);
"""

# Rounds counted as elims by ingest.py (see ingest.ingest_tournament).
ELIM_ROUND_TYPES = {"elim", "final", "elimination"}

# The number of TEAMS entering a round an entry LOST in maps to the
# elim_reached value it is credited for missing that round; the winner of a
# 2-team (final) round gets 'champion' (7) instead of 'finals' (6). A round
# wider than 64 teams is not modelled by the article's table at all.
#
# Counted in teams, not "rooms"/sections, because rooms undercounts: a room
# that ended in a bye or a same-school walkover (XXI.5) never gets a row in
# `matches` at all (see ingest.py), so COUNT(*) on matches silently drops it.
# Reading team counts straight off the tournament dump (see `_round_widths`)
# counts every team that was IN the round, judged or not.
LOSS_VALUE_BY_TEAMS: tuple[tuple[int, int], ...] = (
    (2, pts.ELIM_VALUE["finals"]), (4, pts.ELIM_VALUE["semis"]),
    (8, pts.ELIM_VALUE["quarters"]), (16, pts.ELIM_VALUE["octos"]),
    (32, pts.ELIM_VALUE["doubles"]), (64, pts.ELIM_VALUE["triples"]),
)


def _loss_value(n_teams: int) -> int | None:
    for cap, value in LOSS_VALUE_BY_TEAMS:
        if n_teams <= cap:
            return value
    return None


def init_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)
    conn.commit()


# =============================================================================
# Facts from the cleaned database.
# =============================================================================

@dataclass
class EventFacts:
    """Everything about one (tourn_id, open-division event_id) pair - a
    'tournament' in XXI.6.C's sense, since multiple open divisions at one
    Tabroom tournament each count separately."""
    tourn_id: int
    event_id: int
    tournament_name: str
    season: int | None
    start: str | None
    end: str | None               # from the dump; `tournaments` has no end date
    num_prelims: int
    has_regular_elims: bool
    open_field_raw: int
    open_field_size: int          # forfeits (2+) excluded, XXI.2.A
    novice_field_size: int
    first_elim_size: int
    entries: dict[int, dict]      # entry_id -> {school, persons, wins, losses,
                                   #              played_prelims, elim_value,
                                   #              unscored_reason}
    unscored_reason: str | None = None   # set when the WHOLE event can't be scored


def _rounds_for_event(conn: sqlite3.Connection, event_id: int) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT round_id, is_elim, seq FROM rounds WHERE event_id=? ORDER BY seq",
        (event_id,),
    ).fetchall()


def _entry_school(conn: sqlite3.Connection, event_id: int) -> dict[int, str | None]:
    return {r["entry_id"]: r["school"] for r in conn.execute(
        "SELECT entry_id, school FROM entries WHERE event_id=?", (event_id,))}


def _debater_surnames(conn: sqlite3.Connection) -> dict[int, str]:
    return {r["person_id"]: (r["last_name"] or r["display_name"] or "").strip().lower()
            for r in conn.execute("SELECT person_id, last_name, display_name FROM debaters")}


def _surname_pair(persons: tuple[int, ...],
                   surnames_of: dict[int, str]) -> tuple[str, str] | None:
    """The sorted surname pair XXI.7 identifies a team by, or None when either
    partner's surname is unresolved (nothing safe to key on)."""
    if len(persons) != 2:
        return None
    a, b = surnames_of.get(persons[0], ""), surnames_of.get(persons[1], "")
    if not a or not b:
        return None
    return tuple(sorted((a, b)))


def _entry_persons(conn: sqlite3.Connection, event_id: int) -> dict[int, tuple[int, ...]]:
    out: dict[int, list[int]] = defaultdict(list)
    for r in conn.execute(
        "SELECT ed.entry_id, ed.person_id FROM entry_debaters ed"
        " JOIN entries e ON e.entry_id = ed.entry_id WHERE e.event_id=?", (event_id,)
    ):
        out[r["entry_id"]].append(r["person_id"])
    return {eid: tuple(sorted(pids)) for eid, pids in out.items()}


def _published_results(dump: dict | None, event_id: int) -> set[int] | None:
    """The entries Tabroom PUBLISHED a result for: the `final` result set
    (Final Places), or `seed` (Prelim Seeds) when the event never broke.
    None when the event published neither.

    This, not any forfeit rule we can reconstruct, is what the NPDL's own
    tournament tab counts as the field. Tabroom leaves a dropped entry out of
    its results tables while still carrying its ballots in the rounds it
    debated before dropping, so the published list is the league's "who
    actually competed" signal and no round-level reconstruction reproduces it:
    at Jack Howe 2025 (tourn 33098) 36 entries appear in prelims 1-5 and 34 in
    prelim 6, and both the published list and the NPDL's Open Field are 34.
    Measured over the 2025 tournament tab, the published count agreed with the
    sheet's Open Field in 57 of 57 tournaments that published one, against
    78.6 percent for the forfeit reconstruction it replaces.
    """
    if dump is None:
        return None
    for tag in ("final", "seed"):
        found: set[int] = set()
        for cat in dump.get("categories") or []:
            for event in cat.get("events") or []:
                if int(event.get("id") or 0) != event_id:
                    continue
                for rs in event.get("result_sets") or []:
                    if rs.get("tag") != tag:
                        continue
                    for res in rs.get("results") or []:
                        if res.get("entry"):
                            found.add(int(res["entry"]))
        if found:
            return found
    return None


def entries_with_a_real_ballot(dump: dict, event_id: int) -> set[int]:
    """Entries with at least one prelim ballot that is neither a forfeit nor a
    bye: the fallback field when Tabroom published no results table.

    It is the closest reconstruction of a published list we found. Compared
    with the NPDL's 2025 sheet it fixes both directions of the forfeit
    reconstruction's error: Stephen Stewart's novice division (tourn 33088),
    where one entry forfeited round 1 and then vanished from the pairings, is
    24 entries less that one, which is the sheet's 23 (the forfeit rule also
    dropped an entry that forfeited three of five rounds but debated the other
    two, giving 22); and SDIVSL Opener's open division (tourn 36796), where 15
    entries simply do not appear in round 4, is all 38, which is the sheet's
    number (the forfeit rule read those absences as forfeits and gave 36).
    """
    real: set[int] = set()
    for sections in _raw_prelim_rounds(dump, event_id).values():
        for s in sections:
            for b in s.get("ballots") or []:
                if b.get("entry") and not b.get("forfeit") and not b.get("bye"):
                    real.add(int(b["entry"]))
    return real


# A published results table that covers less than this share of the entries
# which actually debated a prelim is a PARTIAL publication - some tournaments
# publish final places only for the teams that broke, or only for the half of
# the field a powered last round kept. Measured over the 2024 and 2025
# tournament tabs the two populations are far apart with nothing between them:
# every published table the NPDL agreed with covers all but 0 to 4 of the real
# field (the widest, Jean Ward 2025, is 69 of 73), while the two the NPDL
# ignored cover 18 of 34 (SDIVSL Opener 2024) and 18 of 56 (Yale 2024), whose
# Open Fields the sheet gives as 34 and 57.
PUBLISHED_COVERAGE_FLOOR = 0.75


def published_entries(dump: dict | None, event_id: int) -> set[int] | None:
    """`_published_results`, dropped when it is only a partial publication
    (see `PUBLISHED_COVERAGE_FLOOR`)."""
    pub = _published_results(dump, event_id)
    if pub is None or dump is None:
        return pub
    real = entries_with_a_real_ballot(dump, event_id)
    if real and len(pub) < PUBLISHED_COVERAGE_FLOOR * len(real):
        return None
    return pub


def eligible_entries(
    conn: sqlite3.Connection, event_id: int, num_prelims: int, dump: dict | None = None,
) -> set[int]:
    """The entries of this event that count toward its field size, restricted
    to entries we actually ingested (see `field_size` for the count itself,
    which is not restricted that way).

    Prefers Tabroom's published results list, then the real-ballot fallback,
    then - with no dump at all - the DB-only approximation of XXI.2.A, which
    reads how many prelim matches survived ingest.py's cleaning.
    """
    all_entries = {r["entry_id"] for r in conn.execute(
        "SELECT entry_id FROM entries WHERE event_id=?", (event_id,))}
    if dump is not None:
        pub = published_entries(dump, event_id)
        if pub is not None:
            return all_entries & pub
        return all_entries & entries_with_a_real_ballot(dump, event_id)
    played: dict[int, int] = defaultdict(int)
    for r in conn.execute(
        "SELECT m.gov_entry AS a, m.opp_entry AS b FROM matches m"
        " JOIN rounds r ON r.round_id = m.round_id"
        " WHERE m.event_id=? AND r.is_elim=0", (event_id,)
    ):
        played[r["a"]] += 1
        played[r["b"]] += 1
    return {e for e in all_entries if played.get(e, 0) >= max(num_prelims - 1, 0)}


def field_size(
    conn: sqlite3.Connection, event_id: int, num_prelims: int, dump: dict | None = None,
) -> int:
    """How many teams the NPDL counts in this division.

    Deliberately NOT `len(eligible_entries(...))`: the published list is the
    league's own count and stands even where our ingest is short of it. Ridge
    Debates 2025 (tourn 36511) is the case that forces this - Tabroom publishes
    56 final places but only 4 of its entries survived ingest, and the sheet
    says 56.
    """
    if dump is not None:
        pub = published_entries(dump, event_id)
        if pub is not None:
            return len(pub)
    return len(eligible_entries(conn, event_id, num_prelims, dump))


def prelim_records(conn: sqlite3.Connection, event_id: int,
                    dump: dict | None = None) -> dict[int, tuple[int, int]]:
    """(wins, losses) in prelim (non-elim) rounds, one ballot-majority
    decision per match. A .5 split with no majority (rare - an even panel or
    a genuine tie) counts as neither a win nor a loss, matching the article's
    silence on ties.

    With the dump in hand, a prelim round an entry spent on a BYE counts as a
    win and one it FORFEITED counts as a loss. Neither leaves a row in
    `matches` - ingest.py has no decision to store - so reading the DB alone
    makes a 3-2 team look 2-2. The NPDL's per-team tab is unambiguous about
    both: every one of the 46 rows on the 2025 tab where our record was a win
    short has exactly one bye ballot (Harvard's Cyrkler & Sanchez have two,
    and the sheet's 3-2 against our 1-2 counts both), and the one row where we
    were a loss short (IW's Avasarala & Chen) has exactly one forfeit.
    """
    rec: dict[int, list[int]] = defaultdict(lambda: [0, 0])
    decided: set[tuple[int, int]] = set()   # (round_id, entry) with a real match
    for r in conn.execute(
        "SELECT m.gov_entry, m.opp_entry, m.gov_score, m.round_id FROM matches m"
        " JOIN rounds rd ON rd.round_id = m.round_id"
        " WHERE m.event_id=? AND rd.is_elim=0", (event_id,)
    ):
        decided.add((r["round_id"], r["gov_entry"]))
        decided.add((r["round_id"], r["opp_entry"]))
        score = r["gov_score"]
        if score is None:
            continue
        if score > 0.5:
            rec[r["gov_entry"]][0] += 1
            rec[r["opp_entry"]][1] += 1
        elif score < 0.5:
            rec[r["opp_entry"]][0] += 1
            rec[r["gov_entry"]][1] += 1

    if dump is not None:
        for round_id, sections in sorted(_raw_prelim_rounds(dump, event_id).items()):
            for section in sections:
                for ballot in section.get("ballots") or []:
                    entry = ballot.get("entry")
                    if not entry:
                        continue
                    entry = int(entry)
                    if (round_id, entry) in decided:
                        continue
                    if ballot.get("bye"):
                        rec[entry][0] += 1
                        decided.add((round_id, entry))
                    elif ballot.get("forfeit"):
                        rec[entry][1] += 1
                        decided.add((round_id, entry))
    return {e: (w, l) for e, (w, l) in rec.items()}


@dataclass
class ElimResult:
    value: int | None            # ELIM_VALUE (1..8), None = could not classify
    unscored_reason: str | None = None
    wins: int = 0                # elim matches won (XXI.4.A "elim win")


def _round_widths_db_fallback(conn: sqlite3.Connection, event_id: int) -> dict[int, int]:
    """2x the number of `matches` rows per is_elim round_id - a fallback for
    when no dump is available. Undercounts any round with a bye or an
    unjudged same-school pairing, since ingest.py stores no row for either."""
    return {r["round_id"]: r["n"] * 2 for r in conn.execute(
        "SELECT round_id, COUNT(*) AS n FROM matches WHERE event_id=? AND round_id IN"
        " (SELECT round_id FROM rounds WHERE event_id=? AND is_elim=1)"
        " GROUP BY round_id", (event_id, event_id))}


def _deepest_elim_matches(
    conn: sqlite3.Connection, event_id: int, width: dict[int, int],
) -> tuple[dict[int, tuple[int, bool]], dict[int, int]]:
    """From the DB's real elim matches alone (no phantom-pair resolution):
    entry -> (width of the deepest round it played, whether it won there),
    and entry -> count of elim matches won."""
    matches = conn.execute(
        "SELECT m.gov_entry, m.opp_entry, m.gov_score, m.round_id FROM matches m"
        " JOIN rounds rd ON rd.round_id = m.round_id"
        " WHERE m.event_id=? AND rd.is_elim=1", (event_id,)
    ).fetchall()
    deepest: dict[int, tuple[int, bool]] = {}
    win_counts: dict[int, int] = defaultdict(int)
    for m in matches:
        w = width.get(m["round_id"], 0)
        if not w:
            continue
        for entry, won in ((m["gov_entry"], m["gov_score"] is not None and m["gov_score"] > 0.5),
                            (m["opp_entry"], m["gov_score"] is not None and m["gov_score"] < 0.5)):
            if entry is None:
                continue
            if won:
                win_counts[entry] += 1
            prev = deepest.get(entry)
            if prev is None or w < prev[0]:
                deepest[entry] = (w, won)
    return deepest, win_counts


def _resolve_phantom_pairs(
    dump: dict | None, event_id: int, width: dict[int, int],
    deepest: dict[int, tuple[int, bool]],
) -> dict[int, tuple[int, int]]:
    """entry -> (the partner who continued, the width of the round they were
    both in) for every entry a phantom same-school pairing (XXI.5.A) walked
    over - the side with no LATER (narrower) elim match here is the one who
    did not continue. Ambiguous pairs (both or neither continue) are skipped.
    """
    out: dict[int, tuple[int, int]] = {}
    if dump is None:
        return out
    for a, b, rid in _phantom_pairs(dump, event_id):
        w = width.get(rid, 0)
        if not w:
            continue
        a_continues = a in deepest and deepest[a][0] < w
        b_continues = b in deepest and deepest[b][0] < w
        if a_continues == b_continues:
            continue
        loser, winner = (b, a) if a_continues else (a, b)
        out[loser] = (winner, w)
    return out


def entry_elim_results(
    conn: sqlite3.Connection, event_id: int, dump: dict | None = None,
) -> dict[int, ElimResult]:
    """elim_reached, and elim win count, for every entry that played an elim
    match in this event, or was excluded from one by a same-school walkover
    that left no match row (XXI.5.A, see `_phantom_pairs`).

    An entry with no elim match and no phantom-walkover exclusion is simply
    absent from the result (the caller treats that as DNB, value 8) - it is
    not an unscored case, since "did not break" is a perfectly ordinary,
    scoreable outcome.

    Round width (teams entering the round) is read from the raw dump when
    available - see `_round_widths` for why that matters - falling back to
    the `matches` table alone otherwise.
    """
    width = _round_widths(dump, event_id) if dump is not None else {}
    if not width:
        width = _round_widths_db_fallback(conn, event_id)
    if not width:
        return {}

    entries_by_round = _round_entries(dump, event_id) if dump is not None else {}
    deepest, win_counts = _deepest_elim_matches(conn, event_id, width)
    out: dict[int, ElimResult] = {}
    for entry, (w, won) in deepest.items():
        wins = win_counts.get(entry, 0)
        if won and w <= 2:
            out[entry] = ElimResult(pts.ELIM_VALUE["champion"], wins=wins)
        elif won:
            # Before calling this a missing round, check whether the entry is
            # actually listed (undecided) in a narrower round of THIS SAME
            # event - the pairing was made but Tabroom recorded no decision
            # for it, which is a different, more specific gap than "the
            # bracket does not go any further here".
            narrower = [rid for rid, ents in entries_by_round.items()
                        if entry in ents and width.get(rid, 0) < w]
            if narrower:
                reason = (
                    f"advanced past its deepest DECIDED match (teams in round={w}) into a "
                    "round the dump lists this entry in, but never recorded a result for - "
                    "the pairing exists, the decision does not"
                )
            else:
                reason = (
                    f"won its deepest recorded elim match (teams in round={w}) with no "
                    "further round on file - cannot tell a champion from an incomplete bracket"
                )
            out[entry] = ElimResult(None, reason, wins=wins)
        else:
            value = _loss_value(w)
            if value is None:
                out[entry] = ElimResult(
                    None, f"elim round wider than 64 teams ({w})", wins=wins)
            else:
                out[entry] = ElimResult(value, wins=wins)

    for loser, (winner, w) in _resolve_phantom_pairs(dump, event_id, width, deepest).items():
        value = _loss_value(w)
        if value is not None:
            out[loser] = ElimResult(value, wins=win_counts.get(loser, 0))
    return out


def phantom_walkover_credits(
    conn: sqlite3.Connection, event_id: int, dump: dict | None,
    school_of: dict[int, str | None],
) -> dict[int, pts.Walkovers]:
    """XXI.5.A/C bonus/penalty for entries resolved by `_resolve_phantom_pairs`
    (a same-school pairing the tab room settled without a judge) - kept
    separate from `entry_elim_results` because it needs `school_of`, which
    that function has no other reason to take."""
    out: dict[int, pts.Walkovers] = defaultdict(pts.Walkovers)
    if dump is None:
        return out
    width = _round_widths(dump, event_id)
    if not width:
        return out
    deepest, _ = _deepest_elim_matches(conn, event_id, width)
    for loser, (winner, _w) in _resolve_phantom_pairs(dump, event_id, width, deepest).items():
        if school_of.get(loser) and school_of.get(loser) == school_of.get(winner):
            out[loser].got_walked_over += 1
            out[winner].walked_over_others_times += 1
    return out


def first_n_rounds_record(conn: sqlite3.Connection, event_id: int, n: int) -> dict[int, tuple[int, int]]:
    """(wins, losses) restricted to the first ``n`` rounds by sequence, for
    XXI.4.B's "only the first four rounds shall count for points"."""
    seqs = [r["seq"] for r in conn.execute(
        "SELECT DISTINCT rd.seq FROM rounds rd WHERE rd.event_id=?"
        " ORDER BY rd.seq LIMIT ?", (event_id, n))]
    if not seqs:
        return {}
    marks = ",".join("?" * len(seqs))
    rec: dict[int, list[int]] = defaultdict(lambda: [0, 0])
    for r in conn.execute(
        f"SELECT m.gov_entry, m.opp_entry, m.gov_score FROM matches m"
        f" JOIN rounds rd ON rd.round_id = m.round_id"
        f" WHERE m.event_id=? AND rd.seq IN ({marks})", (event_id, *seqs)
    ):
        score = r["gov_score"]
        if score is None:
            continue
        if score > 0.5:
            rec[r["gov_entry"]][0] += 1
            rec[r["opp_entry"]][1] += 1
        elif score < 0.5:
            rec[r["opp_entry"]][0] += 1
            rec[r["gov_entry"]][1] += 1
    return {e: (w, l) for e, (w, l) in rec.items()}


def _panel_size(dump: dict, event_id: int) -> int:
    """The number of ballots an ordinary contested prelim room used here: the
    most common per-entry ballot count across the event's prelim rounds."""
    counts: Counter[int] = Counter()
    for sections in _raw_prelim_rounds(dump, event_id).values():
        per_entry: Counter[int] = Counter()
        for section in sections:
            for ballot in section.get("ballots") or []:
                if ballot.get("entry") and not ballot.get("bye"):
                    per_entry[int(ballot["entry"])] += 1
        counts.update(per_entry.values())
    return max(counts, key=lambda n: (counts[n], n)) if counts else 1


def prelim_ballots_won(conn: sqlite3.Connection, event_id: int,
                        dump: dict | None = None) -> dict[int, int]:
    """XXI.4.A: individual ballots won in preliminary rounds (not matches -
    a 2-1 panel decision is 2 ballots, not one match win).

    A round spent on a BYE wins a full panel, the same as `prelim_records`
    counts it a win: 7 of the 66 teams at the 2025 NPDL TOC are short exactly
    one two-judge panel without this, and the sheet's base_points (twice the
    ballots won) says so.
    """
    out: dict[int, float] = defaultdict(float)
    counted: set[tuple[int, int]] = set()
    for r in conn.execute(
        "SELECT m.gov_entry, m.opp_entry, m.gov_score, m.n_ballots, m.round_id FROM matches m"
        " JOIN rounds rd ON rd.round_id = m.round_id"
        " WHERE m.event_id=? AND rd.is_elim=0 AND m.n_ballots IS NOT NULL", (event_id,)
    ):
        n = r["n_ballots"] or 0
        score = r["gov_score"] or 0.0
        out[r["gov_entry"]] += round(score * n)
        out[r["opp_entry"]] += round((1 - score) * n)
        counted.add((r["round_id"], r["gov_entry"]))
        counted.add((r["round_id"], r["opp_entry"]))

    if dump is not None:
        panel = _panel_size(dump, event_id)
        for round_id, sections in sorted(_raw_prelim_rounds(dump, event_id).items()):
            for section in sections:
                for ballot in section.get("ballots") or []:
                    entry = ballot.get("entry")
                    if not entry or not ballot.get("bye"):
                        continue
                    entry = int(entry)
                    if (round_id, entry) in counted:
                        continue
                    out[entry] += panel
                    counted.add((round_id, entry))
    return {e: int(round(v)) for e, v in out.items()}


def first_elim_size(conn: sqlite3.Connection, event_id: int, dump: dict | None = None) -> int:
    """XXI.2.A's "first elim size": the number of teams in the WIDEST
    elimination round of the event - the round the field breaks into.

    Reads team counts straight off the raw dump when available (`_round_widths`
    counts every team that was IN a round, judged or not); the DB-only
    fallback undercounts whenever the first round contains a bye or an
    unjudged same-school pairing, neither of which `matches` has a row for.

    Picking "the round with the earliest seq" (what this used to do) is ALSO
    wrong on its own, regardless of the bye issue: a verified real case (NPDL
    rank sheets, 2025-26) split a first elim round into two 3-room flights
    numbered "7" and "9", with a narrower round ("10", 1 room) recorded
    between them - seq order does not track bracket depth here at all. Using
    the round(s) with the maximum size sidesteps that too.
    """
    if dump is not None:
        width = _round_widths(dump, event_id)
        if width:
            return max(width.values())
    sections = {r["round_id"]: r["n"] for r in conn.execute(
        "SELECT round_id, COUNT(*) AS n FROM matches WHERE event_id=? AND round_id IN"
        " (SELECT round_id FROM rounds WHERE event_id=? AND is_elim=1)"
        " GROUP BY round_id", (event_id, event_id))}
    if not sections:
        return 0
    widest = max(sections.values())
    round_ids = [rid for rid, n in sections.items() if n == widest]
    marks = ",".join("?" * len(round_ids))
    row = conn.execute(
        f"SELECT COUNT(DISTINCT entry) AS n FROM ("
        f"  SELECT gov_entry AS entry FROM matches WHERE round_id IN ({marks})"
        f"  UNION ALL SELECT opp_entry FROM matches WHERE round_id IN ({marks})"
        f")", (*round_ids, *round_ids),
    ).fetchone()
    return row["n"] or 0


# =============================================================================
# XXI.5: walkovers and closeouts, read from the raw dump (see module docstring).
# =============================================================================

def _ballot_won_raw(ballot: dict) -> bool:
    for score in ballot.get("scores") or []:
        if score.get("tag") == "winloss" and score.get("value") is not None:
            try:
                return float(score["value"]) > 0
            except (TypeError, ValueError):
                return False
    return False


def _all_bye_or_forfeit(ballots: list[dict], section: dict) -> bool:
    """Whether THIS SIDE was individually flagged out of the round.

    Deliberately reads only each ballot's own flags. The section's `bye` flag
    describes the ROOM, not either side, and folding it in here made both
    sides of a same-school walkover look flagged, which is the case
    `detect_walkovers_and_closeouts` has to tell apart (`section` is kept in
    the signature because the caller passes it and a future section-level
    per-side flag would belong here).
    """
    if not ballots:
        return False
    return all(b.get("bye") or b.get("forfeit") for b in ballots)


def _majority_winner(by_entry: dict[int, list[dict]]) -> int | None:
    """The entry a majority of the section's ballots gave the win to, or None
    when there is no single majority.

    Counting "any ballot credited a win" instead treats BOTH sides of an
    ordinary 3-2 panel decision as winners, which then reads a same-school
    elim match as a closeout: 11 rows on the 2025 tab got a -3 the NPDL does
    not give (Harvard's Gangam & Kawaguchi and Greenleaf & Sauquet among
    them).
    """
    counts = {e: sum(1 for b in ballots if _ballot_won_raw(b))
              for e, ballots in by_entry.items()}
    best = max(counts.values(), default=0)
    if not best:
        return None
    leaders = [e for e, n in counts.items() if n == best]
    return leaders[0] if len(leaders) == 1 else None


# A bracket label like "VO"/"VQ"/"VS"/"VF" (varsity octos, quarters, semis,
# finals) or "NO"/"NQ"/"NS"/"NF" (the same for novice). NYPDL runs both
# brackets inside ONE Tabroom event, so its open event's elim rounds belong to
# two different divisions and only the varsity ones are open elims.
_BRACKET_LABEL = re.compile(r"^(?P<division>[VN])(?P<round>[TDOQSF])$", re.I)


def novice_bracket_rounds(dump: dict, event_id: int) -> set[int]:
    """round_ids of the NOVICE bracket run inside this open event, empty when
    the event has only one bracket.

    Recognised only when the event's elim labels split cleanly into a V-family
    and an N-family, which is NYPDL's convention and is confirmed by the
    separate "Novice Bracket" / "Final Places(Novice)" result sets Tabroom
    publishes alongside them. 44 open events in this database do this.

    The distinction is worth a whole rule because it moves a team from
    "reached the finals" to "did not break": the NPDL's per-team tab scores a
    novice-bracket team on its prelim record, not on the novice elim it
    reached, and counting the novice bracket also put the open elim field (and
    with it XXI.2.D's break-percentage penalty) at the wrong number.
    """
    labels: dict[int, str] = {}
    for cat in dump.get("categories") or []:
        for event in cat.get("events") or []:
            if int(event.get("id") or 0) != event_id:
                continue
            for rnd in event.get("rounds") or []:
                if (rnd.get("type") or "").lower() in ELIM_ROUND_TYPES:
                    labels[int(rnd.get("id") or 0)] = (rnd.get("label") or "").strip()
    families: dict[str, set[int]] = {"V": set(), "N": set()}
    for rid, label in labels.items():
        m = _BRACKET_LABEL.match(label)
        if m:
            families[m.group("division").upper()].add(rid)
    if not families["V"] or not families["N"]:
        return set()
    return families["N"]


def _raw_elim_rounds(dump: dict, event_id: int) -> dict[int, list[dict]]:
    """round_id -> every section of that is_elim round, straight from the
    tournament dump - includes bye/phantom sections `matches` has no row for,
    and excludes a novice bracket sharing the event (`novice_bracket_rounds`).
    """
    skip = novice_bracket_rounds(dump, event_id)
    out: dict[int, list[dict]] = {}
    for cat in dump.get("categories") or []:
        for event in cat.get("events") or []:
            if int(event.get("id") or 0) != event_id:
                continue
            for rnd in event.get("rounds") or []:
                if (rnd.get("type") or "").lower() not in ELIM_ROUND_TYPES:
                    continue
                rid = int(rnd.get("id") or 0)
                if rid in skip:
                    continue
                out[rid] = rnd.get("sections") or []
    return out


def _raw_elim_sections(dump: dict, event_id: int) -> list[dict]:
    out = []
    for sections in _raw_elim_rounds(dump, event_id).values():
        out += sections
    return out


def _raw_prelim_rounds(dump: dict, event_id: int) -> dict[int, list[dict]]:
    """round_id -> sections, for every NON-elim round of the event."""
    out: dict[int, list[dict]] = {}
    for cat in dump.get("categories") or []:
        for event in cat.get("events") or []:
            if int(event.get("id") or 0) != event_id:
                continue
            for rnd in event.get("rounds") or []:
                if (rnd.get("type") or "").lower() in ELIM_ROUND_TYPES:
                    continue
                out[int(rnd.get("id") or 0)] = rnd.get("sections") or []
    return out


def _prelim_forfeit_counts(
    dump: dict, event_id: int, all_entries: set[int] | None = None,
) -> dict[int, int]:
    """entry -> number of prelim rounds it forfeited - XXI.2.A's real
    "forfeited" signal, read from the raw dump rather than approximated from
    how many matches survived ingest.

    A round counts as forfeited by an entry if either (a) a ballot for that
    entry is explicitly flagged `forfeit`, or (b) the entry is registered for
    the event (in `all_entries`) but does not appear ANYWHERE in that round's
    raw sections at all - some tournaments drop an entry from later pairings
    entirely once it has forfeited once, rather than generating a
    forfeit-flagged ballot every remaining round.

    Deliberately not `bye`: a bye (an entry sitting out a round with no
    opponent, usually from an odd field or a round the pairing algorithm
    could not fill) is not a forfeit - the team still showed up, and it still
    appears in the round via its own bye ballot, so rule (b) does not fire
    for it either. Verified against the NPDL's own tournament-level sheet:
    counting byes as forfeits over-excluded 2 of 4 flagged entries at a real
    tournament whose Open Field the sheet gives as 78 of 80, not 76; ignoring
    rule (b) under-excluded an entry who forfeited round 1 explicitly and
    then vanished from every later round's pairings without another
    forfeit-flagged ballot, at a tournament whose Open Field the sheet gives
    as 53 of 54, not 54.
    """
    rounds = _raw_prelim_rounds(dump, event_id)
    counts: dict[int, int] = defaultdict(int)
    if all_entries is None:
        all_entries = set()
        for sections in rounds.values():
            for s in sections:
                for b in s.get("ballots") or []:
                    if b.get("entry"):
                        all_entries.add(int(b["entry"]))
    for sections in rounds.values():
        present: set[int] = set()
        forfeited_here: set[int] = set()
        for s in sections:
            for b in s.get("ballots") or []:
                e = b.get("entry")
                if not e:
                    continue
                e = int(e)
                present.add(e)
                if b.get("forfeit"):
                    forfeited_here.add(e)
        for e in all_entries:
            if e in forfeited_here or e not in present:
                counts[e] += 1
    return counts


def _round_entries(dump: dict, event_id: int) -> dict[int, set[int]]:
    """round_id -> every entry appearing anywhere in that round's raw
    ballots, decided or not - see `_round_widths`, which is just this
    counted."""
    out: dict[int, set[int]] = {}
    for rid, sections in _raw_elim_rounds(dump, event_id).items():
        entries: set[int] = set()
        for s in sections:
            for b in s.get("ballots") or []:
                if b.get("entry"):
                    entries.add(int(b["entry"]))
        out[rid] = entries
    return out


def _round_widths(dump: dict, event_id: int) -> dict[int, int]:
    """round_id -> number of DISTINCT teams appearing anywhere in that round
    (any ballot at all, bye or real) - what XXI.2 means by a round's size.
    `COUNT(*)` on `matches` undercounts whenever a room ended without a
    judged decision, since ingest.py stores no row for it."""
    return {rid: len(entries) for rid, entries in _round_entries(dump, event_id).items()}


def _phantom_pairs(dump: dict, event_id: int) -> list[tuple[int, int, int]]:
    """(entry_a, entry_b, round_id) for every "phantom" elim section: two
    real entries present, the section flagged bye, and NEITHER credited a
    winloss decision - Tabroom's way of recording a same-school pairing the
    tab room resolved without a judge (XXI.5.A). Distinct from an ordinary
    bye (one entry, no opponent at all - not in this list) and from a
    walkover with one side individually flagged bye/forfeit (handled by
    `detect_walkovers_and_closeouts`, since there IS a decided side there).
    """
    out: list[tuple[int, int, int]] = []
    for rid, sections in _raw_elim_rounds(dump, event_id).items():
        for s in sections:
            if not s.get("bye"):
                continue
            by_entry: dict[int, list[dict]] = defaultdict(list)
            for b in s.get("ballots") or []:
                if b.get("entry"):
                    by_entry[int(b["entry"])].append(b)
            if len(by_entry) != 2:
                continue
            if any(_ballot_won_raw(b) for ballots in by_entry.values() for b in ballots):
                continue    # a real decision WAS recorded; not a phantom double-zero
            a, b_ = sorted(by_entry)
            out.append((a, b_, rid))
    return out


def detect_walkovers_and_closeouts(
    dump: dict, event_id: int, school_of: dict[int, str | None],
) -> dict[int, pts.Walkovers]:
    """XXI.5.A-D: same-school walkover/closeout adjustments for one event.

    Only a PAIRED elim section (both entries present in the ballots) where
    one side's every ballot is bye/forfeit-flagged counts as a walkover
    (XXI.5.A: "based on the decision of their school(s) rather than of the
    judge(s)"); a section with only one entry recorded at all is an ordinary
    bye (no opponent to be same-school with), and gets nothing here. A
    closeout is two or more entries in the same section both credited a win
    (XXI.5.B), which the article treats as a walkover chain plus a finals
    penalty when 3+ teams from the same school are involved (XXI.5.D) - here
    every closed-out entry from the same school gets the closeout penalty,
    which is the conservative reading when seeding order isn't in the dump.
    """
    out: dict[int, pts.Walkovers] = defaultdict(pts.Walkovers)
    for section in _raw_elim_sections(dump, event_id):
        by_entry: dict[int, list[dict]] = defaultdict(list)
        for ballot in section.get("ballots") or []:
            if ballot.get("entry"):
                by_entry[int(ballot["entry"])].append(ballot)
        entries = sorted(by_entry)
        if len(entries) == 2:
            a, b = entries
            same_school = bool(school_of.get(a)) and school_of.get(a) == school_of.get(b)
            a_out = _all_bye_or_forfeit(by_entry[a], section)
            b_out = _all_bye_or_forfeit(by_entry[b], section)
            if a_out != b_out:
                # XXI.5.C: the side flagged out is the one BEING walked over
                # (+2); the side that advanced without debating is the one
                # walking over another team (-2).
                advanced, stepped_aside = (b, a) if a_out else (a, b)
                if same_school:
                    out[stepped_aside].got_walked_over += 1
                    out[advanced].walked_over_others_times += 1
                continue
            # The room itself is flagged `bye` with both sides present and
            # neither individually flagged: Tabroom's record of a pairing the
            # tab room resolved rather than a judge. One side is still
            # credited the win (the one that advanced), which is what
            # separates this from `_phantom_pairs`, where neither is. 48 of
            # the 2025 tab's walkover rows look exactly like this and none of
            # them was being counted.
            if section.get("bye") and not a_out and not b_out:
                advanced = _majority_winner(by_entry)
                if advanced is not None and same_school:
                    stepped_aside = b if advanced == a else a
                    out[stepped_aside].got_walked_over += 1
                    out[advanced].walked_over_others_times += 1
                continue
        # XXI.5.B/D: a closeout is two or more same-school entries in one
        # section each credited a win and NO single majority between them -
        # the tab room advancing both rather than a panel deciding. The
        # majority test is what keeps an ordinary same-school 2-1 decision
        # (both sides hold a ballot, one holds more) out of this branch.
        winners = sorted(e for e in entries
                          if any(_ballot_won_raw(b) for b in by_entry[e]))
        if len(winners) >= 2 and _majority_winner(by_entry) is None:
            schools = {school_of.get(e) for e in winners}
            if len(schools) == 1 and None not in schools:
                for e in winners:
                    out[e].closeouts += 1
    return out


# =============================================================================
# Putting one event together.
# =============================================================================

def build_event_facts(conn: sqlite3.Connection, tourn_id: int, event_id: int,
                       tournament_name: str, season: int | None, start: str | None,
                       ) -> EventFacts:
    rounds = _rounds_for_event(conn, event_id)
    num_prelims = sum(1 for r in rounds if not r["is_elim"])
    has_regular_elims = any(r["is_elim"] for r in rounds)

    school_of = _entry_school(conn, event_id)
    persons_of = _entry_persons(conn, event_id)

    # The dump carries every ballot's real bye/forfeit flags and every raw
    # elim section, none of which survive into `matches` - fetched once,
    # unconditionally (it is a local cache read, not a network call), and
    # threaded through field size, elim classification and walkovers alike
    # rather than each recomputing its own DB-only approximation.
    dump = fetch.tournament_dump(tourn_id)
    eligible = eligible_entries(conn, event_id, num_prelims, dump)
    records = prelim_records(conn, event_id, dump)
    first4 = first_n_rounds_record(conn, event_id, 4)
    ballots_won = prelim_ballots_won(conn, event_id, dump)
    elim_results = entry_elim_results(conn, event_id, dump)

    walkovers: dict[int, pts.Walkovers] = {}
    if dump:
        walkovers = detect_walkovers_and_closeouts(dump, event_id, school_of)
        for entry, extra in phantom_walkover_credits(conn, event_id, dump, school_of).items():
            combined = walkovers.get(entry, pts.Walkovers())
            combined.got_walked_over += extra.got_walked_over
            combined.walked_over_others_times += extra.walked_over_others_times
            combined.closeouts += extra.closeouts
            walkovers[entry] = combined

    novice_field_size = _novice_field_size(conn, tourn_id, num_prelims, dump)

    surnames_of = _debater_surnames(conn)

    entries: dict[int, dict] = {}
    for entry_id in school_of:
        wins, losses = records.get(entry_id, (0, 0))
        f4_wins, f4_losses = first4.get(entry_id, (0, 0))
        elim = elim_results.get(entry_id)
        persons = persons_of.get(entry_id, ())
        entries[entry_id] = {
            "school": school_of.get(entry_id),
            "persons": persons,
            "surnames": _surname_pair(persons, surnames_of),
            "wins": wins, "losses": losses,
            "first4_wins": f4_wins, "first4_losses": f4_losses,
            "prelim_ballots_won": ballots_won.get(entry_id, 0),
            "counts_toward_field": entry_id in eligible,
            "elim_value": elim.value if elim else pts.DNB,
            "elim_wins": elim.wins if elim else 0,
            "unscored_reason": elim.unscored_reason if elim else None,
            "walkovers": walkovers.get(entry_id, pts.Walkovers()),
        }

    unscored_reason = None
    if not rounds:
        unscored_reason = "no rounds recorded for this event"
    elif not has_regular_elims and num_prelims >= 6:
        unscored_reason = f"no elims but {num_prelims} rounds - cannot tell prelims from a hidden elim (XXI.6.A)"

    return EventFacts(
        tourn_id=tourn_id, event_id=event_id, tournament_name=tournament_name,
        season=season, start=start, end=(dump or {}).get("end"),
        num_prelims=num_prelims,
        has_regular_elims=has_regular_elims,
        open_field_raw=len(school_of),
        open_field_size=field_size(conn, event_id, num_prelims, dump),
        novice_field_size=novice_field_size,
        first_elim_size=first_elim_size(conn, event_id, dump),
        entries=entries, unscored_reason=unscored_reason,
    )


def _novice_field_size(
    conn: sqlite3.Connection, tourn_id: int, num_prelims: int, dump: dict | None = None,
) -> int:
    """XXI.2.A: the novice/JV field, counted across the whole tournament (not
    per open division - XXI.6.C only excludes novice from the calculation
    when there are multiple OPENS, not from being counted at all).

    `num_prelims` is the OPEN division's round count, reused here as the
    DB-only fallback's forfeit threshold since the novice division's own
    round count is not tracked separately; passing `dump` sidesteps that
    entirely; forfeits are then read from the novice division's own ballots.
    """
    total = 0
    for r in conn.execute(
        "SELECT event_id FROM events WHERE tourn_id=? AND division IN ('novice','jv')",
        (tourn_id,),
    ):
        total += field_size(conn, r["event_id"], num_prelims, dump)
    return total


def open_event_ids(conn: sqlite3.Connection) -> list[tuple[int, int, str, int | None, str | None]]:
    """(tourn_id, event_id, tournament_name, season, start) for every open
    division, across the whole database."""
    return [
        (r["tourn_id"], r["event_id"], r["name"], r["season"], r["start"])
        for r in conn.execute(
            "SELECT e.tourn_id, e.event_id, t.name, t.season, t.start"
            " FROM events e JOIN tournaments t USING (tourn_id)"
            " WHERE e.division='open' ORDER BY t.tourn_id, e.event_id"
        )
    ]


# =============================================================================
# Scoring one event (routes to XXI.1/2/3/5, XXI.4.A, XXI.4.B or XXI.4.C).
# =============================================================================

# The NPDL's per-team tab writes the result as a single letter for a team that
# broke and "W-L" for one that did not. Same letters, same meaning.
RESULT_CODE: dict[int, str] = {
    pts.ELIM_VALUE["triples"]: "T", pts.ELIM_VALUE["doubles"]: "D",
    pts.ELIM_VALUE["octos"]: "O", pts.ELIM_VALUE["quarters"]: "Q",
    pts.ELIM_VALUE["semis"]: "S", pts.ELIM_VALUE["finals"]: "F",
    pts.ELIM_VALUE["champion"]: "C",
}


def result_code(elim_value: int, wins: int, losses: int) -> str:
    if elim_value == pts.DNB:
        return f"{wins}-{losses}"
    return RESULT_CODE.get(elim_value, "")


# XXI.10 / XXI.6.E: the Board can award or withhold points by hand, and the
# NPDL's per-team tab carries those as a `manual_adj` column no Tabroom data
# can reproduce. They are carried here as data, not code, keyed by the
# tournament and team they were granted to; see `docs/npdl/README.md`.
MANUAL_ADJUSTMENTS_FILE = "npdl_manual_adjustments.csv"

_manual_cache: dict[tuple, float] | None = None


def manual_adjustments() -> dict[tuple, float]:
    """(tourn_id, canonical school, surname pair) -> points added by hand.

    Empty when `data/npdl_manual_adjustments.csv` is absent, which is the
    normal case; every row it does hold is labelled in the output so a hand
    adjustment can never be mistaken for a computed one.
    """
    global _manual_cache
    if _manual_cache is not None:
        return _manual_cache
    path = config.DATA / MANUAL_ADJUSTMENTS_FILE
    out: dict[tuple, float] = {}
    if path.exists():
        with path.open(newline="", encoding="utf-8") as fh:
            for row in csv.DictReader(fh):
                surnames = tuple(sorted(s.strip().lower() for s in
                                        (row["surname_a"], row["surname_b"])))
                key = (int(row["tourn_id"]), _raw_school_key(row["school"]), surnames)
                out[key] = float(row["manual_adj"])
    _manual_cache = out
    return out


def manual_adjustment(tourn_id: int, school: str | None,
                       surnames: tuple[str, str] | None) -> float:
    """The hand adjustment for one team at one tournament, or 0.0.

    Looked up by raw school key and surname pair rather than person ids: the
    overrides file is written from the NPDL's sheet, which has neither. A
    hybrid's "A/B" school matches on either component.
    """
    table = manual_adjustments()
    if not table or not surnames:
        return 0.0
    for part in sorted({_raw_school_key(p) for p in (school or "").split("/") if p.strip()}):
        hit = table.get((tourn_id, part, surnames))
        if hit is not None:
            return hit
    return 0.0

def score_event(fact: EventFacts) -> tuple[list[dict], list[dict]]:
    """Score every entry of one open-division event.

    Returns ``(scored_rows, unscored_rows)``. A scored row carries every
    column `npdl_points` needs except tourn_id/event_id/season, which the
    caller already has. An unscored row is ``{"entry_id", "reason"}``.
    """
    if fact.unscored_reason:
        return [], [{"entry_id": eid, "reason": fact.unscored_reason} for eid in fact.entries]

    kind = pts.classify_tournament_kind(fact.tournament_name)
    # The number of DISTINCT schools we can name is only a lower bound on how
    # many attended, so it can disqualify a tournament under XXI.1.D only when
    # every team in the field carries a school. Tabroom lets a tournament
    # anonymise its entry codes ("AF Noonan & Scott", "Ethan Cai & Kellan
    # Chen"), and at 114 open events in this database not one entry has a
    # school at all while others have them for only part of the field; reading
    # that as "fewer than five schools attended" zeroed tournaments the NPDL
    # scored. None means "cannot be evaluated" - see EligibilityFacts.
    in_field = [e for e in fact.entries.values() if e["counts_toward_field"]]
    named = {e["school"] for e in in_field if e["school"]}
    complete = bool(in_field) and all(e["school"] for e in in_field)
    open_schools = len(named) if complete else None
    scored: list[dict] = []
    unscored: list[dict] = []

    if kind == "invitational":
        elig_facts = pts.EligibilityFacts(
            division="open", is_invitational=True, open_schools=open_schools,
            open_teams=fact.open_field_size, num_prelims=fact.num_prelims,
            team_size=2, start_date=fact.start, host_kind="assumed",
            announced_in_time=True, end_date=fact.end,
        )
        eligible, reason = pts.invitational_eligible(elig_facts)
        if not eligible:
            for eid, e in fact.entries.items():
                scored.append(dict(
                    entry_id=eid, school=e["school"], persons=e["persons"], points=0.0,
                    rule="invitational", eligible=False, reason=reason, counts_toward_toc=False,
                ))
            return scored, unscored

        breaking_records = [(e["wins"], e["losses"]) for e in fact.entries.values()
                             if e["elim_value"] not in (None, pts.DNB)]
        floor = pts.compute_points_floor(breaking_records)
        five_schools = open_schools is None or open_schools >= 5
        for eid, e in fact.entries.items():
            if e["elim_value"] is None:
                unscored.append({"entry_id": eid, "reason": e["unscored_reason"]})
                continue
            result = pts.invitational_points(
                open_field_size=fact.open_field_size, novice_field_size=fact.novice_field_size,
                first_elim_size=fact.first_elim_size, elim_reached=e["elim_value"],
                num_prelims=fact.num_prelims, prelim_wins=e["wins"], prelim_losses=e["losses"],
                points_floor=floor, five_schools=five_schools, walkovers=e["walkovers"],
            )
            manual = manual_adjustment(fact.tourn_id, e["school"], e["surnames"])
            scored.append(dict(
                entry_id=eid, school=e["school"], persons=e["persons"],
                points=result.points + manual,
                rule="invitational", eligible=True, reason="eligible", counts_toward_toc=True,
                result=result_code(e["elim_value"], e["wins"], e["losses"]),
                base_points=result.base_points, walkover_adjustment=result.walkover_points,
                adjustment=result.adjustment, manual_adj=manual,
            ))
        return scored, unscored

    if kind == "toc":
        for eid, e in fact.entries.items():
            if e["elim_value"] is None:
                unscored.append({"entry_id": eid, "reason": e["unscored_reason"]})
                continue
            broke = e["elim_value"] != pts.DNB
            champion = e["elim_value"] == pts.ELIM_VALUE["champion"]
            points = pts.toc_points(
                prelim_ballots_won=e["prelim_ballots_won"], broke=broke,
                elim_wins=e["elim_wins"], champion=champion,
                open_field_size=fact.open_field_size, first_elim_size=fact.first_elim_size,
            )
            scored.append(dict(
                entry_id=eid, school=e["school"], persons=e["persons"], points=points,
                rule="toc", eligible=True, reason="eligible", counts_toward_toc=True,
            ))
        return scored, unscored

    if kind == "chssa_league":
        for eid, e in fact.entries.items():
            points = pts.chssa_league_points(e["first4_wins"], e["first4_losses"])
            scored.append(dict(
                entry_id=eid, school=e["school"], persons=e["persons"], points=points,
                rule="chssa_league", eligible=True, reason="eligible", counts_toward_toc=True,
            ))
        return scored, unscored

    # kind == "qualifier": XXI.4.C needs a role (alternate vs qualifier) and
    # the tournament's total entry count, neither of which Tabroom labels -
    # reported unscored rather than guessed, per the module's robustness rule.
    for eid in fact.entries:
        unscored.append({
            "entry_id": eid,
            "reason": "XXI.4.C qualifier: alternate/qualifier role is not recoverable "
                      "from Tabroom data",
        })
    return scored, unscored


# =============================================================================
# Materialising npdl_points and npdl_season_points.
# =============================================================================

def _scope_gate(conn: sqlite3.Connection) -> tuple[set[int], set[int]]:
    """Which tournaments the NPDL's own rankings sheets say counted.

    Returns ``(keep_ids, gated_seasons)``: `keep_ids` is every tourn_id the
    sheets link to or name-match (see scope.py), and `gated_seasons` is every
    season where the sheet actually says something (mode != 'none') - a
    season with no published sheet yet (the current one, or one NPDL has not
    posted) is NOT gated, since there is nothing to check against and our own
    structural eligibility (XXI.1) is all there is to go on.
    """
    result = scope_mod.resolve(conn, refresh=False)
    gated = {s for s, info in result["seasons"].items() if info["mode"] != "none"}
    return result["keep"], gated


# =============================================================================
# XXI.7's team identity: school + both surnames, NOT our internal person_id
# pair. See `team_name_key` for why aggregating by person_id fragments a real
# partnership's season whenever identity.py resolves the same two humans to
# different ids at different tournaments.
# =============================================================================

def _canonical_school_key(school: str | None, school_index: dict) -> str:
    """Normalise a school string the same way `entries.school` and the NPDL's
    own sheets are compared: split a hybrid "A/B" on the slash, canonicalise
    each half through the NPDL's own school directory (the same index
    `publish.py`'s school-variant collapse uses), and fall back to a plain
    normalised token string for anything the directory does not recognise
    (e.g. "Independent") so it can still match an identical spelling."""
    parts = [p.strip() for p in (school or "").split("/") if p.strip()]
    if not parts:
        return ""
    canon = set()
    for p in parts:
        rec = rankings.canonicalise(p, school_index)
        canon.add(rec["name"] if rec else _raw_school_key(p))
    return "/".join(sorted(canon))


def team_name_key(
    school: str | None, persons: tuple[int, ...],
    surnames_of: dict[int, str], school_index: dict,
) -> tuple[str, tuple[str, str]] | None:
    """(canonical school, sorted surname pair) for one team's result, or None
    if either partner's surname is unresolved (nothing safe to group on)."""
    if len(persons) != 2:
        return None
    a, b = surnames_of.get(persons[0], ""), surnames_of.get(persons[1], "")
    if not a or not b:
        return None
    return (_canonical_school_key(school, school_index), tuple(sorted((a, b))))


def materialise(conn: sqlite3.Connection) -> dict:
    """Score every open-division event in the database and write
    `npdl_points` (per team per tournament) and `npdl_season_points` (per
    team per season, XXI.7). Deterministic: iterates tournaments and events
    in id order, and every intermediate dict is turned into a list sorted
    before it can affect an aggregate.

    A tournament in a season the NPDL has published a rankings sheet for, but
    that the sheet does not list as counted, is scored zero here (reason
    'XXI.10: not in the NPDL's published tournament list for its season') -
    XXI.1-5 describe which tournaments SHOULD count, but the league's own
    sheet is the ground truth for which ones actually got submitted, approved
    and reported in time (XXI.1.F, XXI.10), none of which this database can
    see directly.
    """
    init_schema(conn)
    conn.execute("DELETE FROM npdl_points")
    conn.execute("DELETE FROM npdl_season_points")
    keep_ids, gated_seasons = _scope_gate(conn)
    surnames_of = _debater_surnames(conn)
    school_index = rankings.school_lookup()

    unscored_all: list[dict] = []
    # Keyed by (season, canonical school, surname pair) - XXI.7's real team
    # identity, NOT our internal person_id pair; see `team_name_key`.
    season_breakdown: dict[tuple, list[dict]] = defaultdict(list)
    season_school: dict[tuple, str | None] = {}
    season_person_votes: dict[tuple, Counter] = defaultdict(Counter)

    events = open_event_ids(conn)
    for tourn_id, event_id, name, season, start in events:
        if season in gated_seasons and tourn_id not in keep_ids:
            for eid in _entry_school(conn, event_id):
                conn.execute(
                    "INSERT OR REPLACE INTO npdl_points VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (tourn_id, event_id, eid, season, name, None, None, None, 0.0,
                     "invitational", 0,
                     "XXI.10: not in the NPDL's published tournament list for its season", 0),
                )
            continue
        fact = build_event_facts(conn, tourn_id, event_id, name, season, start)
        scored, unscored = score_event(fact)
        for u in unscored:
            unscored_all.append({"tourn_id": tourn_id, "event_id": event_id,
                                  "tournament": name, "season": season, **u})
        for row in scored:
            persons = row["persons"]
            pa = persons[0] if len(persons) > 0 else None
            pb = persons[1] if len(persons) > 1 else None
            conn.execute(
                "INSERT OR REPLACE INTO npdl_points VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (tourn_id, event_id, row["entry_id"], season, name, row["school"],
                 pa, pb, row["points"], row["rule"], int(row["eligible"]), row["reason"],
                 int(row["counts_toward_toc"])),
            )
            if not row["eligible"] or season is None:
                continue
            name_key = team_name_key(row["school"], persons, surnames_of, school_index)
            if name_key is None:
                continue
            key = (season, *name_key)
            season_breakdown[key].append({
                "tourn_id": tourn_id, "tournament": name,
                "points": row["points"], "rule": row["rule"],
            })
            season_school[key] = row["school"]
            season_person_votes[key][tuple(sorted(persons))] += 1
    conn.commit()

    totals: dict[tuple, float] = {
        key: pts.season_total([b["points"] for b in rows])
        for key, rows in season_breakdown.items()
    }
    by_season: dict[int, dict[tuple, float]] = defaultdict(dict)
    for key, total in totals.items():
        by_season[key[0]][key] = total

    for season in sorted(by_season):
        scores = by_season[season]
        ranks = pts.rank_by_score(scores)
        for key in sorted(scores):
            breakdown = sorted(season_breakdown[key], key=lambda b: (-b["points"], b["tourn_id"]))
            # The representative (person_a, person_b) for this name-group is
            # whichever actual pairing recurs most often in its results
            # (ties broken by the pair itself, for determinism) - a display
            # id, not the grouping key, which is the name above.
            pair = min(season_person_votes[key].items(),
                       key=lambda kv: (-kv[1], kv[0]))[0]
            conn.execute(
                "INSERT OR REPLACE INTO npdl_season_points VALUES (?,?,?,?,?,?,?)",
                (season, pair[0], pair[1], season_school.get(key), scores[key],
                 ranks[key], json.dumps(breakdown)),
            )
    conn.commit()

    return {
        "open_events": len(events),
        "npdl_points_rows": conn.execute("SELECT COUNT(*) FROM npdl_points").fetchone()[0],
        "npdl_season_points_rows": conn.execute(
            "SELECT COUNT(*) FROM npdl_season_points").fetchone()[0],
        "unscored": unscored_all,
    }
