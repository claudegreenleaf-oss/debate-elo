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

import json
import sqlite3
from collections import defaultdict

from . import config, enrich, search
from .ratings import EloParams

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


def build(conn: sqlite3.Connection, params: EloParams, min_rounds: int = 1) -> dict:
    debaters = _table(conn, f"""
        SELECT r.person_id, r.name, r.school, r.elo, r.peak_elo, r.glicko2,
               r.glicko2_rd, r.rounds, r.wins, r.win_pct, r.first_season,
               r.last_season, r.seasons, r.divisions, r.name_certain,
               s.z_adj_mean, s.avg, s.ballots,
               r.sos, r.elo_se, r.elo_rel, r.prelim_w, r.prelim_l,
               r.elim_w, r.elim_l, r.best_break, s.avg_n, s.z_n
        -- `elo_lcb` is NOT shipped. It is elo - C/sqrt(rounds), and the C/sqrt(n)
        -- shape does not describe the measured error at all: R^2 against the
        -- split-half curve is -5.1 on the current engine (-27 on the previous
        -- one), i.e. worse than a horizontal line. It stays in the database as a
        -- record of the attempt. Use `elo - elo_se` for anything
        -- uncertainty-shaped; that bound follows the measurement.
        -- The batch RANK model's fields (peak_posterior, peak_lcb, rank_stat,
        -- drift_band) are deliberately NOT shipped. They were built, measured and
        -- rejected on inspection: rankings and displays run on the simplified Elo,
        -- and shipping a second ordering nothing displays would only invite the
        -- page to use it. The experiment survives in reports/ and in
        -- npdl_elo/rankmodel.py; the columns still exist in the database.
        FROM debater_ratings r
        LEFT JOIN debater_speaks s USING (person_id)
        WHERE r.rounds >= {int(min_rounds)}
        -- rank_stat is glicko2 - 3*rd, a conservative bound that places a thin
        -- record by how little evidence stands behind it rather than by a round
        -- floor. peak is still SHOWN - it is the interpretable number - but the
        -- ordering is the one that validates against the NPDL table.
        ORDER BY COALESCE(r.rank_stat, r.peak_elo) DESC""")

    # Ranks and percentiles are computed once here rather than in the client,
    # so every surface agrees on them.
    # Everybody gets a rank. A thin record still has a rating, and hiding the
    # rank just makes the table look broken; the round count is right there to
    # say how much it is worth.
    ranked = list(range(len(debaters["rows"])))
    total = len(ranked)
    debaters["fields"] += ["rank", "percentile"]
    rank_of = {idx: n for n, idx in enumerate(ranked, 1)}
    for i, row in enumerate(debaters["rows"]):
        r = rank_of.get(i)
        row += [r, round(100 * (1 - (r - 1) / total), 1) if r and total else None]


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
    debaters["fields"] += ["title", "region", "school_c", "milestone", "perf",
                           "form"]
    for row in debaters["rows"]:
        pid = row[i_pid]
        row += [titles.get(pid), region_of.get(pid, ""), school_of.get(pid, ""),
                enrich.milestone(row[i_rounds0] or 0),
                replay["perf"].get(pid), replay["form"].get(pid)]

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
    tourns["fields"] += ["field_elo", "field_top"]
    for row in tourns["rows"]:
        v = sorted(field.get(row[0], {}).values(), reverse=True)
        row += [round(sum(v) / len(v)) if v else None,
                round(sum(v[:16]) / min(len(v), 16)) if v else None]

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
        history[pid] = [[t_index.get(r[0], -1), r[3], r[4],
                         0 if r[5] == "G" else 1, r[6], r[8],
                         round(r[REPLAY_BEFORE]), r[REPLAY_DELTA], r[11],
                         [j for j in r[12] if j in judge_ids], r[13]]
                        for r in rows]


    # Partnerships rated in their own right, not as a mean of their members.
    pr = enrich.partnership_ratings(conn, params)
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
        name = school_of.get(row[i_pid])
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

    # School trajectory: how many debaters and how strong, season by season.
    sseries = defaultdict(lambda: defaultdict(lambda: [0, 0.0]))
    for r in conn.execute(
        "SELECT sr.season, sr.person_id, sr.elo FROM season_ratings sr"
        " WHERE sr.rounds >= 3"):
        name = school_of.get(r["person_id"])
        if name:
            e = sseries[name][r["season"]]
            e[0] += 1
            e[1] += r["elo"]
    school_series = {n: sorted([[s, v[0], round(v[1] / v[0])] for s, v in d.items()])
                     for n, d in sseries.items()}

    # Speaker points a judge awards, binned, for a histogram.
    jhist = defaultdict(lambda: [0] * 12)
    for r in conn.execute(
        "SELECT b.judge_id AS jid, sp.points FROM speaker_points sp"
        " JOIN ballots b USING (ballot_id)"
        " WHERE b.judge_id IS NOT NULL AND sp.points BETWEEN 15 AND 30.5"):
        idx = min(11, max(0, int((r["points"] - 24) * 2) + 4))
        jhist[r["jid"]][idx] += 1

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
        "judge_hist": {str(k): v for k, v in jhist.items() if sum(v) >= 10},
        "params": {k: getattr(params, k) for k in params.__dataclass_fields__},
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
        },
        "seasons": [r[0] for r in conn.execute(
            "SELECT DISTINCT season FROM tournaments ORDER BY season DESC")],
        # Precomputed search inputs. The page keeps its own matcher - a bigram
        # inverted index and a character mask, which answers in under 2.4 ms and
        # needs no help - but its INPUTS were the weak part: names were compared
        # with bare toLowerCase(), so a diacritic made a debater unfindable; 10,942
        # judges carried no context and a zero prominence; and prominence was a flat
        # constant per kind, so "chen" returned arbitrary Chens. See npdl_elo/search.py.
        "search": search.compact(conn),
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
        "season_ranks": _table(conn, """
            SELECT season, person_id, rank, provisional, elo, change,
                   rank_stat, rounds, win_pct
            FROM season_ratings ORDER BY season DESC, rank"""),
        "judges": {"fields": ["judge_id", "name", "ballots", "tournaments", "events",
                              "gov_rate", "elim_share", "first_season", "last_season",
                              "dissent", "panel_ballots", "generosity"],
                   "rows": [[j.get(k) for k in
                             ("jid", "name", "ballots", "tournaments", "events",
                              "gov_rate", "elim_share", "first_season", "last_season",
                              "dissent", "panel_ballots", "generosity")]
                            for j in stats["judges"]]},
    }


def write(conn: sqlite3.Connection, params: EloParams, path=None) -> str:
    path = path or config.data_file(BUNDLE_NAME)
    data = build(conn, params)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(data, fh, separators=(",", ":"))
    return str(path)
