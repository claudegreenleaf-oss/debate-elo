"""Data-quality audit across every rated format.

One tool, many independent checks. Each writes its own result, and each is
wrapped so that one failing check cannot take down the rest - an audit that dies
halfway is worse than no audit, because it looks like a clean bill of health.

Output is a timestamped JSON per run under reports/audit/, plus a diff against
the previous run so the effect of a fix is visible immediately rather than
requiring someone to remember what the number used to be.

    python tools/audit_clean.py                 # all formats, all checks
    python tools/audit_clean.py --format ld     # one format
    python tools/audit_clean.py --check junk    # one check
"""
from __future__ import annotations

import argparse
import json
import pathlib
import re
import sys
import time
import traceback
from collections import Counter, defaultdict

sys.path.insert(0, ".")

from npdl_elo import config, db          # noqa: E402

CHECKS: dict = {}


def check(name):
    def deco(fn):
        CHECKS[name] = fn
        return fn
    return deco


def rows(conn, sql, args=()):
    return conn.execute(sql, args).fetchall()


def one(conn, sql, args=()):
    r = conn.execute(sql, args).fetchone()
    return r[0] if r else None


# --- CLEAN-1: junk and placeholder entries -----------------------------------

PLACEHOLDER_RE = re.compile(
    r"\b(test|testing|fake|sample|demo|placeholder|staff|coach|judge|tbd|tba|"
    r"none|null|asdf|qwerty|xxx|delete|dummy|practice|scrimmage)\b", re.I)

# An unresolved name renders as `Abbasi/Berry? #441256 (unknown)` - the "unknown"
# is this project's own marker for a missing school, not a placeholder someone
# typed. Counting it as junk put 1,054 false positives in the first audit run.
AMBIGUOUS_MARKER_RE = re.compile(r"\?\s*#\d+")


def _strip_our_markers(name: str) -> str:
    return AMBIGUOUS_MARKER_RE.sub("", name or "").replace("(unknown)", "")


@check("junk")
def junk_entries(conn) -> dict:
    """Names that look like placeholders, and records that cannot be real."""
    named = rows(conn, "SELECT person_id, name, rounds, wins, win_pct, peak_elo"
                       "  FROM debater_ratings WHERE name IS NOT NULL")
    placeholder = [r["name"] for r in named
                   if PLACEHOLDER_RE.search(_strip_our_markers(r["name"]))]
    # A perfect record over a real number of rounds is a data artefact far more
    # often than an achievement: even the strongest debaters lose.
    perfect = [(r["name"], r["rounds"]) for r in named
               if r["rounds"] and r["rounds"] >= 15
               and r["win_pct"] is not None and r["win_pct"] >= 99.9]
    spotless_loss = [(r["name"], r["rounds"]) for r in named
                     if r["rounds"] and r["rounds"] >= 15
                     and r["win_pct"] is not None and r["win_pct"] <= 0.1]
    return {
        "placeholder_names": len(placeholder),
        "placeholder_sample": sorted(placeholder)[:12],
        "perfect_records_15plus": len(perfect),
        "perfect_sample": sorted(perfect, key=lambda x: -x[1])[:10],
        "winless_records_15plus": len(spotless_loss),
    }


# --- CLEAN-2: unresolved identity --------------------------------------------

@check("ambiguous")
def ambiguous_names(conn) -> dict:
    """Profiles the surname solver could not disambiguate."""
    total = one(conn, "SELECT COUNT(*) FROM debater_ratings")
    amb = one(conn, "SELECT COUNT(*) FROM debater_ratings WHERE name LIKE '%?%'")
    fallback = one(conn, "SELECT COUNT(*) FROM debater_ratings"
                         " WHERE name LIKE 'Debater %'")
    # How many of the ambiguous ones DO have a roster entry that could name them?
    resolvable = one(conn, """
        SELECT COUNT(*) FROM debater_ratings r JOIN students s USING (person_id)
         WHERE r.name LIKE '%?%' AND s.last IS NOT NULL""")
    top100_amb = one(conn, """
        SELECT COUNT(*) FROM (SELECT name FROM debater_ratings
          WHERE rounds>=20 ORDER BY peak_elo DESC LIMIT 100) WHERE name LIKE '%?%'""")
    return {
        "rated": total, "ambiguous": amb,
        "ambiguous_pct": round(100 * amb / max(total, 1), 2),
        "no_name_at_all": fallback,
        "ambiguous_with_roster_row": resolvable,
        "ambiguous_in_top_100": top100_amb,
    }


# --- CLEAN-3: school attribution ---------------------------------------------

@check("schools")
def school_quality(conn) -> dict:
    total = one(conn, "SELECT COUNT(*) FROM debater_ratings")
    noschool = one(conn, "SELECT COUNT(*) FROM debater_ratings"
                         " WHERE school IS NULL OR TRIM(school)=''")
    looks_like_label = one(conn, "SELECT COUNT(*) FROM debater_ratings"
                                 " WHERE school LIKE '% & %'")
    numeric = one(conn, "SELECT COUNT(*) FROM debater_ratings"
                        " WHERE school GLOB '*[0-9]*' AND LENGTH(school)<=6")
    distinct = one(conn, "SELECT COUNT(DISTINCT school) FROM debater_ratings"
                         " WHERE school IS NOT NULL")
    # Schools carried by exactly one debater are usually parse failures.
    singletons = one(conn, """
        SELECT COUNT(*) FROM (SELECT school FROM debater_ratings
          WHERE school IS NOT NULL GROUP BY school HAVING COUNT(*)=1)""")
    return {
        "rated": total, "no_school": noschool,
        "no_school_pct": round(100 * noschool / max(total, 1), 2),
        "school_is_entry_label": looks_like_label,
        "school_looks_numeric": numeric,
        "distinct_schools": distinct,
        "singleton_schools": singletons,
    }


# --- CLEAN-4: level contamination --------------------------------------------

MIDDLE_RE = re.compile(r"\b(middle|elementary|junior high|jr high|ms|k-?8|"
                       r"grade [1-8]\b)", re.I)


@check("level")
def level_mix(conn) -> dict:
    """Middle-school and younger competing in the same pool as varsity."""
    t = rows(conn, "SELECT tourn_id, name FROM tournaments")
    ms_t = [r["tourn_id"] for r in t if MIDDLE_RE.search(r["name"] or "")]
    e = rows(conn, "SELECT event_id, name, division FROM events")
    ms_e = [r["event_id"] for r in e
            if (r["division"] == "middle") or MIDDLE_RE.search(r["name"] or "")]
    deb = 0
    if ms_e:
        marks = ",".join("?" * len(ms_e))
        deb = one(conn, f"""SELECT COUNT(DISTINCT ed.person_id)
            FROM entry_debaters ed JOIN entries e USING (entry_id)
            WHERE e.event_id IN ({marks})""", ms_e) or 0
    total_deb = one(conn, "SELECT COUNT(*) FROM debater_ratings")

    # `debaters_in_middle_events` counts everyone who EVER entered one, which
    # includes the ordinary career - middle school, then the high-school
    # circuit - and so reads as 10% contamination when most of it is nothing of
    # the kind. The number that would matter is the debater whose whole record
    # is middle-school rounds, and then only if such a debater reaches the
    # leaderboard. Measured: none does, in any format, so this stays a reported
    # metric rather than a cleaning rule.
    only = ms_top = 0
    if ms_t:
        marks = ",".join("?" * len(ms_t))
        in_ms = {r[0] for r in conn.execute(
            f"SELECT DISTINCT ed.person_id FROM entry_debaters ed"
            f" JOIN entries e USING (entry_id)"
            f" WHERE e.tourn_id IN ({marks})", ms_t)}
        outside = {r[0] for r in conn.execute(
            f"SELECT DISTINCT ed.person_id FROM entry_debaters ed"
            f" JOIN entries e USING (entry_id)"
            f" WHERE e.tourn_id NOT IN ({marks})", ms_t)}
        ms_only = in_ms - outside
        only = len(ms_only)
        top = [r[0] for r in conn.execute(
            "SELECT person_id FROM debater_ratings WHERE rounds >= 20"
            " ORDER BY peak_elo DESC LIMIT 200")]
        ms_top = sum(1 for pid in top if pid in ms_only)
    return {
        "middle_school_tournaments": len(ms_t),
        "middle_school_events": len(ms_e),
        "debaters_in_middle_events": deb,
        "as_pct_of_rated": round(100 * deb / max(total_deb, 1), 2),
        "middle_school_only_debaters": only,
        "middle_school_only_pct": round(100 * only / max(total_deb, 1), 2),
        # The one that would justify action. Expected 0.
        "middle_school_only_in_top_200": ms_top,
        "sample": [r["name"][:44] for r in t if r["tourn_id"] in ms_t[:6]],
    }


# --- CLEAN-5: result integrity ------------------------------------------------

@check("integrity")
def result_integrity(conn) -> dict:
    both_sides = one(conn, """
        SELECT COUNT(*) FROM matches m
        WHERE EXISTS (SELECT 1 FROM entry_debaters a JOIN entry_debaters b
                        ON a.person_id=b.person_id
                       WHERE a.entry_id=m.gov_entry AND b.entry_id=m.opp_entry)""")
    self_match = one(conn, "SELECT COUNT(*) FROM matches WHERE gov_entry=opp_entry")
    bad_score = one(conn, "SELECT COUNT(*) FROM matches"
                          " WHERE gov_score < 0 OR gov_score > 1")
    no_ballots = one(conn, "SELECT COUNT(*) FROM matches WHERE n_ballots IS NULL"
                           " OR n_ballots < 1")
    even_panel = one(conn, "SELECT COUNT(*) FROM matches WHERE n_ballots % 2 = 0")
    # A season with more rounds than weekends could supply.
    overloaded = one(conn, """
        SELECT COUNT(*) FROM (
          SELECT ed.person_id, t.season, COUNT(*) n
            FROM entry_debaters ed JOIN entries e USING (entry_id)
            JOIN matches m ON m.gov_entry=e.entry_id OR m.opp_entry=e.entry_id
            JOIN tournaments t ON t.tourn_id=m.tourn_id
           GROUP BY ed.person_id, t.season HAVING n > 250)""")
    return {
        "same_person_both_sides": both_sides,
        "entry_vs_itself": self_match,
        "score_out_of_range": bad_score,
        "no_ballot_count": no_ballots,
        "even_numbered_panels": even_panel,
        "debater_seasons_over_250_rounds": overloaded,
    }


# --- CLEAN-6: speaker points --------------------------------------------------

@check("speaks")
def speaks_quality(conn) -> dict:
    total = one(conn, "SELECT COUNT(*) FROM speaker_points")
    nulls = one(conn, "SELECT COUNT(*) FROM speaker_points WHERE points IS NULL")
    zeros = one(conn, "SELECT COUNT(*) FROM speaker_points WHERE points = 0")
    # Every speaker in an event scoring identically is a tab default, not a mark.
    flat = one(conn, """
        SELECT COUNT(*) FROM (
          SELECT m.event_id FROM speaker_points sp
            JOIN ballots b ON b.ballot_id=sp.ballot_id
            JOIN matches m ON m.match_id=b.match_id
           WHERE sp.points IS NOT NULL
           GROUP BY m.event_id
          HAVING COUNT(DISTINCT sp.points)=1 AND COUNT(*)>=20)""")
    extreme = one(conn, """
        SELECT COUNT(*) FROM debater_speaks
         WHERE z_adj_mean IS NOT NULL AND ABS(z_adj_mean) > 3 AND ballots < 10""")
    return {
        "speaker_point_rows": total,
        "null_points": nulls,
        "zero_points": zeros,
        "events_with_one_distinct_score": flat,
        "extreme_z_on_thin_evidence": extreme,
    }


# --- CLEAN-7: duplicate profiles ---------------------------------------------

@check("duplicates")
def duplicate_candidates(conn) -> dict:
    """Same full name and school, currently NOT merged."""
    full = defaultdict(list)
    for r in rows(conn, """SELECT r.person_id, r.name, r.school, r.rounds,
                                  r.first_season, r.last_season
                             FROM debater_ratings r
                            WHERE r.name IS NOT NULL AND r.name NOT LIKE '%?%'"""):
        key = (re.sub(r"\s*\(.*\)$", "", r["name"]).strip().lower(),
               (r["school"] or "").strip().lower())
        full[key].append(r)
    groups = {k: v for k, v in full.items() if len(v) > 1 and k[0] and k[1]}
    # Split by whether their active seasons overlap: non-overlapping is the
    # classic account-change signature, overlapping is likelier two people.
    sequential = overlapping = 0
    for v in groups.values():
        spans = sorted((r["first_season"] or 0, r["last_season"] or 0) for r in v)
        if all(spans[i][1] < spans[i + 1][0] for i in range(len(spans) - 1)):
            sequential += 1
        else:
            overlapping += 1
    return {
        "same_name_and_school_groups": len(groups),
        "sequential_spans": sequential,
        "overlapping_spans": overlapping,
        "sample": [f"{k[0]} @ {k[1]} x{len(v)}"
                   for k, v in list(groups.items())[:8]],
    }


# --- runner -------------------------------------------------------------------

def run(formats, only) -> dict:
    out = {"generated": time.strftime("%Y-%m-%d %H:%M:%S"), "formats": {}}
    for fmt in formats:
        config.set_format(fmt)
        res = {}
        try:
            conn = db.connect()
        except Exception as exc:                       # noqa: BLE001
            out["formats"][fmt] = {"error": f"connect: {exc}"}
            continue
        for name, fn in CHECKS.items():
            if only and name != only:
                continue
            t0 = time.perf_counter()
            try:
                res[name] = fn(conn)
                res[name]["_seconds"] = round(time.perf_counter() - t0, 2)
            except Exception as exc:                   # noqa: BLE001
                # One broken check must not hide every other result.
                res[name] = {"error": str(exc),
                             "traceback": traceback.format_exc()[-400:]}
            print(f"  {fmt:8} {name:12} {time.perf_counter()-t0:5.1f}s", flush=True)
        conn.close()
        out["formats"][fmt] = res
    return out


def diff_against_previous(outdir: pathlib.Path, current: dict) -> list[str]:
    prev_files = sorted(outdir.glob("audit_*.json"))
    if not prev_files:
        return []
    try:
        prev = json.loads(prev_files[-1].read_text())
    except Exception:                                  # noqa: BLE001
        return []
    lines = []
    for fmt, checks in current["formats"].items():
        for chk, vals in (checks or {}).items():
            old = ((prev.get("formats") or {}).get(fmt) or {}).get(chk) or {}
            for k, v in (vals or {}).items():
                if k.startswith("_") or not isinstance(v, (int, float)):
                    continue
                o = old.get(k)
                if isinstance(o, (int, float)) and o != v:
                    lines.append(f"  {fmt:8} {chk}.{k}: {o} -> {v} ({v-o:+})")
    return lines


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--format", dest="fmts", action="append")
    ap.add_argument("--check", default=None)
    ap.add_argument("--outdir", default="reports/audit")
    a = ap.parse_args()
    formats = a.fmts or list(config.RATED_FORMATS)

    print(f"audit {time.strftime('%H:%M:%S')}  formats={','.join(formats)}"
          f"  checks={a.check or 'all'}")
    result = run(formats, a.check)

    outdir = pathlib.Path(a.outdir)
    outdir.mkdir(parents=True, exist_ok=True)
    changes = diff_against_previous(outdir, result)
    stamp = time.strftime("%Y%m%d_%H%M%S")
    (outdir / f"audit_{stamp}.json").write_text(json.dumps(result, indent=1))
    if changes:
        print("\nchanged since the previous run:")
        for line in changes[:40]:
            print(line)
    else:
        print("\n(no numeric change since the previous run)")
    print(f"\nwrote {outdir}/audit_{stamp}.json")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
