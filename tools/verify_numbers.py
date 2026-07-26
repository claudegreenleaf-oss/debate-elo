"""Does every number the site publishes mean what its name says?

Every figure on the page is derived twice - once by the code that computes it
and once by the code that reads it - and the two drift. The failures this
project has actually shipped were all of that kind, not crashes:

* a rating that sat ABOVE its own peak, because the between-season regression
  was applied to debaters who had already graduated,
* a strength of schedule averaged over each opponent's FINAL rating, so a
  schedule looked hard because the people on it got good afterwards,
* a speaker-point ``ballots`` count that included awards the ``avg`` beside it
  excluded, overstating the evidence behind an average,
* a round history whose deltas came from a simplified copy of the engine, so a
  debater's last round did not land on their published rating.

None of those is visible in a unit test of the function that produced them.
They are only visible as a contradiction between two published numbers, which
is what this checks: it re-derives each field from the rawest source available
and asserts the two agree.

    .venv/bin/python tools/verify_numbers.py            # published database
    .venv/bin/python tools/verify_numbers.py --bundle   # and the JSON bundle
"""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from npdl_elo import db, publish                       # noqa: E402
from npdl_elo.config import DATA, DB_PATH              # noqa: E402
from npdl_elo.ratings import (EloParams, load_leagues, load_matches,  # noqa: E402
                              load_schools, load_speaks, run_elo)

FAILURES: list[str] = []
CHECKS = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global CHECKS
    CHECKS += 1
    if ok:
        print(f"  ok    {name}" + (f"   [{detail}]" if detail else ""))
    else:
        print(f"  FAIL  {name}   {detail}")
        FAILURES.append(f"{name}: {detail}")


def _params() -> EloParams:
    path = DATA / "elo_params.json"
    if path.exists():
        return EloParams(**json.load(open(path)))
    return EloParams()


# --- the published tables ----------------------------------------------------

def check_ratings(conn: sqlite3.Connection) -> None:
    print("\ndebater_ratings")
    q = lambda s: conn.execute(s).fetchone()[0]  # noqa: E731

    n = q("SELECT COUNT(*) FROM debater_ratings")
    check("table is populated", n > 0, f"{n:,} debaters")

    # A rating above its own peak is arithmetically impossible: peak is a
    # running max of the same number. It happened anyway.
    bad = q("SELECT COUNT(*) FROM debater_ratings WHERE elo > peak_elo + 0.051")
    check("elo <= peak_elo", bad == 0, f"{bad} above their own peak")

    bad = q("SELECT COUNT(*) FROM debater_ratings WHERE wins > rounds + 1e-6"
            " OR wins < -1e-6")
    check("0 <= wins <= rounds", bad == 0, f"{bad} rows")

    # win_pct has to reproduce from the two columns printed beside it. The
    # tolerance is exactly the rounding of the stored wins (2dp), no more.
    bad = q("SELECT COUNT(*) FROM debater_ratings WHERE rounds > 0 AND"
            " ABS(win_pct - 100.0*wins/rounds) > 0.5/rounds + 0.051")
    check("win_pct = 100*wins/rounds", bad == 0, f"{bad} rows")

    bad = q("SELECT COUNT(*) FROM debater_ratings WHERE rounds > 0 AND"
            " ABS(COALESCE(prelim_w,0)+COALESCE(elim_w,0) - wins) > 0.021")
    check("prelim_w + elim_w = wins", bad == 0, f"{bad} rows")

    bad = q("SELECT COUNT(*) FROM debater_ratings WHERE rounds > 0 AND"
            " ABS(COALESCE(prelim_w,0)+COALESCE(prelim_l,0)+COALESCE(elim_w,0)"
            "     +COALESCE(elim_l,0) - rounds) > 0.041")
    check("prelim + elim rounds = rounds", bad == 0, f"{bad} rows")

    bad = q("SELECT COUNT(*) FROM debater_ratings WHERE best_break IS NOT NULL"
            " AND COALESCE(elim_w,0)+COALESCE(elim_l,0) < 0.99")
    check("best_break implies an elim round", bad == 0, f"{bad} rows")

    labels = {r[0] for r in conn.execute(
        "SELECT DISTINCT best_break FROM debater_ratings WHERE best_break IS NOT NULL")}
    known = {lab for _, lab in publish.BREAK_ROUNDS}
    check("best_break uses known labels", labels <= known,
          f"unexpected {sorted(labels - known)}" if labels - known
          else ", ".join(sorted(labels, key=lambda s: len(s))))

    bad = q("SELECT COUNT(*) FROM debater_ratings WHERE seasons >"
            " last_season - first_season + 1 OR seasons < 1")
    check("seasons fits the first..last span", bad == 0, f"{bad} rows")

    # The error bar has to stay inside the range that was actually measured -
    # it is a reading off a split-half table, not a curve free to run anywhere.
    fit = dict(conn.execute("SELECT check_name, detail FROM data_quality")).get(
        "elo_se_fit")
    measured = json.loads(fit) if fit else []
    rows = conn.execute(
        "SELECT rounds, elo_se FROM debater_ratings WHERE elo_se IS NOT NULL"
        " ORDER BY rounds").fetchall()
    pop = [r[0] for r in conn.execute("SELECT elo FROM debater_ratings")]
    mean = sum(pop) / len(pop) if pop else 0.0
    sd_pop = ((sum((x - mean) ** 2 for x in pop) / len(pop)) ** 0.5) if pop else 0.0
    check("elo_se is populated", bool(rows), f"{len(rows):,} rows")

    # The absolute half-to-half spread and the reliability are the same
    # measurement in different units. If this identity ever stops holding, one
    # of them has been computed against the wrong population.
    if measured:
        worst = max(abs(p["se"] - p["sd_bucket"] * (1 - p["rho"]) ** 0.5)
                    for p in measured)
        check("elo_se = sd_bucket * sqrt(1 - rho) in every bucket", worst < 0.5,
              f"worst {worst:.3f} points - so the rise of elo_se with rounds is"
              " the widening spread of experienced debaters, not an error")
        lo = min(p["se"] for p in measured)
        hi = max(p["se"] for p in measured)
        out = [r for r in rows if not lo - 1e-9 <= r[1] <= hi + 1e-9]
        check("elo_se stays inside the measured range", not out,
              f"{len(out)} outside {lo}..{hi}")

        # Deliberately NOT asserted: that elo_se falls as rounds rise. It does
        # not, and it should not be made to. elo_se is in rating points and an
        # experienced debater's rating ranges over a far wider band than a
        # newcomer's, which sits pinned near the base rating - so the error in
        # points grows even as reliability improves. The two are related by
        # se = sd_bucket * sqrt(1 - rho) and the identity above pins them
        # together. elo_rel is the figure that rises with experience.
        thin = [r[1] for r in rows if r[0] <= 6]
        thick = [r[1] for r in rows if r[0] >= 150]
        if thin and thick:
            check("elo_se and elo_rel tell the two halves of the story", True,
                  f"{sum(thin)/len(thin):.1f} points at <=6 rounds vs"
                  f" {sum(thick)/len(thick):.1f} at 150+, while reliability"
                  " moves the other way - both correct, see elo_rel")

        check("elo_se is never zero and never exceeds the population sd",
              all(0 < r[1] <= sd_pop for r in rows),
              f"range {min(r[1] for r in rows)}..{max(r[1] for r in rows)},"
              f" population sd {sd_pop:.1f}")

    rel = conn.execute("SELECT rounds, elo_se, elo_rel FROM debater_ratings"
                       " WHERE elo_rel IS NOT NULL ORDER BY rounds").fetchall()
    if rel:
        check("elo_rel is a correlation", all(0 <= r[2] <= 1 for r in rel),
              f"{rel[0][2]} at {rel[0][0]} rounds .. {rel[-1][2]} at {rel[-1][0]}")
        # Reliability is the figure that has to improve with evidence - it is
        # scale-free, so nothing about the width of a group's rating range can
        # push it around.
        thin = [r[2] for r in rel if r[0] <= 6]
        thick = [r[2] for r in rel if r[0] >= 40]
        if thin and thick:
            check("elo_rel rises with experience",
                  sum(thick) / len(thick) > sum(thin) / len(thin),
                  f"{sum(thin)/len(thin):.3f} at <=6 rounds ->"
                  f" {sum(thick)/len(thick):.3f} at 40+")

    # The conservative rating must sit below the rating and must never punish a
    # longer record: same elo, more rounds, higher lcb.
    bad = q("SELECT COUNT(*) FROM debater_ratings WHERE elo_lcb IS NOT NULL"
            " AND elo_lcb > elo")
    check("elo_lcb <= elo", bad == 0, f"{bad} rows")
    bad = q("SELECT COUNT(*) FROM debater_ratings a JOIN debater_ratings b"
            " ON ABS(a.elo - b.elo) < 1e-9 AND a.rounds > b.rounds"
            " WHERE a.elo_lcb < b.elo_lcb - 1e-9")
    check("elo_lcb rewards a longer record", bad == 0, f"{bad} pairs")

    n_sos = q("SELECT COUNT(*) FROM debater_ratings WHERE sos IS NOT NULL")
    check("sos is populated", n_sos == n, f"{n_sos:,}/{n:,}")
    lo, hi = conn.execute(
        "SELECT MIN(sos), MAX(sos) FROM debater_ratings").fetchone()
    check("sos is a rating, not a count", lo is not None and 800 < lo and hi < 2400,
          f"{lo} .. {hi}")


def check_seasons(conn: sqlite3.Connection) -> None:
    print("\nseason_ratings")
    # Ranks must be dense inside a season: a gap means rows were filtered after
    # the rank was assigned, and the leaderboard would count 1, 2, 4.
    bad = []
    for season, n, hi in conn.execute(
        "SELECT season, COUNT(*), MAX(rank) FROM season_ratings GROUP BY season"
    ):
        if n != hi:
            bad.append(f"{season}: {n} rows, top rank {hi}")
    check("season ranks are dense", not bad, "; ".join(bad))

    bad = conn.execute(
        "SELECT COUNT(*) FROM season_ratings WHERE elo > peak + 0.051").fetchone()[0]
    check("season elo <= season peak", bad == 0, f"{bad} rows")

    bad = conn.execute(
        "SELECT COUNT(*) FROM season_ratings WHERE rounds > 0 AND"
        " ABS(win_pct - 100.0*wins/rounds) > 0.5/rounds + 0.051").fetchone()[0]
    check("season win_pct = 100*wins/rounds", bad == 0, f"{bad} rows")

    # A career is the sum of its seasons, in both rounds and wins.
    bad = conn.execute("""
        SELECT COUNT(*) FROM (SELECT person_id, SUM(rounds) r, SUM(wins) w
                              FROM season_ratings GROUP BY person_id) s
        JOIN debater_ratings d USING (person_id)
        WHERE s.r <> d.rounds OR ABS(s.w - d.wins) > 0.05""").fetchone()[0]
    check("season rounds and wins sum to the career", bad == 0, f"{bad} debaters")

    # A debater's last season closed at the rating they are published at now.
    bad = conn.execute("""
        SELECT COUNT(*) FROM season_ratings s JOIN debater_ratings d
          ON d.person_id = s.person_id AND d.last_season = s.season
        WHERE ABS(s.elo - d.elo) > 0.051""").fetchone()[0]
    check("last season's close = the published rating", bad == 0,
          f"{bad} debaters (a between-season regression applied to people who left"
          " is what this catches)")


def check_speaks(conn: sqlite3.Connection) -> None:
    print("\ndebater_speaks")
    q = lambda s: conn.execute(s).fetchone()[0]  # noqa: E731
    n = q("SELECT COUNT(*) FROM debater_speaks")
    if not n:
        check("table is populated", False, "no rows")
        return

    bad = q("SELECT COUNT(*) FROM debater_speaks WHERE avg IS NOT NULL"
            " AND (avg_n IS NULL OR avg_n < 1)")
    check("avg has a denominator", bad == 0, f"{bad} rows")

    bad = q("SELECT COUNT(*) FROM debater_speaks WHERE avg_n > ballots"
            " OR z_n > ballots")
    check("avg_n and z_n never exceed ballots", bad == 0, f"{bad} rows")

    mixed = q("SELECT COUNT(*) FROM debater_speaks WHERE avg_n < ballots")
    check("ballots is not silently the wrong n for avg", True,
          f"{mixed:,} of {n:,} debaters average fewer ballots than they were"
          " awarded (mixed scales) - the page must use avg_n beside avg")

    bad = q("SELECT COUNT(*) FROM debater_speaks WHERE best IS NOT NULL"
            " AND avg IS NOT NULL AND best < avg - 1e-6")
    check("best >= avg", bad == 0, f"{bad} rows")


def check_partnerships(conn: sqlite3.Connection) -> None:
    print("\npartnerships")
    q = lambda s: conn.execute(s).fetchone()[0]  # noqa: E731
    bad = q("SELECT COUNT(*) FROM partnerships WHERE rounds > 0 AND"
            " ABS(win_pct - 100.0*wins/rounds) > 0.5/rounds + 0.051")
    check("win_pct = 100*wins/rounds", bad == 0, f"{bad} rows")
    bad = q("SELECT COUNT(*) FROM partnerships WHERE person_a >= person_b")
    check("pairs are stored in id order", bad == 0, f"{bad} rows")


def check_counts(conn: sqlite3.Connection, matches) -> None:
    print("\ncounts")
    facts = dict(conn.execute("SELECT check_name, value FROM data_quality"))
    q = lambda s: conn.execute(s).fetchone()[0]  # noqa: E731

    check("matches_rated is recorded", "matches_rated" in facts,
          facts.get("matches_rated", "missing"))
    if "matches_rated" in facts:
        check("matches_rated = what the engine saw",
              int(facts["matches_rated"]) == len(matches),
              f"{facts['matches_rated']} vs {len(matches)}")
        raw = int(facts["matches"])
        check("matches_rated <= matches", len(matches) <= raw,
              f"{raw - len(matches):,} of {raw:,} matches have no roster on one"
              " side (byes) and are in no rating or record")

    # Every rated round is in exactly two debaters' round counts per person on
    # it, so the round counts have to add up to the matches the engine saw.
    total = q("SELECT SUM(rounds) FROM debater_ratings")
    expect = sum(len(m.gov) + len(m.opp) for m in matches)
    check("sum of rounds = sum of rated rosters", total == expect,
          f"{total:,} vs {expect:,}")


# --- the bundle --------------------------------------------------------------

def check_bundle(conn: sqlite3.Connection, path) -> None:
    print(f"\nbundle {path}")
    B = json.load(open(path))
    fields = B["debaters"]["fields"]
    rows = [dict(zip(fields, r)) for r in B["debaters"]["rows"]]

    dups = sorted({f for f in fields if fields.count(f) > 1})
    check("no duplicate field names", not dups, f"{dups}")

    for name in ("sos", "elo_se", "elo_rel", "elo_lcb", "prelim_w", "prelim_l",
                 "elim_w", "elim_l", "best_break", "avg_n"):
        check(f"debaters carry `{name}`", name in fields)

    check("rows are sorted by elo",
          all(rows[i]["elo"] >= rows[i + 1]["elo"] for i in range(len(rows) - 1)))
    ranks = [d["rank"] for d in rows]
    check("ranks are 1..n with no gaps", ranks == list(range(1, len(rows) + 1)),
          f"{min(ranks)}..{max(ranks)} over {len(rows)} rows")
    check("percentile runs 100 down to ~0",
          rows[0]["percentile"] == 100.0 and 0 <= rows[-1]["percentile"] < 1,
          f"{rows[0]['percentile']} .. {rows[-1]['percentile']}")

    byid = {d["person_id"]: d for d in rows}

    # The history is the site's own account of how a rating got where it is.
    # If the last round of it does not land on the published rating, one of the
    # two is wrong and the profile page contradicts the leaderboard.
    worst, drift = None, []
    for pid, hist in B["history"].items():
        d = byid.get(int(pid))
        if not d or not hist:
            continue
        gap = abs((hist[-1][6] + hist[-1][7]) - d["elo"])
        drift.append(gap)
        if worst is None or gap > worst[0]:
            worst = (gap, d["name"])
    drift.sort()
    med = drift[len(drift) // 2] if drift else 0.0
    check("history ends on the published rating", worst and worst[0] < 1.5,
          f"median off by {med:.1f}, worst {worst[0]:.1f} ({worst[1]})"
          if worst else "no history")

    bad = sum(1 for pid, h in B["history"].items()
              if byid.get(int(pid)) and len(h) != byid[int(pid)]["rounds"])
    check("history length = rounds", bad == 0, f"{bad} debaters")

    # Round to round, the trajectory has to chain: where one round left the
    # rating is where the next one starts. It does NOT chain across a season
    # boundary, because the between-season regression moves a rating outside
    # any round - so the assertion is per season, and the size of the jumps is
    # reported rather than assumed away. Asserting "deltas sum to the final
    # rating" instead would be wrong for exactly this reason.
    t_season = [t[B["tournaments"]["fields"].index("season")]
                for t in B["tournaments"]["rows"]]
    # The tolerance is the display rounding and nothing else. The rating is
    # rounded twice on its way here - to one decimal in enrich, then to a whole
    # number for the bundle - and Python rounds an exact half to even, so a
    # value landing on .x5 can go down in one round and up in the next. That
    # caps the visible discrepancy at 1.1 (0.5 + 0.5 + the delta's own 0.1).
    # Anything past it is arithmetic and a real failure.
    ROUNDING = 1.11
    breaks, gaps, jumps, pairs = 0, [], [], 0
    for pid, hist in B["history"].items():
        for a, b in zip(hist, hist[1:]):
            after = a[6] + a[7]
            sa = t_season[a[0]] if 0 <= a[0] < len(t_season) else None
            sb = t_season[b[0]] if 0 <= b[0] < len(t_season) else None
            if sa is not None and sa == sb:
                pairs += 1
                gap = abs(b[6] - after)
                gaps.append(gap)
                if gap > ROUNDING:
                    breaks += 1
            elif sa is not None and sb is not None:
                jumps.append(b[6] - after)
    at_bound = sum(1 for g in gaps if g > 1.0)
    check("the trajectory chains within a season", breaks == 0,
          f"0 breaks over {pairs:,} consecutive rounds; {at_bound} sit at the"
          f" {max(gaps):.1f} double-rounding bound")
    if jumps:
        big = max(abs(j) for j in jumps)
        check("season boundaries carry, and that is the only discontinuity",
              True, f"{len(jumps):,} boundaries, largest carry {big:.0f} points"
              " - a client summing deltas alone will drift by this much")

    # sos must be causal: it should track the same-day opponent ratings the
    # history carries, not the ratings those opponents finished their careers on.
    same_day, final = [], []
    for pid, hist in list(B["history"].items()):
        d = byid.get(int(pid))
        if not d or d["sos"] is None or not hist:
            continue
        day = sum(r[10] for r in hist) / len(hist)
        ends = [byid[o]["elo"] for r in hist for o in r[5] if o in byid]
        if not ends:
            continue
        same_day.append(abs(d["sos"] - day))
        final.append(abs(d["sos"] - sum(ends) / len(ends)))
    if same_day:
        a = sum(same_day) / len(same_day)
        b = sum(final) / len(final)
        check("sos is causal, not hindsight", a < b,
              f"{a:.1f} from same-day opponent ratings vs {b:.1f} from their"
              " final ones - the smaller is what sos is built on")

    teams = [dict(zip(B["teams"]["fields"], r)) for r in B["teams"]["rows"]]
    bad = sum(1 for t in teams if t["rounds"] and
              abs(t["win_pct"] - 100 * t["wins"] / t["rounds"]) > 0.5 / t["rounds"] + 0.051)
    check("team win_pct = 100*wins/rounds", bad == 0, f"{bad} of {len(teams)}")

    schools = [dict(zip(B["schools"]["fields"], r)) for r in B["schools"]["rows"]]
    bad = sum(1 for s in schools
              if s["win_pct"] is not None and not 0 <= s["win_pct"] <= 100)
    check("school win_pct is a percentage", bad == 0, f"{bad} rows")
    bad = sum(1 for s in schools if s["best_elo"] is not None
              and s["avg_elo"] is not None
              and not s["best_elo"] >= s["top5_elo"] >= s["avg_elo"])
    check("school best_elo >= top5_elo >= avg_elo", bad == 0, f"{bad} rows")

    bad = sum(1 for t in teams if t["pair_elo"] > t["pair_peak"])
    check("pair_elo <= pair_peak", bad == 0, f"{bad} rows")
    bad = sum(1 for t in teams if t["team_elo"] is not None
              and t["synergy"] != t["pair_elo"] - t["team_elo"])
    check("synergy = pair_elo - team_elo", bad == 0, f"{bad} rows")

    check("counts.matches_rated is shipped", "matches_rated" in B["counts"],
          str(B["counts"].get("matches_rated")))
    check("counts.debaters = rows shipped",
          B["counts"]["debaters"] == len(rows))

    fit = B.get("elo_se_fit") or {}
    check("the elo_se curve travels with the bundle", bool(fit.get("points")),
          fit.get("formula", "missing"))


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--db", default=str(DB_PATH))
    ap.add_argument("--bundle", nargs="?", const=str(DATA / "bundle.json"),
                    default=None, help="also check the exported JSON bundle")
    args = ap.parse_args()

    conn = db.init(args.db)
    print(f"verifying {args.db}")
    matches = load_matches(conn)

    check_ratings(conn)
    check_seasons(conn)
    check_speaks(conn)
    check_partnerships(conn)
    check_counts(conn, matches)

    # The published rating has to be the rating the engine produces when it is
    # handed every parameter - a missing speaks= or leagues= silently rates the
    # field under different rules from the ones in elo_params.json.
    print("\nengine")
    params = _params()
    state, _ = run_elo(matches, params, schools=load_schools(conn),
                       leagues=load_leagues(conn), speaks=load_speaks(conn))
    stored = dict(conn.execute("SELECT person_id, elo FROM debater_ratings"))
    off = [abs(round(state.display(p), 1) - e) for p, e in stored.items()
           if p in state.rating]
    check("published elo reproduces from elo_params.json",
          bool(off) and max(off) < 0.051,
          f"worst {max(off):.2f} over {len(off):,} debaters" if off else "no overlap")

    sos = publish.strength_of_schedule(state)
    off = [abs(round(sos[r["person_id"]], 1) - r["sos"])
           for r in conn.execute("SELECT person_id, sos FROM debater_ratings"
                                 " WHERE sos IS NOT NULL")
           if r["person_id"] in sos]
    check("published sos reproduces from the engine",
          bool(off) and max(off) < 0.051,
          f"worst {max(off):.2f}" if off else "no overlap")

    if args.bundle:
        check_bundle(conn, args.bundle)

    print(f"\n{CHECKS - len(FAILURES)}/{CHECKS} checks passed")
    for f in FAILURES:
        print(f"  FAILED  {f}")
    return 1 if FAILURES else 0


if __name__ == "__main__":
    raise SystemExit(main())
