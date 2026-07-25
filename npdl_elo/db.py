"""SQLite schema and connection helpers."""
from __future__ import annotations

import sqlite3
from pathlib import Path

from .config import DB_PATH

SCHEMA = """
PRAGMA journal_mode=WAL;

CREATE TABLE IF NOT EXISTS tournaments (
    tourn_id   INTEGER PRIMARY KEY,
    name       TEXT,
    webname    TEXT,
    start      TEXT,
    season     INTEGER,
    city       TEXT,
    state      TEXT,
    source     TEXT
);

CREATE TABLE IF NOT EXISTS events (
    event_id   INTEGER PRIMARY KEY,
    tourn_id   INTEGER REFERENCES tournaments(tourn_id),
    name       TEXT,
    abbr       TEXT,
    category   TEXT,
    division   TEXT
);

CREATE TABLE IF NOT EXISTS debaters (
    person_id    INTEGER PRIMARY KEY,
    display_name TEXT,
    last_name    TEXT,
    school       TEXT,
    first_seen   TEXT,
    last_seen    TEXT
);

-- Tabroom's public dump carries a school roster at the top level, outside the
-- per-event data, giving each competitor's real first and last name against the
-- same numeric id used on their speaker-point rows. That is authoritative, so
-- it beats inferring surnames from partnership labels.
CREATE TABLE IF NOT EXISTS students (
    person_id  INTEGER PRIMARY KEY,
    first      TEXT,
    last       TEXT,
    chapter    INTEGER
);

-- Which competitors a school registered at a given tournament. Needed because
-- entry->person links are otherwise harvested from speaker-point rows, and a
-- tournament that recorded no speaks would lose every one of its debaters.
CREATE TABLE IF NOT EXISTS tournament_students (
    tourn_id   INTEGER,
    person_id  INTEGER,
    chapter    INTEGER,
    PRIMARY KEY (tourn_id, person_id)
);

CREATE TABLE IF NOT EXISTS entries (
    entry_id   INTEGER PRIMARY KEY,
    tourn_id   INTEGER REFERENCES tournaments(tourn_id),
    event_id   INTEGER REFERENCES events(event_id),
    code       TEXT,
    name       TEXT,
    school     TEXT
);

CREATE TABLE IF NOT EXISTS entry_debaters (
    entry_id   INTEGER REFERENCES entries(entry_id),
    person_id  INTEGER REFERENCES debaters(person_id),
    PRIMARY KEY (entry_id, person_id)
);

CREATE TABLE IF NOT EXISTS rounds (
    round_id   INTEGER PRIMARY KEY,
    event_id   INTEGER REFERENCES events(event_id),
    tourn_id   INTEGER REFERENCES tournaments(tourn_id),
    label      TEXT,
    type       TEXT,
    start_time TEXT,
    seq        INTEGER,      -- ordinal within the event
    is_elim    INTEGER
);

-- One row per debate actually contested (byes and unjudged sections excluded).
CREATE TABLE IF NOT EXISTS matches (
    match_id     INTEGER PRIMARY KEY AUTOINCREMENT,
    round_id     INTEGER REFERENCES rounds(round_id),
    event_id     INTEGER REFERENCES events(event_id),
    tourn_id     INTEGER REFERENCES tournaments(tourn_id),
    section_id   INTEGER,
    gov_entry    INTEGER,
    opp_entry    INTEGER,
    gov_ballots  REAL,       -- ballots won by government
    opp_ballots  REAL,
    n_ballots    INTEGER,
    gov_score    REAL,       -- gov_ballots / n_ballots, in [0,1]
    gov_points   REAL,       -- summed speaker points, NULL when unrecorded
    opp_points   REAL,
    sort_key     TEXT        -- chronological ordering key
);

CREATE TABLE IF NOT EXISTS ballots (
    ballot_id  INTEGER PRIMARY KEY,
    match_id   INTEGER REFERENCES matches(match_id),
    entry_id   INTEGER,
    judge_id   INTEGER,
    judge_name TEXT,
    side       INTEGER,
    won        INTEGER
);

CREATE TABLE IF NOT EXISTS speaker_points (
    ballot_id  INTEGER REFERENCES ballots(ballot_id),
    person_id  INTEGER,
    points     REAL
);

-- Judge workload per tournament, counted across *all* events at that
-- tournament (LD, PF, policy, congress included), because a judge's
-- reliability comes from their whole record, not just their parli rounds.
CREATE TABLE IF NOT EXISTS judge_activity (
    judge_id   INTEGER,
    tourn_id   INTEGER,
    date       TEXT,
    ballots    INTEGER,
    parli      INTEGER,
    PRIMARY KEY (judge_id, tourn_id)
);

CREATE INDEX IF NOT EXISTS ix_judge_date ON judge_activity(date);
CREATE INDEX IF NOT EXISTS ix_matches_sort   ON matches(sort_key);
CREATE INDEX IF NOT EXISTS ix_matches_event  ON matches(event_id);
CREATE INDEX IF NOT EXISTS ix_entries_tourn  ON entries(tourn_id);
CREATE INDEX IF NOT EXISTS ix_ed_person      ON entry_debaters(person_id);
CREATE INDEX IF NOT EXISTS ix_rounds_event   ON rounds(event_id);
CREATE INDEX IF NOT EXISTS ix_ballots_match  ON ballots(match_id);
"""


def connect(path: Path | None = None) -> sqlite3.Connection:
    conn = sqlite3.connect(path or DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def init(path: Path | None = None) -> sqlite3.Connection:
    conn = connect(path)
    conn.executescript(SCHEMA)
    conn.commit()
    return conn


def reset(path: Path | None = None) -> sqlite3.Connection:
    """Drop ingested data, keeping the HTTP cache intact."""
    conn = init(path)
    for table in (
        "speaker_points", "ballots", "matches", "rounds", "entry_debaters",
        "entries", "debaters", "students", "tournament_students", "events", "judge_activity", "tournaments",
    ):
        conn.execute(f"DELETE FROM {table}")
    conn.execute("DELETE FROM sqlite_sequence WHERE name='matches'")
    conn.commit()
    return conn
