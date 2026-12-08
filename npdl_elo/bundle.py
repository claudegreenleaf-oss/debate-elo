"""Export the whole dataset as one JSON bundle for client-side use.

The search page and the browser extension both run with no server, so
everything they need has to travel with them: ratings, rosters, records, and
enough head-to-head history to answer "have these two met?".

The format is deliberately column-oriented - arrays of arrays with a separate
field list rather than an array of objects - because repeating twelve key names
across 12,417 debaters triples the size for nothing. It expands to objects in a
few lines on the other side.

The extension keeps this bundle as its starting point and then folds in new
results itself, straight from Tabroom's public per-tournament JSON, so it never
needs a server or a rebuild to stay current.
"""
from __future__ import annotations

import datetime as _dt
import json
import sqlite3
from collections import Counter, defaultdict

from . import config, curves as curves_mod, enrich, movers as movers_mod, search
from . import config, enrich, optout, search
from . import config, enrich, search
from . import npdl_planner
from . import npdl_points as npdl_pts
from . import npdl_points_db
from . import config, enrich, search, topics
from .ratings import BASE_RATING, EloParams

BUNDLE_NAME = "bundle.json"


# enrich.replay's per-round row is positional, and this module depends on three
# of its fields by index. All three exist because the engine emits a
# ratings.RoundRecord per debater per round (run_elo(record_rounds=True)) and
# replay reports it rather than re-deriving anything. Before that, replay kept
# its own simplified copy of the rating arithmetic: rows 9 and 10 were raw
# ratings rather than the display ones the leaderboard publishes, and there was
# no match id on the row at all - the pairing had to be recovered by walking the
# match list in the same order and hoping it still lined up.
#
# So this is a hard dependency, not a convenience. If it is ever reverted, the
# failure must be a sentence naming the cause rather than an IndexError three
# modules away, or a silent regression to raw ratings - which is worse, because
# the histories would still render and just stop matching the rating above them.
REPLAY_MATCH_ID = 14   # RoundRecord.match_id
REPLAY_BEFORE = 9      # RoundRecord.shown_before - a DISPLAY rating
REPLAY_DELTA = 10      # shown_after - shown_before
REPLAY_SEASON = 1
REPLAY_DATE = 2


def db_meta(conn: sqlite3.Connection, key: str) -> str | None:
    """Read the database's self-description, tolerating an older file."""
    try:
        row = conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    except sqlite3.OperationalError:
        return None
    return row[0] if row else None


def _check_replay_contract(replay: dict) -> None:
    rows = next((r for r in replay["history"].values() if r), None)
    if rows is None:
        return
    row = rows[0]
    if len(row) <= REPLAY_MATCH_ID or not isinstance(row[REPLAY_MATCH_ID], int):
        raise RuntimeError(
            "enrich.replay no longer emits a match id at row index"
            f" {REPLAY_MATCH_ID} (row has {len(row)} fields). bundle.py needs"
            " it, and needs rows 9/10 to be display ratings. Both come from"
            " run_elo(record_rounds=True) and ratings.RoundRecord - if that has"
            " been reverted, restore it rather than re-deriving the pairing"
            " here, or the shipped histories will stop matching the published"
            " ratings.")


def _check_school_contract(debaters: dict, schools_rows: list, i_debaters: int,
                           i_school: int, i_row_school: int) -> None:
    """A school panel's header count and its own roster must be one number.

    The page draws the header from the schools row and the list beneath it by
    filtering the debaters rows on ``d.school === o.school``, so the two agree
    only while both are keyed on the same string. They were not: the schools
    table was aggregated on the NPDL directory's canonical name and the debaters
    rows shipped the rating table's own school, which left 171 of 1,156 panels
    claiming a headcount their roster contradicted - and 13 of them, CCA among
    them, printing a non-zero count above an empty list.

    Checked here rather than in a test because it is a property of the shipped
    artefact: any future change to either key breaks it silently otherwise.
    """
    roster: dict[str, int] = {}
    for row in debaters["rows"]:
        s = row[i_school]
        if s:
            roster[s] = roster.get(s, 0) + 1
    bad = [(r[i_row_school], r[i_debaters], roster.get(r[i_row_school], 0))
           for r in schools_rows
           if r[i_debaters] != roster.get(r[i_row_school], 0)]
    if bad:
        raise RuntimeError(
            f"{len(bad)} school rows carry a headcount their own roster does not"
            f" support, e.g. {bad[:5]}. The schools table and the debaters rows"
            " must be keyed on the same school string - see school_key.")


def _se_fit(conn: sqlite3.Connection) -> dict:
    """The split-half curve behind ``elo_se``, so the page can show its working."""
    row = conn.execute(
        "SELECT value, detail FROM data_quality WHERE check_name='elo_se_fit'"
    ).fetchone()
    if not row or not row["value"]:
        return {}
    try:
        points = json.loads(row["detail"]) if row["detail"] else []
    except (TypeError, ValueError):
        points = []
    return {"formula": row["value"], "points": points}


def _table(conn: sqlite3.Connection, sql: str) -> dict:
    cur = conn.execute(sql)
    fields = [d[0] for d in cur.description]
    return {"fields": fields, "rows": [list(r) for r in cur]}


def _ms_bundle(conn: sqlite3.Connection) -> dict:
    """Middle-school pool (roadmap 1.27): a separate rating, a separate scale,
    shipped as its own lazily-loaded file (``bundle-ms.js`` / ``window.MS``,
    see ``site/build_data.js`` and ``site/README.md``) rather than in the main
    boot payload, since almost nobody opens a middle-school list. Populated by
    ``npdl_elo.publish.publish_ms``.

    Tolerates a database published before this existed - an OLDER
    ``npdl.sqlite`` simply has no ``ms_debater_ratings``/``ms_tournaments``
    tables yet, and that is a vintage fact, not a bundle-building error.
    """
    try:
        debaters = _table(conn, """
            SELECT person_id, name, school, elo, peak_elo, rounds, wins,
                   win_pct, first_season, last_season, seasons
            FROM ms_debater_ratings ORDER BY peak_elo DESC, rounds DESC, person_id
        """)
        tournaments = _table(conn, """
            SELECT tourn_id, name, start, season, state, matches, debaters, level
            FROM ms_tournaments ORDER BY start DESC
        """)
    except sqlite3.OperationalError:
        debaters = {"fields": [], "rows": []}
        tournaments = {"fields": [], "rows": []}
    return {"debaters": debaters, "tournaments": tournaments}


def _stats(conn: sqlite3.Connection) -> dict:
    """Aggregates worth browsing: schools, judges and tournaments with more than
    a row count against them."""
    # --- judges: workload, lean, dissent, generosity ---
    judges = {}
    for r in conn.execute("""
        SELECT b.judge_id AS jid, b.judge_name AS name,
               COUNT(*) AS ballots,
               COUNT(DISTINCT m.tourn_id) AS tournaments,
               COUNT(DISTINCT m.event_id) AS events,
               ROUND(AVG(CASE WHEN b.side=1 THEN b.won END),4) AS gov_rate,
               ROUND(AVG(CASE WHEN r.is_elim=1 THEN 1.0 ELSE 0.0 END),4) AS elim_share,
               MIN(t.season) AS first_season, MAX(t.season) AS last_season
        FROM ballots b
        JOIN matches m USING (match_id)
        JOIN rounds r ON r.round_id = m.round_id
        JOIN tournaments t ON t.tourn_id = m.tourn_id
        WHERE b.judge_id IS NOT NULL AND b.judge_name IS NOT NULL
        GROUP BY b.judge_id HAVING ballots >= 4"""):
        judges[r["jid"]] = dict(r)

    # Dissent: on a panel, did this judge vote against the majority?
    dissent = defaultdict(lambda: [0, 0])
    for r in conn.execute("""
        SELECT b.judge_id AS jid, b.won, b.entry_id, m.gov_entry, m.gov_score,
               m.n_ballots
        FROM ballots b JOIN matches m USING (match_id)
        WHERE m.n_ballots > 2 AND b.judge_id IS NOT NULL"""):
        maj_gov = r["gov_score"] > 0.5
        voted_gov = (r["entry_id"] == r["gov_entry"]) == (r["won"] == 1)
        dissent[r["jid"]][1] += 1
        if voted_gov != maj_gov:
            dissent[r["jid"]][0] += 1
    for jid, j in judges.items():
        d = dissent.get(jid)
        j["dissent"] = round(d[0] / d[1], 4) if d and d[1] >= 6 else None
        j["panel_ballots"] = d[1] if d else 0

    # Generosity: mean speaker z awarded, versus the event's own scale.
    harsh = defaultdict(list)
    for r in conn.execute("""
        SELECT b.judge_id AS jid, sp.points, m.event_id
        FROM speaker_points sp JOIN ballots b USING (ballot_id)
        JOIN matches m ON m.match_id = b.match_id
        WHERE b.judge_id IS NOT NULL AND sp.points IS NOT NULL"""):
        harsh[(r["event_id"])].append((r["jid"], r["points"]))
    jz = defaultdict(list)
    for eid, vals in harsh.items():
        pts = [p for _, p in vals]
        if len(pts) < 12:
            continue
        mu = sum(pts) / len(pts)
        sd = (sum((x - mu) ** 2 for x in pts) / len(pts)) ** 0.5
        if sd <= 0:
            continue
        for jid, p in vals:
            jz[jid].append((p - mu) / sd)
    for jid, j in judges.items():
        z = jz.get(jid)
        j["generosity"] = round(sum(z) / len(z), 3) if z and len(z) >= 8 else None

    return {"judges": list(judges.values())}


# Career rounds below which an all-time rank is not printed. The season lists
# already draw the same line at SEASON_RANK_MIN; a career is judged over more.
ALLTIME_RANK_MIN = 30


def _results(conn: sqlite3.Connection,
            optout_ids: frozenset[int] = frozenset()) -> dict[str, list]:
    """Per-tournament results, one row per entry, best finish first.

    The site's tournament panel had nothing but field statistics and a note
    saying results "cannot be reconstructed" from the bundle. They can be read
    straight from matches: a record per entry and the deepest elimination
    round it reached. This is shipped as its own file and loaded when a
    tournament panel first opens, so the boot payload does not grow.

    Row: [label, school, [person_id, ...], wins, losses, elim, division].
    `elim` is the label of the deepest elimination round the entry debated in,
    or "" if it did not break. Byes are not matches, so an entry that advanced
    on a bye shows the round after it.

    `optout_ids`: an entry naming one of them is rebuilt rather than shipped
    as-is. The raw entry label/code is free text and might just BE their
    name ("Jane Doe & Partner"), so it is not safe to reuse for a partner who
    stayed in; the label is rebuilt from resolved, already-scrubbed debater
    names instead (npdl_elo.optout has already turned their own
    `debaters.display_name` into "Withdrawn debater" by the time this runs).
    Their person_id is dropped from the id list either way - "no id".
    """
    people: dict[int, list[int]] = defaultdict(list)
    for eid, pid in conn.execute(
            "SELECT entry_id, person_id FROM entry_debaters ORDER BY person_id"):
        people[eid].append(pid)
    meta = {r[0]: (r[1], r[2], r[3], r[4]) for r in conn.execute(
        "SELECT e.entry_id, e.tourn_id, COALESCE(NULLIF(e.name, ''), e.code, ''),"
        "       COALESCE(e.school, ''), COALESCE(ev.division, ev.name, '')"
        " FROM entries e LEFT JOIN events ev USING (event_id)")}
    rec: dict[int, list] = {}      # entry -> [wins, losses, elim_seq, elim_label]
    for gov, opp, score, is_elim, seq, label in conn.execute(
            "SELECT m.gov_entry, m.opp_entry, m.gov_score, r.is_elim, r.seq, r.label"
            " FROM matches m JOIN rounds r USING (round_id)"
            " WHERE m.gov_entry IS NOT NULL AND m.opp_entry IS NOT NULL"):
        for eid, won in ((gov, score), (opp, 1.0 - (score or 0.0))):
            if eid not in meta:
                continue
            row = rec.setdefault(eid, [0.0, 0.0, -1, ""])
            row[0] += won or 0.0
            row[1] += 1.0 - (won or 0.0)
            if is_elim and (seq or 0) > row[2]:
                row[2], row[3] = seq or 0, label or ""
    name_of: dict[int, str] = {}
    if optout_ids:
        name_of = {r[0]: r[1] for r in conn.execute(
            "SELECT person_id, display_name FROM debaters")}

    out: dict[int, list] = defaultdict(list)
    for eid, (wins, losses, eseq, elabel) in rec.items():
        tid, label, school, division = meta[eid]
        ids = people.get(eid, [])
        if optout_ids and any(pid in optout_ids for pid in ids):
            stayed = [pid for pid in ids if pid not in optout_ids]
            names = [optout.WITHDRAWN_NAME if pid in optout_ids
                     else (name_of.get(pid) or optout.WITHDRAWN_NAME) for pid in ids]
            label = " & ".join(names) if names else optout.WITHDRAWN_NAME
            if not stayed:
                school = ""
            ids = stayed
        out[tid].append([label, school, ids,
                         round(wins, 1), round(losses, 1), elabel, division, eseq])
    results: dict[str, list] = {}
    for tid, rows in out.items():
        rows.sort(key=lambda r: (-r[7], -r[3], r[4], r[0]))
        results[str(tid)] = [r[:7] for r in rows]
    return results


def _champions(conn: sqlite3.Connection) -> dict[int, list]:
    """Champion(s) of every division: the winner of that division's final.

    A division's final is its own deepest elimination round - the max `seq`
    among is_elim rounds for that event. The champion is whichever entry took
    that round's ballot. A final Tabroom records as an exact 0.5 (a panel that
    genuinely tied, or a walkover logged as a split) crowns nobody rather than
    guessing which side actually left with the trophy.
    """
    people: dict[int, list[int]] = defaultdict(list)
    for eid, pid in conn.execute(
            "SELECT entry_id, person_id FROM entry_debaters ORDER BY person_id"):
        people[eid].append(pid)
    meta = {r[0]: (r[1], r[2], r[3], r[4]) for r in conn.execute(
        "SELECT e.entry_id, e.tourn_id, COALESCE(NULLIF(e.name, ''), e.code, ''),"
        "       COALESCE(e.school, ''), COALESCE(ev.division, ev.name, '')"
        " FROM entries e LEFT JOIN events ev USING (event_id)")}
    deepest: dict[int, int] = dict(conn.execute(
        "SELECT event_id, MAX(seq) FROM rounds WHERE is_elim = 1 GROUP BY event_id"))

    out: dict[int, list] = defaultdict(list)
    for event_id, seq, gov, opp, score in conn.execute(
            "SELECT r.event_id, r.seq, m.gov_entry, m.opp_entry, m.gov_score"
            " FROM matches m JOIN rounds r USING (round_id) WHERE r.is_elim = 1"):
        if seq != deepest.get(event_id) or gov is None or opp is None or score is None:
            continue
        if score > 0.5:
            winner = gov
        elif score < 0.5:
            winner = opp
        else:
            continue
        if winner not in meta:
            continue
        tid, label, school, division = meta[winner]
        out[tid].append([division, label, school, people.get(winner, [])])
    for tid in out:
        out[tid].sort(key=lambda r: (r[0], r[1]))
    return out


def _recap(conn: sqlite3.Connection, replay: dict, results: dict[str, list],
           optout_ids: frozenset[int] = frozenset()) -> dict[str, dict]:
    """Per-tournament recap (roadmap 2.2), computed once at publish time.

    Reads replay's own per-round history and predictions rather than
    recomputing anything: `gains`/`losses` are what each debater's rating did
    across that tournament's rounds (replay's REPLAY_DELTA, summed); `upsets`
    are the engine's own pre-match forecasts (replay['preds'], the genuine
    out-of-sample Pred list run_elo always produces) scored by how unlikely
    the side that actually won was; `debuts` reads the same per-round history
    for whichever tournament is a debater's very first, chronologically;
    `schools_elim` and `champions` come straight from match results.
    """
    gains: dict[int, dict[int, float]] = defaultdict(lambda: defaultdict(float))
    debuts: dict[int, list] = defaultdict(list)
    for pid, rows in replay["history"].items():
        if not rows:
            continue
        for r in rows:
            gains[r[0]][pid] += r[REPLAY_DELTA]
        debut_tid = rows[0][0]
        wins = losses = 0.0
        for r in rows:
            if r[0] != debut_tid:
                break
            wins += r[6]
            losses += 1.0 - r[6]
        if wins > losses:
            debuts[debut_tid].append([pid, round(wins, 2), round(losses, 2)])
    for tid in debuts:
        debuts[tid].sort(key=lambda r: (-r[1], r[0]))

    # Biggest upset: the lowest pre-match probability assigned to the side
    # that actually won. `expected` is P(government), so a government win
    # scores its own forecast and an opposition win scores the complement.
    # A round the panel split exactly even (actual == 0.5) crowned nobody, so
    # it cannot be anyone's upset.
    upsets: dict[int, list] = defaultdict(list)
    for p in replay["preds"]:
        m = p.match
        if p.actual > 0.5:
            prob, winners, losers = p.expected, m.gov, m.opp
        elif p.actual < 0.5:
            prob, winners, losers = 1.0 - p.expected, m.opp, m.gov
        else:
            continue
        upsets[m.tourn_id].append([round(prob, 4), m.match_id, m.date[:10],
                                   list(winners), list(losers), int(m.is_elim)])
    for tid in upsets:
        upsets[tid].sort(key=lambda r: (r[0], r[1]))

    schools_elim: dict[int, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    for tid_s, rows in results.items():
        for _label, school, _pids, _wins, _losses, elim, _division in rows:
            if elim:
                schools_elim[int(tid_s)][school or ""] += 1

    champions = _champions(conn)

    all_tids = (set(gains) | set(upsets) | set(debuts) | set(schools_elim)
               | set(champions))
    out: dict[str, dict] = {}
    for tid in sorted(all_tids):
        g_items = list(gains.get(tid, {}).items())
        rec_gains = sorted(g_items, key=lambda kv: (-kv[1], kv[0]))[:5]
        rec_losses = sorted(g_items, key=lambda kv: (kv[1], kv[0]))[:5]
        sch = sorted(schools_elim.get(tid, {}).items(), key=lambda kv: (-kv[1], kv[0]))
        out[str(tid)] = {
            "gains": [[pid, round(d, 1)] for pid, d in rec_gains],
            "losses": [[pid, round(d, 1)] for pid, d in rec_losses],
            "upsets": upsets.get(tid, [])[:5],
            "debuts": debuts.get(tid, []),
            "schools_elim": [[school, n] for school, n in sch],
            "champions": champions.get(tid, []),
        }
    if optout_ids:
        name_of = {r[0]: r[1] for r in conn.execute(
            "SELECT person_id, display_name FROM debaters")}
        # An opted-out debater is absent from every published list, and the
        # recap is a published list: their gains, debuts and upset rows go,
        # and a champion or upset row that names them alongside a partner
        # keeps the partner only. See npdl_elo/optout.py.
        def keep(pid):
            return pid not in optout_ids
        for rec in out.values():
            rec["gains"] = [r for r in rec["gains"] if keep(r[0])]
            rec["losses"] = [r for r in rec["losses"] if keep(r[0])]
            rec["debuts"] = [r for r in rec["debuts"] if keep(r[0])]
            rec["upsets"] = [[r[0], r[1], r[2], [p for p in r[3] if keep(p)],
                              [p for p in r[4] if keep(p)], r[5]] for r in rec["upsets"]]
            champs = []
            for division, label, school, pids in rec["champions"]:
                if any(not keep(p) for p in pids):
                    stayed = [p for p in pids if keep(p)]
                    label = " & ".join(optout.WITHDRAWN_NAME if not keep(p)
                                       else (name_of.get(p) or optout.WITHDRAWN_NAME)
                                       for p in pids) or optout.WITHDRAWN_NAME
                    pids, school = stayed, (school if stayed else "")
                champs.append([division, label, school, pids])
            rec["champions"] = champs
    return out
# Roadmap 2.4. Materialised by npdl_elo.judges.build_judge_profiles during
# publish; this just reads the table back out and unpacks the two TEXT columns
# (seasons, schools_top5) that SQLite has no array type for.
JUDGE_PROFILE_FIELDS = [
    "judge_id", "name", "rounds", "seasons", "schools_top5",
    "gov_actual", "gov_expected", "gov_lean", "panel_n", "panel_agreement",
    "speaks_scale", "speaks_mean", "speaks_sd", "speaks_generosity",
    "speaks_n", "elim_share",
]


def _judge_profiles(conn: sqlite3.Connection) -> dict:
    """Every named judge with 1+ ballot. Below judges.MIN_ROUNDS rounds, every
    field but judge_id/name/rounds/seasons is null - see npdl_elo/judges.py."""
    rows = []
    for r in conn.execute("SELECT * FROM judge_profiles ORDER BY judge_id"):
        seasons = [int(s) for s in r["seasons"].split(",") if s] if r["seasons"] else []
        schools = json.loads(r["schools_top5"]) if r["schools_top5"] else []
        rows.append([r["judge_id"], r["name"], r["rounds"], seasons, schools,
                     r["gov_actual"], r["gov_expected"], r["gov_lean"],
                     r["panel_n"], r["panel_agreement"], r["speaks_scale"],
                     r["speaks_mean"], r["speaks_sd"], r["speaks_generosity"],
                     r["speaks_n"], r["elim_share"]])
    return {"fields": JUDGE_PROFILE_FIELDS, "rows": rows}


# Roadmap 2.17's per-tournament half: judge-adjusted speaker awards, one entry
# per tournament-event, best adjusted average first. Materialised by
# npdl_elo.speaks.tournament_awards during publish; loaded lazily, keyed by
# tourn_id, exactly like `results` above.
def _speaks_awards(conn: sqlite3.Connection) -> dict[str, list]:
    out: dict[str, list] = defaultdict(list)
    for r in conn.execute(
            "SELECT * FROM tournament_speaks_awards ORDER BY tourn_id, event_id, rank"):
        out[str(r["tourn_id"])].append([
            r["event_id"], r["division"], r["rank"], r["person_id"], r["name"],
            r["school"], r["adjusted_points"], r["raw_points"], r["ballots"]])
    return dict(out)


# Roadmap 2.6. One row per DISTINCT motion text - "normalise obvious
# duplicates" - gov win rate pooled across every recorded occurrence,
# alongside the rating-expected rate for the occurrences that could be
# matched to a tournament and both entries. See npdl_elo/motions.py's
# docstring for why this is not, and cannot be, sourced from Tabroom.
def _motions(conn: sqlite3.Connection) -> dict:
    groups: dict[str, list] = defaultdict(list)
    for r in conn.execute(
            "SELECT * FROM motions ORDER BY season, round_raw, motion_id"):
        groups[r["text"]].append(r)

    fields = ["motion_id", "text", "date", "tourn_id", "round", "n",
              "gov_wins", "expected_gov", "categories"]
    rows = []
    for text, items in groups.items():
        first = items[0]
        gov_ballots = sum(r["gov_ballots"] for r in items if r["gov_ballots"] is not None)
        opp_ballots = sum(r["opp_ballots"] for r in items if r["opp_ballots"] is not None)
        n = gov_ballots + opp_ballots
        # The expected rate is weighted by each occurrence's own ballot count,
        # so a 5-ballot elim round does not count the same as a 1-ballot prelim.
        exp = [(r["expected_gov"], (r["gov_ballots"] or 0.0) + (r["opp_ballots"] or 0.0))
               for r in items if r["expected_gov"] is not None]
        exp_n = sum(w for _, w in exp)
        expected_gov = round(sum(v * w for v, w in exp) / exp_n, 4) if exp_n else None
        rows.append([first["motion_id"], text, first["date"], first["tourn_id"],
                     first["round_raw"], n, gov_ballots, expected_gov,
                     json.loads(first["categories"]) if first["categories"] else []])
    rows.sort(key=lambda r: r[1])
    return {"fields": fields, "rows": rows}


def _predictor_params() -> dict:
    """`{"predictor": ...}` for the params block, or nothing if none is fitted.

    The prediction model ships beside the Elo rather than instead of it: the
    rating is still what the leaderboards rank on, and this is what the
    head-to-head, scouting and simulator screens forecast with. It is absent
    until `tools/fit_predictor.py --final` has been run, and the site is
    expected to fall back to the plain Elo expectation when it is, so a missing
    file is not an error here.

    Also carries the conformal set and calibration band when they exist, so a
    forecast and its uncertainty travel together and cannot be served from two
    different fits.
    """
    out: dict = {}
    model = config.DATA / "predictor.json"
    if not model.exists():
        return out
    payload = json.loads(model.read_text())
    bands = config.DATA / "predictor_conformal.json"
    if bands.exists():
        payload = {**payload, "conformal": json.loads(bands.read_text())}
    out["predictor"] = payload
    return out
NPDL_POINTS_FIELDS = ["season", "person_a", "person_b", "school", "total", "rank", "breakdown"]


def _npdl_points_bundle(conn: sqlite3.Connection) -> tuple[dict, dict[int, int]]:
    """`npdl_season_points` (XXI.7 team season totals), shipped as its own
    lazy file, plus the current season's individual rank per debater
    (XXI.8.A) - cheap enough to fold into the main `debaters` table, since it
    is one query keyed on person_id rather than a second dataset.

    Returns ``(season_points_table, npdl_rank_by_person)``, both empty if
    `python -m npdl_elo points` (roadmap 2.11) has not been run against this
    database yet - the tables then simply do not exist.

    `npdl_rank` is gated behind `npdl_points_db.VERIFIED_AGAINST_NPDL_SHEETS`:
    as of the 2026-09-17 reconciliation pass this engine's team totals match
    the NPDL's own team-season sheet on far fewer than 85% of teams (see that
    constant's comment for the numbers), so no individual rank is shipped
    into the debaters table until that bar is met - a wrong number quietly
    sitting on a debater's profile is worse than an absent one. The season
    totals table itself still ships (unverified, and shown as such - see
    `"npdl_points_verified"` in the bundle) since it is useful for auditing
    even before it is trustworthy enough to rank people by.
    """
    empty = {"fields": NPDL_POINTS_FIELDS, "rows": []}
    if not conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name='npdl_season_points'"
    ).fetchone():
        return empty, {}

    rows = [
        [r["season"], r["person_a"], r["person_b"], r["school"], r["total"],
         r["rank"], json.loads(r["breakdown"] or "[]")]
        for r in conn.execute(
            "SELECT season, person_a, person_b, school, total, rank, breakdown"
            " FROM npdl_season_points ORDER BY season DESC, rank")
    ]
    table = {"fields": NPDL_POINTS_FIELDS, "rows": rows}

    if not npdl_points_db.VERIFIED_AGAINST_NPDL_SHEETS:
        return table, {}
    if not conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name='npdl_points'"
    ).fetchone():
        return table, {}
    current = conn.execute(
        "SELECT MAX(season) FROM npdl_points WHERE eligible=1").fetchone()[0]
    if current is None:
        return table, {}

    # XXI.8.A: a debater's individual rank is the hypothetical TEAM rank they
    # would have gotten with the same partner all season. Approximated here
    # from their actual per-tournament points with whatever partner they
    # actually had that tournament - the same season_total/rank_by_score
    # formula XXI.7 uses for teams, over a per-person total instead.
    per_person: dict[int, list[float]] = defaultdict(list)
    for r in conn.execute(
        "SELECT person_a, person_b, points FROM npdl_points"
        " WHERE season=? AND eligible=1", (current,)
    ):
        for pid in (r["person_a"], r["person_b"]):
            if pid is not None:
                per_person[pid].append(r["points"])
    totals = {pid: npdl_pts.season_total(vals) for pid, vals in per_person.items()}
    return table, npdl_pts.rank_by_score(totals)


def build(conn: sqlite3.Connection, params: EloParams, min_rounds: int = 1) -> dict:
    # Resolved again here rather than trusted from publish() - the debaters
    # SELECT below already excludes them (publish.publish stopped inserting
    # their debater_ratings row), and this module needs the id set again for
    # the two places that do NOT come from debater_ratings: `history`'s own
    # keys and `_results`'s per-entry id lists. See npdl_elo/optout.py.
    optout_ids = frozenset(optout.resolve(conn))

    debaters = _table(conn, f"""
        SELECT r.person_id, r.name, r.school, r.elo, r.peak_elo, r.glicko2,
               r.glicko2_rd, r.rounds, r.wins, r.win_pct, r.first_season,
               r.last_season, r.seasons, r.divisions, r.name_certain,
               s.z_adj_mean, s.avg, s.ballots,
               r.sos, r.elo_se, r.elo_rel, r.prelim_w, r.prelim_l,
               r.elim_w, r.elim_l, r.best_break, s.avg_n, s.z_n,
               r.rank_stat, r.pair_locked, s.adjusted_mean AS speaks_adj
        -- `elo_lcb` is NOT shipped. It is elo - C/sqrt(rounds), and the C/sqrt(n)
        -- shape does not describe the measured error at all: R^2 against the
        -- split-half curve is -5.1 on the current engine (-27 on the previous
        -- one), i.e. worse than a horizontal line. It stays in the database as a
        -- record of the attempt. Use `elo - elo_se` for anything
        -- uncertainty-shaped; that bound follows the measurement.
        -- peak_posterior, peak_lcb and drift_band remain unshipped: the batch
        -- RANK model was built, measured and rejected on inspection.
        --
        -- rank_stat is still shipped, but it no longer decides anything: see the
        -- ORDER BY below. It stays because the Elo column carries its own error
        -- and a conservative floor is worth having available.
        FROM debater_ratings r
        LEFT JOIN debater_speaks s USING (person_id)
        WHERE r.rounds >= {int(min_rounds)}
          -- A career spent entirely in novice or JV is a different competition,
          -- so it is not listed. COALESCE keeps a database written before the
          -- column existed working rather than silently emptying the table.
          AND COALESCE(r.open_div, 1) = 1
        -- ORDERED ON PEAK, which is what every other surface in this project
        -- orders on - report.leaderboard says so in as many words, and its
        -- reason is Steven Herman, who peaked at 2255 and now sits at 1832: a
        -- current rating decays with inactivity, so ordering by it ranks a
        -- graduated debater below their own record.
        --
        -- This used to order on rank_stat (glicko2 - 3*rd), and the two are not
        -- close. Only 2 of the top 10 were the same people, 37 of the top 100,
        -- and the site called Sharon Yuan the best all-time while every report
        -- called it Herman - whose rank_stat is 1366 because he stopped
        -- competing and his Glicko RD grew. A site whose #1 disagrees with the
        -- project's own reports is not a ranking, it is a second opinion nobody
        -- asked for.
        --
        -- The rank a reader sees now descends with a column they can read.
        -- Tie-broken, because peak has enormous ties - 16,762 debaters share
        -- an exact peak with someone and the largest group is 6,024, most of
        -- them sitting on the base rating. Without a tiebreaker their order is
        -- whatever the query plan happened to produce, so a rank could move by
        -- thousands between two publishes of identical data. More rounds ranks
        -- higher among equals, and person_id settles the rest so the output is
        -- reproducible.
        ORDER BY r.peak_elo DESC, r.rounds DESC, r.person_id""")

    # Ranks and percentiles are computed once here rather than in the client,
    # so every surface agrees on them.
    #
    # Not everybody gets a number. A thin record still has a rating and is
    # still listed, but a peak over 12 rounds is a different measurement from
    # a peak over 200, and numbering them on one ladder put a 7-round career
    # at #89 all-time and 34 careers under 50 rounds in the top 100. The NPDL's
    # own lists agree with peak order for 32 of the top 100 and with the site's
    # conservative statistic for 51; the gap is those short hot streaks. Below
    # ALLTIME_RANK_MIN rounds a row is provisional: shown, sorted after the
    # numbered rows, rank null. A peak still at the base rating is unnumbered
    # too - 5,936 of them tied there, and ordering them by round count was a
    # ranking of attendance.
    #
    # Ties share a rank (1, 2, 2, 4), on the peak as displayed to one decimal,
    # and carry tie=1 so the table can say so instead of inventing an order.
    i_rounds_r, i_peak_r = (debaters["fields"].index("rounds"),
                            debaters["fields"].index("peak_elo"))
    def _numbered(row) -> bool:
        return ((row[i_rounds_r] or 0) >= ALLTIME_RANK_MIN
                and (row[i_peak_r] or BASE_RATING) > BASE_RATING + 1e-9)
    numbered = [row for row in debaters["rows"] if _numbered(row)]
    provisional = [row for row in debaters["rows"] if not _numbered(row)]
    debaters["rows"] = numbered + provisional
    total = len(numbered)
    debaters["fields"] += ["rank", "percentile", "provisional", "tie"]
    tie_groups: dict[float, int] = {}
    for row in numbered:
        key = round(row[i_peak_r], 1)
        tie_groups[key] = tie_groups.get(key, 0) + 1
    rank = 0
    for n, row in enumerate(numbered, 1):
        key = round(row[i_peak_r], 1)
        if n == 1 or key != round(numbered[n - 2][i_peak_r], 1):
            rank = n
        row += [rank, round(100 * (1 - (rank - 1) / total), 1), 0,
                1 if tie_groups[key] > 1 else 0]
    for row in provisional:
        row += [None, None, 1, 0]

    replay = enrich.replay(conn, params)
    _check_replay_contract(replay)
    titles = enrich.assign_titles(conn)
    canon = enrich.canonical_schools(conn)
    stats = _stats(conn)

    # Canonical school and region per debater, from the NPDL directory.
    raw_school = {r["person_id"]: r["school"] for r in conn.execute(
        "SELECT person_id, school FROM debaters WHERE school IS NOT NULL")}
    school_of, region_of = {}, {}
    for pid, raw in raw_school.items():
        rec = canon.get(raw)
        school_of[pid] = rec["short"] if rec else raw
        region_of[pid] = rec["region"] if rec else ""

    # The school a debater is FILED UNDER, which has to be the same string the
    # schools table is keyed on or the two halves of a school panel contradict
    # each other. The panel's header count comes from the schools row; the
    # roster below it is the debaters rows whose `school` equals that row's key.
    # This module used to key the schools table on `school_of` - the NPDL
    # directory's canonicalisation - while shipping `debater_ratings.school` as
    # `school`, so the two agreed only where the directory happened to be the
    # identity. 171 of 1,156 school panels printed a header that disagreed with
    # the list directly beneath it, and 13 printed a non-zero count over an
    # entirely empty body: every one of CCA's 70 people carries "Canyon Crest",
    # so nobody matched the row keyed "CCA".
    #
    # `debater_ratings.school` is the right side of that to keep. It is what
    # publish._collapse_school_variants now produces - the league's short name,
    # falling back to the most common spelling where that is a bare acronym -
    # so it is already canonical, and it is what the page prints in the table.
    # The directory survives as `school_c` and as the region.
    rated_school = {r["person_id"]: (r["school"] or "").strip()
                    for r in conn.execute(
                        "SELECT person_id, school FROM debater_ratings")}
    school_key = {pid: (rated_school.get(pid) or school_of.get(pid) or "")
                  for pid in set(rated_school) | set(school_of)}

    byname_elo = {row[debaters["fields"].index("person_id")]:
                  row[debaters["fields"].index("elo")] for row in debaters["rows"]}
    i_pid = debaters["fields"].index("person_id")
    i_rounds0 = debaters["fields"].index("rounds")

    # `perf` and `sos` both come from replay, which now derives them from the
    # engine's own state: perf is solved against published opponent ratings and
    # sos is the causal accumulator - the mean rating each opponent CARRIED INTO
    # the round, not what they finished their careers on. This module used to
    # recompute both to work around replay having its own arithmetic; it no
    # longer does, so there is one copy of each.
    #
    # gov/opp records, for scouting: "how do they do on Government" is a real
    # question a coach asks before a round, and prelim_w/elim_w already split
    # the same total the other way (by round type, not by side). Read straight
    # off replay's own per-round history so there is no second copy of the
    # side arithmetic - `history[pid]` row 5 is the side this debater sat on
    # that round ("G"/"O") and row 6 is their side's ballot share.
    # Development curves (roadmap 2.5) need each career's full rating
    # trajectory, grouped by debut season, and debut season falls out of the
    # same pass - a debater's first row in replay's (chronological) history is
    # their debut. Built alongside side_record so replay's history is walked
    # once for all three, rather than three times.
    side_record: dict[int, list[float]] = {}
    traj_by_season: dict[int, list[list[float]]] = defaultdict(list)
    debut_season: dict[int, int] = {}
    for pid, rows in replay["history"].items():
        gw = gl = ow = ol = 0.0
        traj = []
        for r in rows:
            if r[5] == "G":
                gw += r[6]
                gl += 1.0 - r[6]
            else:
                ow += r[6]
                ol += 1.0 - r[6]
            traj.append(round(r[REPLAY_BEFORE] + r[REPLAY_DELTA], 1))
        side_record[pid] = [round(gw, 2), round(gl, 2), round(ow, 2), round(ol, 2)]
        if rows:
            s = rows[0][REPLAY_SEASON]
            debut_season[pid] = s
            traj_by_season[s].append(traj)
    curves = curves_mod.build_curves(traj_by_season)

    i_elo_now = debaters["fields"].index("elo")
    debaters["fields"] += ["title", "region", "school_c", "milestone", "perf",
                           "form", "gov_w", "gov_l", "opp_w", "opp_l",
                           "curve_pct"]
    for row in debaters["rows"]:
        pid = row[i_pid]
        sr = side_record.get(pid, [0.0, 0.0, 0.0, 0.0])
        row += [titles.get(pid), region_of.get(pid, ""), school_of.get(pid, ""),
                enrich.milestone(row[i_rounds0] or 0),
                replay["perf"].get(pid), replay["form"].get(pid), *sr,
                curves_mod.debater_percentile(
                    row[i_elo_now], row[i_rounds0] or 0, debut_season.get(pid), curves)]

    # npdl_rank: current-season individual rank (XXI.8.A), see
    # _npdl_points_bundle. None for anyone with no eligible NPDL points result
    # this season - most debaters, since this is a parli-only, NPDL-specific
    # number, not a rating.
    npdl_points_table, npdl_rank = _npdl_points_bundle(conn)
    debaters["fields"] += ["npdl_rank"]
    for row in debaters["rows"]:
        row.append(npdl_rank.get(row[i_pid]))

    # Tournaments, indexed so round history can reference them by position.
    tourns = _table(conn, """
        SELECT tourn_id, name, season, date, state, events, matches, debaters
        FROM v_tournaments ORDER BY date DESC""")
    t_index = {r[0]: i for i, r in enumerate(tourns["rows"])}

    # Field strength counts each debater ONCE, at the rating they arrived with.
    # Averaging over every round instead over-weights whoever broke deepest -
    # precisely the strongest entries - so a tournament with a long elimination
    # bracket read as a stronger field than it actually was.
    field: dict[int, dict[int, float]] = defaultdict(dict)
    for pid, rows in replay["history"].items():
        for r in rows:                      # chronological, so the first row at
            if pid not in field[r[0]]:      # a tournament is their arrival
                field[r[0]][pid] = r[REPLAY_BEFORE]
    tourns["fields"] += ["field_elo", "field_top", "no_roster", "partial"]
    # Two honesty flags for the tournament table. `no_roster`: Tabroom's dump
    # names no student for any entry (older league days, every CHSSA State),
    # so the results are real but nobody is rated from them, and a row
    # reading "0 debaters" without saying why looked like the tournament had
    # none. `partial`: fewer matches than three quarters of the entry count
    # means the ballots were mostly never published at source - Stanford 2016
    # has 2 matches from 175 entries - so the field figures are not the field.
    n_entries = dict(conn.execute(
        "SELECT tourn_id, COUNT(*) FROM entries GROUP BY tourn_id"))
    i_matches_t = tourns["fields"].index("matches")
    i_debaters_t = tourns["fields"].index("debaters")
    for row in tourns["rows"]:
        v = sorted(field.get(row[0], {}).values(), reverse=True)
        ents = n_entries.get(row[0], 0)
        row += [round(sum(v) / len(v)) if v else None,
                round(sum(v[:16]) / min(len(v), 16)) if v else None,
                1 if (row[i_debaters_t] or 0) == 0 else 0,
                1 if ents and (row[i_matches_t] or 0) < 0.75 * ents else 0]

    # Round-by-round history, compact: tournament index rather than id, and
    # ratings rounded, because this is the largest single thing we ship.
    # Only judges with their own page are worth naming on a round, and a
    # rating is displayed to the nearest point anyway.
    # The ratings here are the engine's own: enrich.replay now asks run_elo for
    # its per-round record rather than keeping a second copy of the arithmetic,
    # so a debater's last round lands on their published rating by construction
    # and this module does not need to recompute anything to check it.
    judge_ids = {j["jid"] for j in stats["judges"]}
    history = {}
    for pid, rows in replay["history"].items():
        if pid in optout_ids:
            # Their own key is dropped - this is what "removed from history"
            # means. The numeric id can still appear INSIDE an opponent's own
            # rows (as one of the opponent ids in position 5) because that
            # opponent's history is real and this module does not rewrite
            # someone else's record to hide who they played. See
            # npdl_elo/optout.py.
            continue
        history[pid] = [[t_index.get(r[0], -1), r[3], r[4],
                         0 if r[5] == "G" else 1, r[6], r[8],
                         round(r[REPLAY_BEFORE]), r[REPLAY_DELTA], r[11],
                         [j for j in r[12] if j in judge_ids], r[13]]
                        for r in rows]


    # Partnerships rated in their own right, not as a mean of their members.
    pr = enrich.partnership_ratings(conn, params, record_history=True)
    team_meta = {}
    for r in conn.execute(
        "SELECT person_a, person_b, team, school, rounds, wins, win_pct, seasons"
        " FROM partnerships"):
        team_meta[(r["person_a"], r["person_b"])] = dict(r)
    team_rows = {"fields": ["person_a", "person_b", "team", "school", "team_elo",
                            "pair_elo", "pair_peak", "rounds", "wins", "win_pct",
                            "seasons", "synergy"],
                 "rows": []}
    for pair, elo in pr["rating"].items():
        if pr["games"].get(pair, 0) < 2 or len(pair) != 2:
            continue
        meta = team_meta.get(pair)
        a, b = byname_elo.get(pair[0]), byname_elo.get(pair[1])
        mean = (a + b) / 2 if a is not None and b is not None else None
        games = pr["games"][pair]
        wins = pr["wins"].get(pair, 0.0)
        team_elo = round(mean) if mean is not None else None
        pair_elo = round(elo)
        team_rows["rows"].append([
            pair[0], pair[1],
            meta["team"] if meta else None, meta["school"] if meta else None,
            team_elo, pair_elo, round(pr["peak"].get(pair, elo)),
            # Two decimals on wins, because win_pct is computed from the
            # unrounded sum: at one decimal, 1,312 partnerships published a
            # wins/rounds that did not reproduce the win_pct beside it.
            games, round(wins, 2), round(100 * wins / games, 1),
            meta["seasons"] if meta else None,
            # The difference of the two numbers shown, not a separately rounded
            # one - otherwise synergy is occasionally a point off the subtraction
            # a reader can do in their head.
            pair_elo - team_elo if team_elo is not None else None,
        ])
    team_rows["rows"].sort(key=lambda r: -r[5])

    # Schools, aggregated on the canonical name.
    sch = defaultdict(lambda: {"debaters": 0, "rounds": 0, "wins": 0.0,
                               "elos": [], "titled": 0, "region": "", "best": None})
    i_elo = debaters["fields"].index("elo")
    i_rounds = debaters["fields"].index("rounds")
    i_wins = debaters["fields"].index("wins")
    i_name = debaters["fields"].index("name")
    i_peak = debaters["fields"].index("peak_elo")
    for row in debaters["rows"]:
        name = school_key.get(row[i_pid])
        if not name:
            continue
        e = sch[name]
        e["debaters"] += 1
        e["rounds"] += row[i_rounds] or 0
        e["wins"] += row[i_wins] or 0
        e["region"] = e["region"] or region_of.get(row[i_pid], "")
        if row[i_rounds] and row[i_rounds] >= 10:
            e["elos"].append(row[i_elo])
        if titles.get(row[i_pid]):
            e["titled"] += 1
        if not e["best"] or row[i_peak] > e["best"][1]:
            e["best"] = [row[i_name].split(" (")[0], row[i_peak], row[i_pid]]
    schools_rows = []
    for name, e in sch.items():
        el = sorted(e["elos"], reverse=True)
        schools_rows.append([
            name, e["region"], e["debaters"], e["rounds"],
            round(100 * e["wins"] / e["rounds"], 1) if e["rounds"] else None,
            round(sum(el) / len(el)) if el else None,
            round(sum(el[:5]) / min(len(el), 5)) if el else None,
            # Rounded like the two averages beside it. Left raw, a school whose
            # only rated debater sits on 1599.6 published a best_elo BELOW its
            # own avg_elo of 1600, which reads as a broken table.
            round(el[0]) if el else None, e["titled"],
            e["best"][0] if e["best"] else None,
            e["best"][2] if e["best"] else None,
        ])
    # Row layout above: [school, region, debaters, ...]; the debaters table's
    # own `school` is what the page filters the roster on.
    _check_school_contract(debaters, schools_rows,
                           i_debaters=2, i_row_school=0,
                           i_school=debaters["fields"].index("school"))

    # School trajectory: how many debaters and how strong, season by season.
    # Extended for the school program view (roadmap 2.9): [season, count,
    # meanElo] stays exactly as it was - index.dc.html's "Entries by season"
    # chart reads those three positions and nothing here may move them - with
    # five more fields APPENDED rather than a new table, per site/README.md's
    # "school_series" documentation.
    #
    # Every figure below is attributed to a person's overall canonical school
    # (`school_key`, the same map the three original fields already use), not
    # to season_ratings' own `school` column, which is only a snapshot of
    # where they were entered THAT season and can differ from their overall
    # school on a mid-career transfer. One convention throughout, so a
    # school's season-by-season numbers cannot disagree with each other over
    # who counts as "theirs".
    sseries = defaultdict(lambda: defaultdict(lambda: [0, 0.0, 0.0, 0, 0]))
    #                                          count, eloSum, maxElo, rounds, elimApps
    for r in conn.execute(
        "SELECT sr.season, sr.person_id, sr.elo, sr.rounds FROM season_ratings sr"
        " WHERE sr.rounds >= 3"):
        name = school_key.get(r["person_id"])
        if name:
            e = sseries[name][r["season"]]
            e[0] += 1
            e[1] += r["elo"]
            e[2] = max(e[2], r["elo"])
            e[3] += r["rounds"] or 0

    # Elimination-round appearances: not carried by season_ratings, so
    # counted fresh from the raw rounds. One appearance per elim MATCH a
    # person's entry was in, same unit "rounds" above already uses.
    entry_people: dict[int, list[int]] = defaultdict(list)
    for eid, pid in conn.execute("SELECT entry_id, person_id FROM entry_debaters"):
        entry_people[eid].append(pid)
    elim_counts: Counter = Counter()
    for gov, opp, season in conn.execute(
            "SELECT m.gov_entry, m.opp_entry, t.season FROM matches m"
            " JOIN rounds r USING (round_id) JOIN tournaments t USING (tourn_id)"
            " WHERE r.is_elim = 1"):
        for eid in (gov, opp):
            for pid in entry_people.get(eid, ()):
                elim_counts[(pid, season)] += 1
    for (pid, season), n in elim_counts.items():
        name = school_key.get(pid)
        if name and season in sseries.get(name, {}):
            sseries[name][season][4] += n

    # Novice retention and conversion: of a school's novices this season, how
    # many are still rated (any division) for the SAME school next season
    # ("retained"), and how many of those specifically reach the open
    # division ("converted"). A novice who transfers schools and reaches
    # varsity elsewhere counts toward neither - this is a measure of THIS
    # programme's own pipeline, not of the debater's career.
    sr_rows = list(conn.execute(
        "SELECT season, person_id, divisions FROM season_ratings WHERE rounds >= 3"))
    divs_by_person_season = {
        (r["person_id"], r["season"]): set((r["divisions"] or "").split(","))
        for r in sr_rows}
    novice_ids: dict[tuple, list] = defaultdict(list)
    for r in sr_rows:
        name = school_key.get(r["person_id"])
        if name and "novice" in divs_by_person_season[(r["person_id"], r["season"])]:
            novice_ids[(name, r["season"])].append(r["person_id"])
    retained_count: dict[tuple, int] = {}
    converted_count: dict[tuple, int] = {}
    for (name, season), pids in novice_ids.items():
        retained = converted = 0
        for pid in pids:
            nxt = divs_by_person_season.get((pid, season + 1))
            if nxt is not None and school_key.get(pid) == name:
                retained += 1
                if "open" in nxt:
                    converted += 1
        retained_count[(name, season)] = retained
        converted_count[(name, season)] = converted

    # Best team per school per season: the strongest partnership active that
    # season whose two members share a canonical school. `team_elo` is the
    # partnership's ALL-TIME rating - no per-season snapshot of a team's
    # rating is materialised anywhere in the engine - so this answers "the
    # best team this programme has fielded, among the teams active this
    # season", not "how good that team was AT that point in the season".
    # Reported as that, deliberately, rather than offered as more precise
    # than it is.
    best_team: dict[tuple, tuple] = {}
    for row in conn.execute(
            "SELECT person_a, person_b, team, team_elo, seasons FROM partnerships"):
        name_a, name_b = school_key.get(row["person_a"]), school_key.get(row["person_b"])
        if not name_a or name_a != name_b:
            continue
        for season in (int(s) for s in row["seasons"].replace(",", " ").split()
                      if s.strip().isdigit()):
            cur = best_team.get((name_a, season))
            if cur is None or row["team_elo"] > cur[1]:
                best_team[(name_a, season)] = (row["team"], row["team_elo"])

    school_series = {}
    for name, seasons in sseries.items():
        rows = []
        for season, (count, elo_sum, max_elo, rounds, elim_apps) in seasons.items():
            bt_name, bt_elo = best_team.get((name, season), ("", None))
            rows.append([
                season, count, round(elo_sum / count) if count else 0,
                rounds, round(max_elo) if max_elo else None, elim_apps,
                len(novice_ids.get((name, season), ())),
                retained_count.get((name, season), 0),
                converted_count.get((name, season), 0),
                bt_name, bt_elo,
            ])
        school_series[name] = sorted(rows)

    # Speaker points a judge awards, binned, for a histogram.
    jhist = defaultdict(lambda: [0] * 12)
    for r in conn.execute(
        "SELECT b.judge_id AS jid, sp.points FROM speaker_points sp"
        " JOIN ballots b USING (ballot_id)"
        " WHERE b.judge_id IS NOT NULL AND sp.points BETWEEN 15 AND 30.5"):
        idx = min(11, max(0, int((r["points"] - 24) * 2) + 4))
        jhist[r["jid"]][idx] += 1

    results_rows = _results(conn, optout_ids)

    # Rising-team tracker (roadmap 2.14). Both trajectories already exist as a
    # side effect of work this function does anyway - replay's per-round
    # history for debaters, partnership_ratings' for teams - so this reads
    # them rather than replaying anything a third time.
    all_seasons = [r[0] for r in conn.execute(
        "SELECT DISTINCT season FROM tournaments ORDER BY season DESC")]
    mover_seasons = all_seasons[:2]     # current season and the previous one
    deb_traj = {pid: [(r[REPLAY_DATE], r[REPLAY_SEASON], r[REPLAY_DELTA])
                      for r in rows]
               for pid, rows in replay["history"].items()}
    movers = movers_mod.build_movers(deb_traj, pr.get("history", {}), mover_seasons)

    fmt = db_meta(conn, "format") or config.FORMAT
    meta = config.format_meta(fmt)
    return {
        # What this bundle is. A client renders the same tables for all four
        # formats but must not call an LD debater's side "Gov", and must not
        # offer a partnership view for a one-person format. The database stores
        # sides as gov/opp throughout; these are the labels to show instead.
        "format": {
            "key": fmt,
            "label": meta["label"],
            "team_size": meta["team_size"],
            "sides": list(meta["sides"]),
            "side_abbr": list(meta["side_abbr"]),
        },
        "school_series": school_series,
        "ms": _ms_bundle(conn),
        "judge_hist": {str(k): v for k, v in jhist.items() if sum(v) >= 10},
        "params": {**{k: getattr(params, k) for k in params.__dataclass_fields__},
                   **_predictor_params()},
        "titles": [["ATGM", "All-Time Grandmaster"]] +
                  [[c, l] for c, l, _ in enrich.TITLES],
        "milestones": [[c, f"{n} rounds"] for n, c in enrich.MILESTONES],
        "notes": enrich.RATING_NOTES,
        "elo_se_fit": _se_fit(conn),
        "counts": {
            "debaters": len(debaters["rows"]),
            "tournaments": conn.execute("SELECT COUNT(*) FROM tournaments").fetchone()[0],
            "matches": conn.execute("SELECT COUNT(*) FROM matches").fetchone()[0],
            # Matches with a roster on both sides - the ones every rating,
            # record and round count on the site is actually built from. The
            # rest are byes and rounds Tabroom never published an entry for.
            "matches_rated": len({r[REPLAY_MATCH_ID] for rows
                                  in replay["history"].values() for r in rows}),
            "seasons": conn.execute(
                "SELECT COUNT(DISTINCT season) FROM tournaments").fetchone()[0],
            "ranked": total,
            # When the data ends, and when this file was made. The site had no
            # "last updated" anywhere, so a reader could not tell a fresh build
            # from last spring's.
            "updated": (conn.execute("SELECT MAX(start) FROM tournaments")
                        .fetchone()[0] or "")[:10],
            "built": _dt.date.today().isoformat(),
        },
        # `recap` sits inside the same lazy file as the per-tournament entry
        # rows rather than shipping as a new one - see site/README.md. It is
        # keyed under "recap" so it can never collide with a tourn_id key: ids
        # are numeric strings, and "recap" is not one.
        "results": {**results_rows, "recap": _recap(conn, replay, results_rows, optout_ids)},
        "seasons": all_seasons,
        "movers": movers,
        # Keys stringified for JSON, matching judge_hist/results elsewhere in
        # this bundle: a JSON object's keys are strings regardless, and
        # writing that out explicitly beats letting json.dump do it silently.
        "curves": {
            "percentiles": list(curves_mod.PERCENTILES),
            "max_rounds": curves_mod.MAX_ROUNDS,
            "min_careers": curves_mod.MIN_CAREERS,
            "pooled": {str(r): pts for r, pts in curves["pooled"].items()},
            "by_season": {str(s): {str(r): pts for r, pts in c.items()}
                         for s, c in curves["by_season"].items()},
        },
        # XXI.7 team season totals, per roadmap 2.11. Shipped as its own lazy
        # file (bundle-points.js, window.NPDL_PTS) - see site/build_data.js.
        "npdl_points": npdl_points_table,
        # Whether the above has been checked against the NPDL's own rank
        # sheets closely enough to trust (see npdl_points_db's constant of
        # the same name). False means: show the numbers as unverified if
        # shown at all, and debaters.npdl_rank is null for everyone.
        "npdl_points_verified": npdl_points_db.VERIFIED_AGAINST_NPDL_SHEETS,
        # Schedule planner, roadmap 2.12. Shipped as its own lazy file
        # (bundle-planner.js, window.NPDL_PLANNER).
        "planner": npdl_planner.build_planner(conn),
        # Precomputed search inputs. The page keeps its own matcher - a bigram
        # inverted index and a character mask, which answers in under 2.4 ms and
        # needs no help - but its INPUTS were the weak part: names were compared
        # with bare toLowerCase(), so a diacritic made a debater unfindable; 10,942
        # judges carried no context and a zero prominence; and prominence was a flat
        # constant per kind, so "chen" returned arbitrary Chens. See npdl_elo/search.py.
        "search": search.compact(conn, optout_ids),
        "debaters": debaters,
        "history": history,
        "teams": team_rows,
        "schools": {"fields": ["school", "region", "debaters", "rounds", "win_pct",
                               "avg_elo", "top5_elo", "best_elo", "titled",
                               "best_name", "best_id"],
                    "rows": schools_rows},
        "tournaments": tourns,
        # Thin seasons ship too, carrying provisional=1. A season rating is
        # mostly what the debater carried in until they have played enough of
        # the season to move it, so those ranks are approximate rather than
        # standings - but dropping them makes a profile page look broken, and
        # the flag lets the page say which it is.
        # `wins` appended rather than inserted, per the bundle convention of
        # never reordering an existing field. It is season_ratings' own column
        # (fractional ballots, same accounting as debater_ratings.wins), added
        # so a profile can show a this-season record (wins / rounds) without a
        # second query - it used to carry win_pct alone, which cannot be turned
        # back into a whole-number record because it is rounded to one decimal.
        "season_ranks": _table(conn, """
            SELECT season, person_id, rank, provisional, elo, change,
                   rank_stat, rounds, win_pct, wins
            FROM season_ratings ORDER BY season DESC, rank"""),
        "judges": {"fields": ["judge_id", "name", "ballots", "tournaments", "events",
                              "gov_rate", "elim_share", "first_season", "last_season",
                              "dissent", "panel_ballots", "generosity"],
                   "rows": [[j.get(k) for k in
                             ("jid", "name", "ballots", "tournaments", "events",
                              "gov_rate", "elim_share", "first_season", "last_season",
                              "dissent", "panel_ballots", "generosity")]
                            for j in stats["judges"]]},
        # All three lazily loaded - see site/build_data.js and
        # site/build.py's LAZY_DATA_FILES. judge_profiles is roadmap 2.4,
        # speaks_awards is 2.17's per-tournament half, motions is 2.6.
        "judge_profiles": _judge_profiles(conn),
        "speaks_awards": _speaks_awards(conn),
        "motions": _motions(conn),
        # LD, PF and policy topics change on a national schedule (NSDA-published
        # resolutions); parli's motion is set per round by the tournament, so it
        # has none - topics.bundle_topics is a cheap no-op there. Lazily loaded
        # by the site as bundle-topics.js; see npdl_elo/topics.py and
        # tools/topic_skew.py, which materialises the `topics` table this reads.
        "topics": topics.bundle_topics(conn, config.FORMAT, params),
    }


def write(conn: sqlite3.Connection, params: EloParams, path=None) -> str:
    path = path or config.data_file(BUNDLE_NAME)
    data = build(conn, params)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(data, fh, separators=(",", ":"))
    return str(path)
