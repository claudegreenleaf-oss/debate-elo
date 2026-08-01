"""SQLite schema and connection helpers."""
from __future__ import annotations

import sqlite3
from pathlib import Path

from . import config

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

-- One database per format, so every row in here shares one `format` value. It
-- is stored anyway: it makes a database self-describing for anything reading it
-- directly, and it turns "did I point this at the right file" into a query.
CREATE TABLE IF NOT EXISTS events (
    event_id   INTEGER PRIMARY KEY,
    tourn_id   INTEGER REFERENCES tournaments(tourn_id),
    name       TEXT,
    abbr       TEXT,
    category   TEXT,
    division   TEXT,
    format     TEXT
);

-- Self-description: which format this database holds, and how its sides are
-- named. The matches table stores every debate as gov/opp because that is what
-- parli called them and ~35 scripts in tools/ read those columns; gov is side 1
-- and is Aff in LD and policy, Pro in PF.
CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT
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

-- Chapter id -> school name, from the roster at the top of each dump. Tabroom
-- names the school there in 98.9% of roster rows, and it is the ONLY place the
-- name appears for a debater whose entry code carries no school - codes like
-- "Richard Colgrove" or "124" are common and parse to nothing. Ingest used to
-- keep students.chapter (the id) and discard the name beside it, which left 21%
-- of rated parli debaters with no school at all.
CREATE TABLE IF NOT EXISTS chapters (
    chapter    INTEGER PRIMARY KEY,
    name       TEXT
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
-- tournament (every format, plus congress and speech), because a judge's
-- reliability comes from their whole record, not just their rounds in the
-- format being rated. `in_format` is the subset that is this database's format;
-- it was called `parli` when parli was the only one.
CREATE TABLE IF NOT EXISTS judge_activity (
    judge_id   INTEGER,
    tourn_id   INTEGER,
    date       TEXT,
    ballots    INTEGER,
    in_format  INTEGER,
    PRIMARY KEY (judge_id, tourn_id)
);

CREATE INDEX IF NOT EXISTS ix_judge_date ON judge_activity(date);
CREATE INDEX IF NOT EXISTS ix_matches_sort   ON matches(sort_key);
CREATE INDEX IF NOT EXISTS ix_matches_event  ON matches(event_id);
CREATE INDEX IF NOT EXISTS ix_entries_tourn  ON entries(tourn_id);
CREATE INDEX IF NOT EXISTS ix_ed_person      ON entry_debaters(person_id);
CREATE INDEX IF NOT EXISTS ix_rounds_event   ON rounds(event_id);
CREATE INDEX IF NOT EXISTS ix_ballots_match  ON ballots(match_id);

-- The cleaning pass deletes by tournament, one tournament at a time, and
-- cascades down to speaker points by ballot. Without these it does a full table
-- scan per statement: at one league's size that was invisible, but public forum
-- now holds 8,943 tournaments, 688k matches, 1.6M ballots and 2.5M speaker
-- points, and roughly 1,800 empty tournaments to remove - so the same loop
-- became ~1,800 scans of every table and ran for eight hours without finishing.
-- Deleting by an unindexed column is the whole cost; these make it a seek.
-- The school-tidying pass runs one `UPDATE entries SET school=? WHERE school=?`
-- per DISTINCT school. Public forum has 16,740 distinct school strings over
-- 340,779 entries, so unindexed that is 5.7 BILLION row visits and it ran for
-- eight hours without finishing. Parli has ~2,700 schools over ~30k entries -
-- four orders of magnitude cheaper, which is why this was invisible until the
-- data went national.
CREATE INDEX IF NOT EXISTS ix_entries_school ON entries(school);
CREATE INDEX IF NOT EXISTS ix_sp_ballot      ON speaker_points(ballot_id);
CREATE INDEX IF NOT EXISTS ix_sp_person      ON speaker_points(person_id);
CREATE INDEX IF NOT EXISTS ix_rounds_tourn   ON rounds(tourn_id);
CREATE INDEX IF NOT EXISTS ix_events_tourn   ON events(tourn_id);
CREATE INDEX IF NOT EXISTS ix_matches_tourn  ON matches(tourn_id);
CREATE INDEX IF NOT EXISTS ix_ballots_entry  ON ballots(entry_id);
"""


# SQLite's defaults are tuned for a small database on a slow disk, and this is
# neither: public forum alone is 506 MB over 688k matches, 1.6M ballots and 2.5M
# speaker points. The default 2 MB page cache against a half-gigabyte file means
# almost every read is a fresh pread, which is what a profile of the publish step
# showed - `pread` was the hottest leaf by a factor of three. Measured 7.15x on
# the joins publish and load_matches actually run.
#
# `synchronous=NORMAL` is the only one with a tradeoff, and under WAL it is the
# documented safe setting: a power loss can cost the last transaction but cannot
# corrupt the database. Everything here is rebuildable from the cache anyway.
TUNING = (
    # Wait for a lock rather than failing instantly. Readers and writers coexist
    # under WAL, but a bulk DELETE (db.reset) needs an exclusive lock and a
    # long-running reader will hold it off - which surfaced as "database is
    # locked" the moment an audit loop ran beside a rebuild. Sixty seconds is
    # far longer than any real contention here and turns a crash into a pause.
    "PRAGMA busy_timeout=60000",
    "PRAGMA synchronous=NORMAL",
    "PRAGMA cache_size=-262144",     # 256 MB, negative means KiB not pages
    "PRAGMA temp_store=MEMORY",      # sorts and temp b-trees stay off disk
    "PRAGMA mmap_size=1073741824",   # 1 GB memory-mapped reads
)


def connect(path: Path | None = None) -> sqlite3.Connection:
    # Resolved at call time, not import time, so config.set_format() redirects
    # every later connection.
    conn = sqlite3.connect(path or config.db_path())
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    for pragma in TUNING:
        conn.execute(pragma)
    return conn


def _columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}


def migrate(conn: sqlite3.Connection) -> list[str]:
    """Bring an existing database up to the current schema in place.

    The parli database predates multi-format support and was built before
    ``events.format`` and ``meta`` existed, and with ``judge_activity.parli``
    where ``in_format`` now is. Rebuilding it from cache would work but takes
    minutes and would silently discard the identity merges in it, so it is
    migrated instead. Returns the statements applied, for logging.
    """
    applied: list[str] = []
    if "format" not in _columns(conn, "events"):
        conn.execute("ALTER TABLE events ADD COLUMN format TEXT")
        applied.append("events.format")
    # Rows written before the column existed can only have been parli: it was
    # the only format the classifier admitted.
    filled = conn.execute(
        "UPDATE events SET format=? WHERE format IS NULL", (config.DEFAULT_FORMAT,)
    ).rowcount
    if filled:
        applied.append(f"events.format backfilled on {filled} rows")
    ja = _columns(conn, "judge_activity")
    if ja and "in_format" not in ja and "parli" in ja:
        conn.execute("ALTER TABLE judge_activity RENAME COLUMN parli TO in_format")
        applied.append("judge_activity.parli -> in_format")
    if applied:
        conn.commit()
    return applied


def set_meta(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute("INSERT OR REPLACE INTO meta (key, value) VALUES (?,?)", (key, value))


def get_meta(conn: sqlite3.Connection, key: str, default: str | None = None):
    row = conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    return row[0] if row else default


def write_meta(conn: sqlite3.Connection, fmt: str | None = None) -> None:
    """Stamp the database with what it holds."""
    fmt = fmt or config.FORMAT
    meta = config.format_meta(fmt)
    set_meta(conn, "format", fmt)
    set_meta(conn, "format_label", meta["label"])
    set_meta(conn, "team_size", str(meta["team_size"]))
    set_meta(conn, "side1", meta["sides"][0])
    set_meta(conn, "side2", meta["sides"][1])
    conn.commit()


def init(path: Path | None = None, fmt: str | None = None) -> sqlite3.Connection:
    conn = connect(path)
    conn.executescript(SCHEMA)
    migrate(conn)
    write_meta(conn, fmt)
    return conn


def reset(path: Path | None = None, fmt: str | None = None) -> sqlite3.Connection:
    """Drop ingested data, keeping the HTTP cache intact."""
    conn = init(path, fmt=fmt)
    for table in (
        "speaker_points", "ballots", "matches", "rounds", "entry_debaters", "chapters",
        "entries", "debaters", "students", "tournament_students", "events",
        "judge_activity", "tournaments",
    ):
        conn.execute(f"DELETE FROM {table}")
    conn.execute("DELETE FROM sqlite_sequence WHERE name='matches'")
    # The meta table is not in the wipe list, but rewrite it anyway so a reset
    # under a different format cannot leave the old stamp behind.
    write_meta(conn, fmt)
    conn.commit()
    return conn
