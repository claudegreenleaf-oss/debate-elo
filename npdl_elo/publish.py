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

import logging
import re
import sqlite3

from . import report, speaks
from .config import REPORTS
from .ratings import (EloParams, GlickoParams, glicko_rating, load_matches,
                      load_schools, load_speaks,
                      load_leagues, run_elo, run_glicko)

log = logging.getLogger(__name__)

# Tabroom is full of practice and scratch tournaments; they are real data but
# not competition results, and they distort everything downstream.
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
    name_certain INTEGER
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
    ballots      INTEGER,
    dropped      INTEGER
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
SELECT r.person_id, r.name, r.school, r.elo, r.peak_elo, r.glicko2, r.glicko2_rd,
       r.rounds, r.wins, r.win_pct, r.first_season, r.last_season, r.seasons,
       r.divisions, r.name_certain,
       s.z_adj_mean AS speaks_z, s.avg AS speaks_avg, s.scale AS speaks_scale,
       s.ballots AS speaks_ballots
FROM debater_ratings r
LEFT JOIN debater_speaks s USING (person_id);

DROP VIEW IF EXISTS v_season_ranks;
CREATE VIEW v_season_ranks AS
SELECT season, rank, name, school, elo, change, peak, rounds, wins, win_pct,
       divisions, person_id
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


# --- cleaning ---------------------------------------------------------------

def clean(conn: sqlite3.Connection) -> dict:
    """Quarantine rows that should not be trusted, and tidy the text fields."""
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

    # 4. Tournaments that survived ingest but produced no contested match carry
    #    no information; drop them so counts mean what they say.
    empty = conn.execute(
        "SELECT tourn_id FROM tournaments WHERE tourn_id NOT IN"
        " (SELECT DISTINCT tourn_id FROM matches)"
    ).fetchall()
    for row in empty:
        conn.execute("DELETE FROM entry_debaters WHERE entry_id IN"
                     " (SELECT entry_id FROM entries WHERE tourn_id=?)", (row[0],))
        conn.execute("DELETE FROM entries WHERE tourn_id=?", (row[0],))
        # Rounds reference events, so they have to go first.
        conn.execute("DELETE FROM rounds WHERE tourn_id=?", (row[0],))
        conn.execute("DELETE FROM events WHERE tourn_id=?", (row[0],))
        conn.execute("DELETE FROM tournaments WHERE tourn_id=?", (row[0],))
    stats["empty_tournaments_removed"] = len(empty)

    # 5. Debaters left with no linked entry (all their entries were removed).
    orphans = conn.execute(
        "DELETE FROM debaters WHERE person_id NOT IN"
        " (SELECT DISTINCT person_id FROM entry_debaters)"
    ).rowcount
    stats["orphan_debaters_removed"] = max(0, orphans)

    conn.commit()
    return stats


# --- materialisation --------------------------------------------------------

def publish(conn: sqlite3.Connection, params: EloParams) -> dict:
    """Compute ratings and speaker summaries, and write them into the database."""
    conn.executescript(CLEAN_SCHEMA)
    matches = load_matches(conn)
    if not matches:
        raise SystemExit("No matches to publish - run `build` first.")

    # speaks= is not optional: without it the fusion parameters sit in
    # elo_params.json doing nothing, which is how home_league_adj nearly
    # shipped inert.
    state, _ = run_elo(matches, params, schools=load_schools(conn),
                       leagues=load_leagues(conn), speaks=load_speaks(conn))
    players, _ = run_glicko(matches, GlickoParams(side_adv=params.side_adv))
    glicko = {pid: glicko_rating(g) for pid, g in players.items()}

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
        conn.execute(
            "INSERT OR REPLACE INTO debater_ratings VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (pid, display, person["last_name"] if person else None,
             (person["school"] if person else None) or entry_school.get(pid),
             round(rating, 1), round(state.peak.get(pid, rating), 1),
             round(g_rating, 1) if g_rating else None,
             round(g_rd, 1) if g_rd else None,
             games, round(wins, 2), round(100 * wins / games, 1) if games else None,
             min(seasons.get(pid, {0})), max(seasons.get(pid, {0})),
             len(seasons.get(pid, ())),
             ",".join(sorted(divisions.get(pid, ()))),
             0 if "?" in display else 1),
        )

    conn.execute("DELETE FROM season_ratings")
    for season in sorted({m.season for m in matches}):
        for row in report.season_leaderboard(
            conn, matches, params, season=season, min_games=1, limit=10**9,
            state=state,
        ):
            conn.execute(
                "INSERT OR REPLACE INTO season_ratings VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (season, row["person_id"], row["name"], row["school"], row["elo"],
                 row["start_elo"], row["change"], row["peak"], row["rounds"],
                 row["wins"], row["win_pct"], row["divisions"], row["rank"]),
            )

    conn.execute("DELETE FROM debater_speaks")
    for row in speaks.by_debater(conn, min_ballots=1):
        conn.execute(
            "INSERT OR REPLACE INTO debater_speaks VALUES (?,?,?,?,?,?,?,?,?)",
            (row["person_id"], row["z_adj_mean"], row["z_mean"], row["scale"],
             row["avg"], row["avg_trimmed"], row["best"], row["ballots"],
             row["dropped"]),
        )

    conn.execute("DELETE FROM partnerships")
    for row in report.team_table(conn, matches, params, min_rounds=1, limit=10**9):
        a, b = sorted(row["person_ids"])
        conn.execute(
            "INSERT OR REPLACE INTO partnerships VALUES (?,?,?,?,?,?,?,?,?)",
            (a, b, row["team"], row["school"], row["team_elo"], row["rounds"],
             row["wins"], row["win_pct"], row["seasons"]),
        )

    conn.executescript(VIEWS)

    audit = speaks.audit(conn)
    q = lambda s: conn.execute(s).fetchone()[0]  # noqa: E731
    facts = {
        "tournaments": q("SELECT COUNT(*) FROM tournaments"),
        "matches": q("SELECT COUNT(*) FROM matches"),
        "debaters": q("SELECT COUNT(*) FROM debater_ratings"),
        "debaters_named": q("SELECT COUNT(*) FROM debater_ratings WHERE name_certain=1"),
        "partnerships": q("SELECT COUNT(*) FROM partnerships"),
        "season_ratings": q("SELECT COUNT(*) FROM season_ratings"),
        "speaker_awards": audit["awards_total"],
        "speaker_awards_valid": audit["awards_valid"],
        "seasons": q("SELECT COUNT(DISTINCT season) FROM tournaments"),
        "gov_win_rate": q("SELECT ROUND(AVG(gov_score),4) FROM matches"),
    }
    conn.execute("DELETE FROM data_quality")
    for k, v in {**facts, **audit}.items():
        conn.execute("INSERT OR REPLACE INTO data_quality VALUES (?,?,?)",
                     (k, str(v), None))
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
