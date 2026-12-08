"""Leaderboards, partnership tables and debater profiles."""
from __future__ import annotations

import csv
import math
import sqlite3
from collections import defaultdict

from . import config
from .config import REPORTS
from .ratings import (
    BASE_RATING,
    load_schools,
    load_leagues,
    load_speaks,
    EloParams,
    GlickoParams,
    Match,
    glicko_rating,
    run_elo,
    run_glicko,
)


def _names(conn: sqlite3.Connection) -> dict[int, sqlite3.Row]:
    return {r["person_id"]: r for r in conn.execute("SELECT * FROM debaters")}


def format_summary(
    conn: sqlite3.Connection,
    matches: list[Match],
    params: EloParams,
    top: int = 25,
    division: str | None = "open",
    min_games: int = 10,
) -> dict:
    """Headline counts and a top list for whichever format is active.

    Reads the tables `publish` just wrote (tournaments, matches,
    debater_ratings), so this agrees with what `publish` printed and what the
    site shows for the same run - it does not recompute anything `publish`
    already settled. The one exception is `top`, which replays the match
    history through `leaderboard` so it is the exact same ranking `rank`
    prints, not a second definition of "best" that could drift from it.

    `name_uncertain` is debater_ratings.name_certain = 0: the display name
    exists but is not confidently one person - a "?" identity.py could not
    disambiguate, a bare surname ("Beery"), an initial-only name, or a
    division label filed as if it were a debater ("Novice"). This is NOT the
    README's "Four formats" table's "unnamed" column, which counts debaters
    with no name material at all (name IS NULL or the "Debater <id>"
    placeholder) - a strict subset of this, and for LD currently zero while
    name_uncertain is 22. Conflating the two make a real, non-zero count read
    as a contradiction of a published zero; they are answering different
    questions and are kept under different names on purpose.

    Raises if debater_ratings does not exist yet (``publish`` has not run):
    that is a real precondition, not something to paper over with a zero.
    """
    fmt = config.FORMAT
    meta = config.format_meta(fmt)
    q = lambda sql: conn.execute(sql).fetchone()[0]  # noqa: E731

    total = q("SELECT COUNT(*) FROM debater_ratings")
    certain = q("SELECT COUNT(*) FROM debater_ratings WHERE name_certain=1")
    lo, hi = conn.execute(
        "SELECT MIN(season), MAX(season) FROM tournaments WHERE season IS NOT NULL"
    ).fetchone()

    return {
        "format": fmt,
        "label": meta["label"],
        "tournaments": q("SELECT COUNT(*) FROM tournaments"),
        "matches": q("SELECT COUNT(*) FROM matches"),
        "debaters": total,
        "name_uncertain": total - certain,
        "season_min": lo,
        "season_max": hi,
        "team_size": meta["team_size"],
        "sides": list(meta["sides"]),
        "top": leaderboard(conn, matches, params, min_games=min_games,
                            limit=top, division=division),
    }


def leaderboard(
    conn: sqlite3.Connection,
    matches: list[Match],
    params: EloParams,
    min_games: int = 10,
    season: int | None = None,
    limit: int = 100,
    with_glicko: bool = True,
    division: str | None = None,
) -> list[dict]:
    """Ranked debaters.

    Ratings are always computed over every division, since the pools are
    connected by debaters who move between them and splitting the data would
    throw away evidence. ``division`` and ``season`` filter *who is shown*, not
    which results count.
    """
    state, _ = run_elo(matches, params, schools=load_schools(conn),
                      leagues=load_leagues(conn), speaks=load_speaks(conn))
    people = _names(conn)

    glicko: dict[int, tuple[float, float]] = {}
    if with_glicko:
        gp = GlickoParams(side_adv=params.side_adv)
        _, _, players, _ = run_glicko(matches, gp)
        glicko = {pid: glicko_rating(g) for pid, g in players.items()}

    last_season: dict[int, int] = {}
    seasons_played: dict[int, set[int]] = defaultdict(set)
    divisions_played: dict[int, set[str]] = defaultdict(set)
    division_rounds: dict[int, int] = defaultdict(int)
    for m in matches:
        for pid in m.gov + m.opp:
            last_season[pid] = max(last_season.get(pid, 0), m.season)
            seasons_played[pid].add(m.season)
            divisions_played[pid].add(m.division)
            if division and m.division == division and (season is None or m.season == season):
                division_rounds[pid] += 1

    active: set[int] | None = None
    if season is not None:
        active = {pid for pid, s in seasons_played.items() if season in s}
    if division:
        in_div = {pid for pid, d in divisions_played.items() if division in d}
        active = in_div if active is None else (active & in_div)

    rows = []
    for pid in state.rating:
        rating = state.display(pid)
        games = state.games.get(pid, 0)
        if games < min_games:
            continue
        if active is not None and pid not in active:
            continue
        person = people.get(pid)
        g_rating, g_rd = glicko.get(pid, (float("nan"), float("nan")))
        rows.append({
            "person_id": pid,
            "name": (person["display_name"] if person else None) or f"Debater {pid}",
            "school": (person["school"] if person else None) or "",
            "elo": round(rating, 1),
            # Someone whose peak was never recorded has only ever been at their
            # current rating; defaulting to BASE_RATING instead used to show a
            # peak BELOW the rating next to it.
            "peak_elo": round(state.peak.get(pid, rating), 1),
            "glicko2": round(g_rating, 1) if g_rating == g_rating else None,
            "glicko2_rd": round(g_rd, 1) if g_rd == g_rd else None,
            "rounds": games,
            "wins": round(state.wins.get(pid, 0.0), 1),
            "win_pct": round(100 * state.wins.get(pid, 0.0) / games, 1) if games else 0.0,
            "last_season": last_season.get(pid),
            "seasons": len(seasons_played.get(pid, ())),
            "div_rounds": division_rounds.get(pid, 0) if division else games,
        })

    # Ranked on PEAK, not on the current rating. The current rating decays with
    # inactivity and carries down across seasons, so ordering by it ranks a
    # graduated debater below their own record: Steven Herman peaked at 2255 and
    # now sits at 1832. Every report already ordered by peak; this is what makes
    # the ranks agree with them.
    rows.sort(key=lambda r: -r["peak_elo"])
    for i, r in enumerate(rows, 1):
        r["rank"] = i
    return rows[:limit]


def season_index(matches) -> dict:
    """season -> {person: set(divisions)}, built in a single pass.

    `season_leaderboard` used to derive this itself, which meant scanning every
    match once per season. Publishing public forum calls it for sixteen seasons
    over 682k matches - eleven million iterations to answer a question one pass
    answers - and did the same again over every (season, person) pair, and
    reloaded all 144k debater names from the database each time round. Callers
    building every season at once should build this once and pass it in.
    """
    idx: dict = defaultdict(lambda: defaultdict(set))
    for m in matches:
        bucket = idx[m.season]
        for pid in m.gov + m.opp:
            bucket[pid].add(m.division)
    return idx


# Rounds before a season rank is a standing rather than a carried-in rating.
# Kept low deliberately: hiding a thin record does not make it correct, and the
# ranking statistic now carries its own uncertainty, so a 20-round debater is
# placed by the evidence rather than by a cutoff. This only guards the case a
# rating cannot speak to at all - a season that is almost entirely carry-in.
SEASON_RANK_MIN = 10

# How many rating deviations below the Glicko estimate a standing sits. Same
# value the career list uses; see publish.RANK_RD_MULT for how it was fitted.
RANK_RD_MULT = 3.0

# See publish.ANCHOR_PRIOR_RD. A season standing is anchored against that
# season's own core, so it answers "tested against who was around THEN".
ANCHOR_PRIOR_RD = 175.0


def season_leaderboard(
    conn: sqlite3.Connection,
    matches: list[Match],
    params: EloParams,
    season: int,
    min_games: int = 6,
    limit: int = 100,
    division: str | None = None,
    state=None,
    people=None,
    divisions_by_season=None,
    glicko_season=None,
    anchor_season=None,
) -> list[dict]:
    """Ranking *as that season stood*, not as it looks today.

    A debater's 2021 standing is their rating when 2021 finished, so the season
    boards use the end-of-season snapshot rather than the current number. The
    ``change`` column is what they gained or lost across the season, which is
    often the more interesting read.
    """
    # Callers building every season at once can pass a precomputed state
    # rather than replaying the whole history per season.
    if state is None:
        state, _ = run_elo(matches, params, schools=load_schools(conn),
                      leagues=load_leagues(conn), speaks=load_speaks(conn))
    if people is None:
        people = _names(conn)

    end = state.end_of_season.get(season)
    if not end:
        return []
    start = state.start_of_season.get(season, {})

    if divisions_by_season is not None:
        divisions = divisions_by_season.get(season, {})
    else:
        divisions = defaultdict(set)
        for m in matches:
            if m.season == season:
                for pid in m.gov + m.opp:
                    divisions[pid].add(m.division)

    rows = []
    for (s, pid), games in state.season_games.items():
        if s != season or games < min_games:
            continue
        if division and division not in divisions.get(pid, ()):
            continue
        person = people.get(pid)
        wins = state.season_wins.get((season, pid), 0.0)
        finish = end.get(pid, BASE_RATING)
        began = start.get(pid, BASE_RATING)
        rows.append({
            "person_id": pid,
            "name": (person["display_name"] if person else None) or f"Debater {pid}",
            "school": (person["school"] if person else None) or "",
            "elo": round(finish, 1),
            "start_elo": round(began, 1),
            "change": round(finish - began, 1),
            "peak": round(state.season_peak.get((season, pid), finish), 1),
            "rounds": games,
            "wins": round(wins, 2),
            "win_pct": round(100 * wins / games, 1),
            "divisions": ",".join(sorted(divisions.get(pid, ()))),
        })
        # The same conservative bound the career list uses, on this season's own
        # evidence. Without it a season was ordered on peak, which is a maximum
        # and so inflated by exactly the noise a thin season carries most of.
        g = (glicko_season or {}).get((season, pid))
        if g is not None:
            g_r, g_rd = glicko_rating(g)
            rows[-1]["glicko2"] = round(g_r, 1)
            rows[-1]["glicko2_rd"] = round(g_rd, 1)
            a = (anchor_season or {}).get((season, pid), 0)
            eff = math.sqrt(g_rd ** 2
                            + (ANCHOR_PRIOR_RD / math.sqrt(1.0 + a)) ** 2)
            rows[-1]["rank_stat"] = round(g_r - RANK_RD_MULT * eff, 1)
            rows[-1]["core_opp"] = a
        else:
            rows[-1]["glicko2"] = None
            rows[-1]["glicko2_rd"] = None
            rows[-1]["rank_stat"] = None
            rows[-1]["core_opp"] = None
        n_sos = state.season_sos_n.get((season, pid), 0)
        rows[-1]["sos"] = (round(state.season_sos_sum[(season, pid)] / n_sos, 1)
                           if n_sos else None)

    # Ordered by the conservative bound (rank_stat: Glicko-2 less three
    # deviations, on the season's own evidence), and by season peak only where
    # no Glicko figure exists. This is NOT the all-time list's rule, which
    # orders on peak: a season is short enough that its peak is mostly the
    # noise a thin record carries, so the bound is the honest order here, and
    # the site says so on the column. season_ratings.rank comes from here.
    rows.sort(key=lambda r: -(r["rank_stat"] if r["rank_stat"] is not None
                              else r["peak"]))

    # Ranked in two batches. A season rating is dominated by whatever the debater
    # CARRIED IN until they have played enough of the season to move it, so a
    # thin record is not a standing - public forum's 2025-26 season was topped by
    # a two-round entry whose season peak was identical to his career peak, i.e.
    # earned entirely in previous years.
    #
    # Everyone with at least SEASON_RANK_MIN rounds is ranked first, and that is
    # the ranking every surface shows. Everyone below it is ranked afterwards,
    # among themselves, and carries provisional=1 so a surface can mark the
    # number as approximate rather than pretend it is a standing. They keep a
    # rank because dropping them makes a profile page look broken.
    settled = [r for r in rows if r["rounds"] >= SEASON_RANK_MIN]
    thin = [r for r in rows if r["rounds"] < SEASON_RANK_MIN]
    for i, r in enumerate(settled, 1):
        r["rank"] = i
        r["provisional"] = 0
    for i, r in enumerate(thin, len(settled) + 1):
        r["rank"] = i
        r["provisional"] = 1
    rows = settled + thin
    return rows[:limit]


def team_table(
    conn: sqlite3.Connection,
    matches: list[Match],
    params: EloParams,
    min_rounds: int = 6,
    season: int | None = None,
    limit: int = 60,
    division: str | None = None,
    state=None,
) -> list[dict]:
    """Partnership ratings: the mean of the pair's individual ratings, plus the
    pair's own record. Rated as a unit only where the pair actually debated.

    ``state`` is the same courtesy `season_leaderboard` takes: a caller that has
    already replayed the history should not make the engine do it again. Publish
    computes the state and then called this, which ran a second full pass over
    every match - 682k of them for public forum - to arrive at a state it was
    already holding.
    """
    if state is None:
        state, _ = run_elo(matches, params, schools=load_schools(conn),
                           leagues=load_leagues(conn), speaks=load_speaks(conn))
    people = _names(conn)

    rec: dict[tuple, dict] = defaultdict(lambda: {"rounds": 0, "wins": 0.0, "seasons": set()})
    for m in matches:
        if season is not None and m.season != season:
            continue
        if division and m.division != division:
            continue
        for team, score in ((m.gov, m.gov_score), (m.opp, 1 - m.gov_score)):
            if len(team) != 2:
                continue
            e = rec[tuple(sorted(team))]
            e["rounds"] += 1
            e["wins"] += score
            e["seasons"].add(m.season)

    rows = []
    for pair, e in rec.items():
        if e["rounds"] < min_rounds:
            continue
        rating = sum(state.get(p) for p in pair) / 2
        names = [
            (people[p]["display_name"] if p in people and people[p]["display_name"]
             else f"Debater {p}")
            for p in pair
        ]
        rows.append({
            "team": " & ".join(sorted(n.split(" (")[0] for n in names)),
            "school": (people.get(pair[0], {})["school"]
                       if pair[0] in people else "") or "",
            "team_elo": round(rating, 1),
            "rounds": e["rounds"],
            # Two decimals, not one: win_pct is computed from the unrounded sum,
            # so storing wins to 0.1 left 998 partnerships whose published
            # wins/rounds did not reproduce their published win_pct.
            "wins": round(e["wins"], 2),
            "win_pct": round(100 * e["wins"] / e["rounds"], 1),
            "seasons": ", ".join(str(s) for s in sorted(e["seasons"])),
            "person_ids": list(pair),
        })
    rows.sort(key=lambda r: -r["team_elo"])
    for i, r in enumerate(rows, 1):
        r["rank"] = i
    return rows[:limit]


def profile(
    conn: sqlite3.Connection, matches: list[Match], params: EloParams, person_id: int
) -> dict:
    """Full record for one debater, with rating trajectory."""
    state, _ = run_elo(matches, params, record_history=True,
                       schools=load_schools(conn), leagues=load_leagues(conn),
                       speaks=load_speaks(conn))
    people = _names(conn)
    person = people.get(person_id)

    tourn_names = {
        r["tourn_id"]: r["name"] for r in conn.execute("SELECT tourn_id, name FROM tournaments")
    }

    history = []
    for date, mid, gov, opp, exp_gov, actual, ratings in state.history:
        if person_id in gov:
            side, score, opps = "Gov", actual, opp
            expected_ = exp_gov
        elif person_id in opp:
            side, score, opps = "Opp", 1 - actual, gov
            expected_ = 1 - exp_gov
        else:
            continue
        idx = (gov + opp).index(person_id)
        history.append({
            "date": date[:10], "side": side, "score": score,
            "expected": round(expected_, 3),
            "rating_after": round(ratings[idx], 1),
            "opponents": [
                (people[o]["display_name"] if o in people and people[o]["display_name"]
                 else f"Debater {o}") for o in opps
            ],
        })

    partners: dict[int, int] = defaultdict(int)
    events = set()
    for m in matches:
        for team in (m.gov, m.opp):
            if person_id in team:
                events.add(m.tourn_id)
                for p in team:
                    if p != person_id:
                        partners[p] += 1

    return {
        "person_id": person_id,
        "name": (person["display_name"] if person else None) or f"Debater {person_id}",
        "school": (person["school"] if person else None),
        "elo": round(state.get(person_id), 1),
        "peak_elo": round(state.peak.get(person_id, BASE_RATING), 1),
        "rounds": state.games.get(person_id, 0),
        "wins": round(state.wins.get(person_id, 0.0), 1),
        "tournaments": sorted(tourn_names.get(t, str(t)) for t in events),
        "partners": [
            {"name": (people[p]["display_name"] if p in people else str(p)), "rounds": n}
            for p, n in sorted(partners.items(), key=lambda x: -x[1])
        ],
        "history": history,
    }


def write_csv(rows: list[dict], filename: str, columns: list[str] | None = None) -> str:
    path = REPORTS / filename
    if not rows:
        path.write_text("", encoding="utf-8")
        return str(path)
    columns = columns or [c for c in rows[0] if c != "person_ids"]
    with path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=columns, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)
    return str(path)


def render_table(rows: list[dict], columns: list[str], width: int = 118) -> str:
    if not rows:
        return "(no rows)"
    widths = {c: max(len(c), max(len(str(r.get(c, ""))) for r in rows)) for c in columns}
    total = sum(widths.values()) + 3 * (len(columns) - 1)
    if total > width and "name" in widths:
        widths["name"] = max(12, widths["name"] - (total - width))
    head = "   ".join(c.upper().ljust(widths[c]) for c in columns)
    out = [head, "-" * len(head)]
    for r in rows:
        out.append("   ".join(str(r.get(c, ""))[: widths[c]].ljust(widths[c]) for c in columns))
    return "\n".join(out)
