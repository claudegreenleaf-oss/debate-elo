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

from . import enrich
from .config import DATA
from .ratings import (BASE_RATING, EloParams, expected, load_leagues,
                      load_matches, load_schools, load_speaks, run_elo)

BUNDLE_PATH = DATA / "bundle.json"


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


def _engine_rounds(conn: sqlite3.Connection, params: EloParams, matches) -> dict:
    """``(match_id, person) -> (rating before the round, rating after it)``.

    The shipped round history is assembled by ``enrich.replay``, which is a
    second, simplified copy of the rating arithmetic: no speaker-point fusion,
    no league term, no between-season regression, no result clamp. Its numbers
    therefore do not add up to the rating published beside them - on the real
    database the end of a debater's history missed their own published rating
    by 33 points at the median and 298 at the worst.

    So the trajectory the site draws comes from the engine itself.
    ``on_predict`` fires immediately before each update, which is the one
    moment the pre-round rating is observable, and ``record_history`` supplies
    the post-round one. Both are ``display`` values, the same fused number the
    leaderboard shows.
    """
    before: dict[tuple[int, int], float] = {}

    def hook(m, gov_ratings, opp_ratings, state, lg):
        for pid in m.gov + m.opp:
            before[(m.match_id, pid)] = state.display(pid)

    state, _ = run_elo(matches, params, record_history=True,
                       schools=load_schools(conn), leagues=load_leagues(conn),
                       speaks=load_speaks(conn), on_predict=hook)
    out: dict[tuple[int, int], tuple[float, float]] = {}
    for _date, mid, gov, opp, _exp, _actual, after in state.history:
        for pid, end in zip(gov + opp, after):
            start = before.get((mid, pid))
            if start is not None:
                out[(mid, pid)] = (start, end)
    return out


def _match_order(matches) -> dict[int, list]:
    """person -> the match ids they appeared in, in the order the engine saw them.

    ``enrich.replay`` walks the same list in the same order, so this lines its
    per-debater history up with the engine's own numbers without needing the
    replay rows to carry a match id.
    """
    seq: dict[int, list] = defaultdict(list)
    for m in matches:
        for pid in m.gov + m.opp:
            seq[pid].append(m.match_id)
    return seq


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
    # Loaded once and passed down: load_matches spends two minutes attaching
    # judge experience, and this used to be paid for on every caller.
    matches = load_matches(conn)
    debaters = _table(conn, f"""
        SELECT r.person_id, r.name, r.school, r.elo, r.peak_elo, r.glicko2,
               r.glicko2_rd, r.rounds, r.wins, r.win_pct, r.first_season,
               r.last_season, r.seasons, r.divisions, r.name_certain,
               s.z_adj_mean, s.avg, s.ballots,
               r.sos, r.elo_se, r.elo_rel, r.elo_lcb, r.prelim_w, r.prelim_l,
               r.elim_w, r.elim_l, r.best_break, s.avg_n, s.z_n
        FROM debater_ratings r
        LEFT JOIN debater_speaks s USING (person_id)
        WHERE r.rounds >= {int(min_rounds)}
        ORDER BY r.elo DESC""")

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

    # Performance rating: the rating that would exactly explain this record
    # against these opponents, solved by bisection on the Elo expectation.
    # Solved against the PUBLISHED opponent ratings - replay solves against its
    # own simplified engine's numbers, which leaves perf on a different scale
    # from the elo printed next to it.
    #
    # `sos` is no longer taken from replay either: it averaged each opponent's
    # FINAL rating, so a schedule looked strong because the people on it got
    # good later. debater_ratings.sos is the causal one, averaged at the rating
    # each opponent carried into the round.
    perf = {}
    for pid, rows in replay["history"].items():
        opps, score = [], 0.0
        for r in rows:
            for o in r[8]:
                opps.append(byname_elo.get(o, BASE_RATING))
            score += r[6] * max(len(r[8]), 1)
        if not opps:
            continue
        target = score / len(opps)
        lo, hi = 600.0, 2600.0
        for _ in range(40):
            mid = (lo + hi) / 2
            got = sum(expected(mid, o, params.side_adv) for o in opps) / len(opps)
            if got < target:
                lo = mid
            else:
                hi = mid
        perf[pid] = round((lo + hi) / 2)

    debaters["fields"] += ["title", "region", "school_c", "milestone", "perf",
                           "form"]
    for row in debaters["rows"]:
        pid = row[i_pid]
        row += [titles.get(pid), region_of.get(pid, ""), school_of.get(pid, ""),
                enrich.milestone(row[i_rounds0] or 0),
                perf.get(pid), replay["form"].get(pid)]

    # Every rating the history shows comes from the engine, not from replay's
    # simplified arithmetic, so a debater's last round lands exactly on their
    # published rating.
    engine = _engine_rounds(conn, params, matches)
    order = _match_order(matches)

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
    for m in matches:
        for pid in m.gov + m.opp:
            seen = engine.get((m.match_id, pid))
            if seen is not None and pid not in field[m.tourn_id]:
                field[m.tourn_id][pid] = seen[0]
    tourns["fields"] += ["field_elo", "field_top"]
    for row in tourns["rows"]:
        v = sorted(field.get(row[0], {}).values(), reverse=True)
        row += [round(sum(v) / len(v)) if v else None,
                round(sum(v[:16]) / min(len(v), 16)) if v else None]

    # Round-by-round history, compact: tournament index rather than id, and
    # ratings rounded, because this is the largest single thing we ship.
    # Only judges with their own page are worth naming on a round, and a
    # rating is displayed to the nearest point anyway.
    judge_ids = {j["jid"] for j in stats["judges"]}
    history = {}
    for pid, rows in replay["history"].items():
        ids = order.get(pid, [])
        # replay walks the same match list in the same order, so its rows line
        # up one for one; if that ever stops being true, fall back to its own
        # numbers rather than pairing a round with the wrong match.
        aligned = ids if len(ids) == len(rows) else [None] * len(rows)
        out = []
        for r, mid in zip(rows, aligned):
            seen = engine.get((mid, pid)) if mid is not None else None
            if seen is None:
                start, delta, opp_mean = r[9], r[10], r[13]
            else:
                start, delta = seen[0], seen[1] - seen[0]
                faced = [engine[(mid, o)][0] for o in r[8] if (mid, o) in engine]
                opp_mean = (round(sum(faced) / len(faced)) if faced else r[13])
            out.append([t_index.get(r[0], -1), r[3], r[4], 0 if r[5] == "G" else 1,
                        r[6], r[8], round(start), round(delta, 1), r[11],
                        [j for j in r[12] if j in judge_ids], round(opp_mean)])
        history[pid] = out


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

    return {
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
            "matches_rated": len(matches),
            "seasons": conn.execute(
                "SELECT COUNT(DISTINCT season) FROM tournaments").fetchone()[0],
            "ranked": total,
        },
        "seasons": [r[0] for r in conn.execute(
            "SELECT DISTINCT season FROM tournaments ORDER BY season DESC")],
        "debaters": debaters,
        "history": history,
        "teams": team_rows,
        "schools": {"fields": ["school", "region", "debaters", "rounds", "win_pct",
                               "avg_elo", "top5_elo", "best_elo", "titled",
                               "best_name", "best_id"],
                    "rows": schools_rows},
        "tournaments": tourns,
        "season_ranks": _table(conn, """
            SELECT season, person_id, rank, elo, change, rounds, win_pct
            FROM season_ratings WHERE rounds >= 3 ORDER BY season DESC, rank"""),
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
    path = path or BUNDLE_PATH
    data = build(conn, params)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(data, fh, separators=(",", ":"))
    return str(path)
