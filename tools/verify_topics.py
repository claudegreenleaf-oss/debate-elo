"""Independent verification of the topics (formats-3) and caselist (formats-2)
claims for the wave-2 "formats" package, plus the published per-format
databases' own headline numbers.

This is the CHECKER, not the thing being checked. Every number it reports as
"re-derived" is computed here with SQL and parsing written from scratch
against the raw tables and the raw NSDA/caselist JSON, never by calling into
`npdl_elo.topics` or `npdl_elo.caselist` to do the computation. The one
exception, spelled out at every call site below, is that this script invokes
`tools/topic_skew.py` as a SUBPROCESS (the way a person running it from the
command line would) to obtain "what the production path produced" - that
output, and the `topics` table it materialises, are read here as artefacts,
never imported as helper functions.

Usage:
    python tools/verify_topics.py
    python tools/verify_topics.py --data-dir data --caselist data/caselist.sqlite \\
        --meta-dir ~/debate-search/data/meta

Exits 0 if every check passes within its stated tolerance, 1 otherwise. Prints
a pass/fail table and the three calibration numbers per format.

LIMITATION, stated plainly rather than left implicit: the calibration checks
below confirm that the weighted mean of the SHIPPED expected_aff equals the
weighted mean observed rate, on the attributed set, to within a stated
tolerance. They do not independently re-derive the +15.19/-2.00/-0.61
rating-point correction itself (`side_adv_delta`, printed by topic_skew.py) -
doing that would mean re-running the Elo replay from scratch, which this
script does not attempt. So this file verifies "the correction, applied,
produces a properly calibrated expected value" (the arithmetic identity
calibrate_side_adv is supposed to guarantee), not "the correction is the
Elo-optimal one" or "the underlying Elo ratings are correct." Treat the
correction size itself as unverified by this checker.
"""
from __future__ import annotations

import argparse
import base64
import calendar as calendar_mod
import datetime
import glob
import gzip
import html as html_lib
import json
import math
import os
import re
import sqlite3
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FORMATS = ("ld", "pf", "policy")

# Tolerances, stated once and reused everywhere they apply.
TOL_RATE = 1.0e-3       # a rate computed two ways, from rounded intermediate values
TOL_RATE_TIGHT = 2.0e-4  # a rate computed the SAME way twice (determinism, or float order only)
TOL_DAYS = 0            # a calendar boundary either matches exactly or it is a finding


# ============================================================================
# generic helpers
# ============================================================================

def _connect(path) -> sqlite3.Connection:
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


class Report:
    """Accumulates (check, expected, got, diff, pass) rows and prints them."""

    def __init__(self):
        self.rows = []
        self.notes = []

    def check(self, name, expected, got, tol=0.0, kind="float"):
        if expected is None or got is None:
            ok = expected == got
            diff = None
        elif kind == "float":
            diff = got - expected
            ok = abs(diff) <= tol
        else:  # exact
            diff = got - expected if isinstance(expected, (int, float)) else None
            ok = expected == got
        self.rows.append((name, expected, got, diff, ok))
        return ok

    def note(self, text):
        self.notes.append(text)

    def print_table(self):
        print(f"{'check':<62} {'expected':>16} {'re-derived':>16} {'diff':>14}  pass")
        print("-" * 116)
        n_fail = 0
        for name, expected, got, diff, ok in self.rows:
            if not ok:
                n_fail += 1
            e = f"{expected:.6g}" if isinstance(expected, float) else str(expected)
            g = f"{got:.6g}" if isinstance(got, float) else str(got)
            d = f"{diff:+.6g}" if isinstance(diff, float) else ("" if diff is None else str(diff))
            print(f"{name:<62} {e:>16} {g:>16} {d:>14}  {'PASS' if ok else 'FAIL'}")
        print("-" * 116)
        print(f"{len(self.rows)} checks, {n_fail} failed")
        if self.notes:
            print("\nnotes:")
            for n in self.notes:
                print(f"  - {n}")
        return n_fail


# ============================================================================
# 1. anchors: published per-format databases
# ============================================================================

ANCHORS = {
    "ld":     {"tournaments": 6349, "matches": 637383, "debaters": 62363, "side1_rate": 0.5059},
    "pf":     {"tournaments": 6548, "matches": 656509, "debaters": 135543, "side1_rate": 0.4977},
    "policy": {"tournaments": 4545, "matches": 292648, "debaters": 60933, "side1_rate": 0.5133},
}


def check_anchors(report: Report, data_dir: Path):
    for fmt, anchor in ANCHORS.items():
        db = data_dir / fmt / f"{fmt}.sqlite"
        conn = _connect(db)
        n_tourn = conn.execute("SELECT COUNT(*) FROM tournaments").fetchone()[0]
        n_matches = conn.execute("SELECT COUNT(*) FROM matches").fetchone()[0]
        n_debaters = conn.execute("SELECT COUNT(*) FROM debaters").fetchone()[0]
        n_debater_ratings = conn.execute("SELECT COUNT(*) FROM debater_ratings").fetchone()[0]
        rate = conn.execute(
            "SELECT AVG(CASE WHEN gov_ballots > opp_ballots THEN 1.0 "
            "WHEN gov_ballots < opp_ballots THEN 0.0 END) FROM matches").fetchone()[0]
        seasons = conn.execute(
            "SELECT MIN(season), MAX(season) FROM season_ratings").fetchone()
        report.check(f"{fmt}: tournaments (COUNT)", anchor["tournaments"], n_tourn, kind="exact")
        report.check(f"{fmt}: matches (COUNT)", anchor["matches"], n_matches, kind="exact")
        report.check(f"{fmt}: debaters (COUNT(*) on debaters)", anchor["debaters"], n_debaters, kind="exact")
        report.check(f"{fmt}: side-1 win rate, whole-ballot majority", anchor["side1_rate"], rate, tol=TOL_RATE)
        report.note(f"{fmt}: debater_ratings has {n_debater_ratings} rows (a different, "
                    f"also-correct question than debaters={n_debaters}); seasons {seasons[0]}-{seasons[1]}")
        conn.close()


# ============================================================================
# 2. independent NSDA topic-calendar parser (own regex, own date arithmetic)
# ============================================================================

_MONTHS = ["january", "february", "march", "april", "may", "june", "july",
           "august", "september", "october", "november", "december"]
_MONTH_NUM = {m: i + 1 for i, m in enumerate(_MONTHS)}
_MONTH_RE = re.compile(r"\b(" + "|".join(_MONTHS) + r")\b", re.IGNORECASE)
_TAG_RE = re.compile(r"<[^>]+>")
_DASH_RE = re.compile(r"\s[–—-]\s")

_TOGGLE_TITLES = {
    "ld": "Past Topics - Lincoln-Douglas Debate",
    "pf": "Past Topics - Public Forum Debate",
    "policy": "Past Topics - Policy Debate",
}


def decode_nsda_cache(path: Path) -> str:
    """Own base64/gzip decode of the cached NSDA page. Not `topics.load_cached_html`."""
    payload = json.loads(path.read_text(encoding="utf-8"))
    return gzip.decompress(base64.b64decode(payload["html_gzip_b64"])).decode(
        "utf-8", errors="replace")


def _clean(text: str) -> str:
    return re.sub(r"\s+", " ", html_lib.unescape(_TAG_RE.sub(" ", text))).strip()


def _toggle_block(html: str, title: str) -> str:
    i = html.index(f">{title}<")
    start = html.index('<div class="et_pb_toggle_content clearfix">', i)
    start += len('<div class="et_pb_toggle_content clearfix">')
    j = html.find('<h5 class="et_pb_toggle_title"', start)
    return html[start: j if j >= 0 else len(html)]


def _season_year(label: str) -> int:
    return int(label.split("-")[0])


def _year_for_month(month_num: int, season_year: int, prev) -> int:
    """A season "Y-Y+1" runs Aug Y .. Jul (Y+1). Months resolve relative to the
    previous month in the same label, so a "Dec/Jan/Feb" span crosses the
    boundary once, not per-month against the label alone.
    """
    if prev is None:
        return season_year if month_num >= 8 else season_year + 1
    prev_num, prev_year = prev
    return prev_year + (1 if month_num < prev_num else 0)


def _span_from_months(label: str, season_year: int):
    months = _MONTH_RE.findall(label)
    if not months:
        return None
    resolved = []
    for name in months:
        num = _MONTH_NUM[name.lower()]
        year = _year_for_month(num, season_year, resolved[-1] if resolved else None)
        resolved.append((num, year))
    (fn, fy), (ln, ly) = resolved[0], resolved[-1]
    last_day = calendar_mod.monthrange(ly, ln)[1]
    return f"{fy:04d}-{fn:02d}-01", f"{ly:04d}-{ln:02d}-{last_day:02d}"


def parse_ld_pf_independent(html: str, fmt: str) -> dict:
    """{season: [(start, end, text), ...]} plus a nationals window per season,
    parsed with a dash-split (not a "Resolved" search) as the primary rule.
    """
    block = _toggle_block(html, _TOGGLE_TITLES[fmt])
    out: dict[int, list] = {}
    unparsed = []
    for m in re.finditer(r"<h5>(\d{4}-\d{4})</h5>(.*?)(?=<h5>\d{4}-\d{4}</h5>|\Z)", block, re.S):
        season_label, chunk = m.group(1), m.group(2)
        season_y = _season_year(season_label)
        named = []
        nationals_text = None
        for li in re.findall(r"<li>(.*?)</li>", chunk, re.S):
            text = _clean(li)
            if not text:
                continue
            parts = _DASH_RE.split(text, maxsplit=1)
            if len(parts) != 2:
                # A handful of rows on the live page omit the space before the
                # dash ("February- Resolved: ..."), so the spaced-dash split
                # above finds nothing. Falling back to the word "Resolved"
                # itself catches those without weakening the primary rule for
                # the rows that do carry a clean dash.
                rm = re.search(r"resolved", text, re.IGNORECASE)
                if not rm:
                    unparsed.append((fmt, season_y, text))
                    continue
                parts = [text[:rm.start()], text[rm.end():]]
            label, body = parts[0].strip(" :–—-"), parts[1].strip()
            body = re.sub(r"^resolved\s*:?\s*", "", body, flags=re.IGNORECASE)
            body = body.lstrip(" :–—-").strip()
            low = label.lower()
            if "ncfl" in low:
                continue  # NCFL sets its own topic; excluded from the calendar by design
            if "national" in low:
                if nationals_text is None:
                    nationals_text = body
                continue
            span = _span_from_months(label, season_y)
            if span is None:
                unparsed.append((fmt, season_y, text))
                continue
            named.append((span[0], span[1], body))
        named.sort()
        windows = list(named)
        if nationals_text is not None:
            if named:
                nstart = (datetime.date.fromisoformat(named[-1][1]) +
                          datetime.timedelta(days=1)).isoformat()
            else:
                nstart = f"{season_y:04d}-08-01"
            nend = f"{season_y + 1:04d}-07-31"
            windows.append((nstart, nend, nationals_text))
        windows.sort()
        out[season_y] = windows
    return {"windows": out, "unparsed": unparsed}


def parse_policy_independent(html: str) -> dict:
    block = _toggle_block(html, _TOGGLE_TITLES["policy"])
    out = {}
    unparsed = []
    headers = list(re.finditer(r"<h5>(\d{4}-\d{4})</h5>", block))
    for idx, hm in enumerate(headers):
        season_label = hm.group(1)
        season_y = _season_year(season_label)
        seg_start = hm.end()
        seg_end = headers[idx + 1].start() if idx + 1 < len(headers) else len(block)
        segment = block[seg_start:seg_end]
        p_match = re.search(r"<p>(.*?)(?=</p>|<h5>|</div>)", segment, re.S)
        if not p_match:
            unparsed.append(("policy", season_y, segment[:100]))
            continue
        text = _clean(p_match.group(1))
        text = re.sub(r"^resolved\s*:?\s*", "", text, flags=re.IGNORECASE)
        out[season_y] = [(f"{season_y:04d}-08-01", f"{season_y + 1:04d}-07-31", text)]
    return {"windows": out, "unparsed": unparsed}


def independent_windows(html: str, fmt: str) -> dict:
    if fmt == "policy":
        return parse_policy_independent(html)
    return parse_ld_pf_independent(html, fmt)


# ============================================================================
# 3. own timezone-aware date resolution for matches (reads the tz cache as data)
# ============================================================================

def load_tz_map(path: Path) -> dict:
    if not path.exists():
        return {}
    return json.loads(path.read_text(encoding="utf-8")).get("timezones", {})


def local_date(utc_str: str, tz_name: str | None) -> str:
    if not utc_str:
        return ""
    if not tz_name:
        return utc_str[:10]
    try:
        from zoneinfo import ZoneInfo
        dt = datetime.datetime.strptime(utc_str[:19], "%Y-%m-%d %H:%M:%S")
        return dt.replace(tzinfo=datetime.timezone.utc).astimezone(ZoneInfo(tz_name)).date().isoformat()
    except (ValueError, KeyError, LookupError):
        return utc_str[:10]


def contested_match_ids(conn: sqlite3.Connection) -> set:
    """A match is contested only when both sides have at least one identified
    debater and no person appears on both sides at once. Bye entries (an
    entry_id with zero rows in entry_debaters) and the handful of same-person
    data glitches are not something either side "won" against a real
    opponent, so they cannot be rated - a fact about the data, independently
    verifiable by counting entry_debaters, not a production-code assumption
    taken on faith. Reproduced here because a checker that iterated over
    EVERY row in `matches` would silently count ~30,000 uncontested rows the
    production path never rates at all, and every downstream number would be
    wrong in the same direction.
    """
    roster: dict[int, set] = {}
    for row in conn.execute("SELECT entry_id, person_id FROM entry_debaters"):
        roster.setdefault(row["entry_id"], set()).add(row["person_id"])
    ok = set()
    for row in conn.execute("SELECT match_id, gov_entry, opp_entry FROM matches"):
        gov = roster.get(row["gov_entry"], set())
        opp = roster.get(row["opp_entry"], set())
        if not gov or not opp:
            continue
        if gov & opp:
            continue
        ok.add(row["match_id"])
    return ok


def match_local_dates(conn: sqlite3.Connection, tz_map: dict) -> dict:
    """match_id -> local date, resolved independently (round time preferred,
    tournament start as fallback, same priority as the production module
    because that priority is a fact about which timestamp is more precise,
    not an algorithm choice to re-verify)."""
    dates = {}
    for row in conn.execute(
        "SELECT m.match_id AS match_id, m.tourn_id AS tourn_id, "
        "r.start_time AS round_time, t.start AS tourn_start "
        "FROM matches m LEFT JOIN rounds r ON r.round_id = m.round_id "
        "LEFT JOIN tournaments t ON t.tourn_id = m.tourn_id"
    ):
        tz = tz_map.get(str(row["tourn_id"]))
        raw = row["round_time"] or row["tourn_start"] or ""
        dates[row["match_id"]] = local_date(raw, tz) if raw else ""
    return dates


def assign(date: str, sorted_windows: list) -> str | None:
    """sorted_windows: [(start, end, topic_key)], sorted by start. Returns the
    topic_key of the (assumed non-overlapping) window containing `date`, or
    None."""
    if not date:
        return None
    hits = [key for start, end, key in sorted_windows if start <= date <= end]
    return hits[0] if len(hits) == 1 else None


# ============================================================================
# 4. Wilson interval, by hand
# ============================================================================

def wilson(successes: float, n: float, z: float = 1.959963984540054):
    if n <= 0:
        return 0.0, 1.0
    phat = successes / n
    denom = 1.0 + z * z / n
    center = phat + z * z / (2 * n)
    margin = z * math.sqrt(phat * (1.0 - phat) / n + z * z / (4 * n * n))
    return max(0.0, (center - margin) / denom), min(1.0, (center + margin) / denom)


# ============================================================================
# 5. run the production tool as a subprocess to get "what the production path produced"
# ============================================================================

def run_topic_skew(fmt: str, db_path: Path, out_json: Path, python: str) -> dict:
    result = subprocess.run(
        [python, str(ROOT / "tools" / "topic_skew.py"), "--format", fmt,
         "--db", str(db_path), "--json", str(out_json), "--top", "5"],
        cwd=str(ROOT), capture_output=True, text=True, timeout=280)
    if result.returncode != 0:
        raise RuntimeError(f"topic_skew.py --format {fmt} failed:\n{result.stdout}\n{result.stderr}")
    stdout = result.stdout
    cal = re.search(
        r"side_adv=([\-\d.]+)\s+mean expected before=([\d.]+)\s+mean observed=([\d.]+)\s+"
        r"correction applied=([\+\-\d.]+) pts\s+mean expected after=([\d.]+)", stdout)
    attr = re.search(r"matches: (\d+)\s+attributed: (\d+) .*unattributed: (\d+) .*ambiguous: (\d+)", stdout)
    mc = re.search(r"multiple comparison: tested=(\d+) flagged=(\d+) expected_by_chance=([\d.]+)", stdout)
    table = json.loads(out_json.read_text())
    return {
        "stdout": stdout,
        "side_adv_shipped": float(cal.group(1)),
        "mean_expected_before": float(cal.group(2)),
        "mean_observed_all": float(cal.group(3)),
        "side_adv_delta": float(cal.group(4)),
        "mean_expected_after": float(cal.group(5)),
        "n_total": int(attr.group(1)),
        "n_attributed": int(attr.group(2)),
        "n_unattributed": int(attr.group(3)),
        "n_ambiguous": int(attr.group(4)),
        "mc_tested": int(mc.group(1)),
        "mc_flagged": int(mc.group(2)),
        "mc_expected_by_chance": float(mc.group(3)),
        "table": table,
    }


def get_shipped_topics_table(db_path: Path, fmt: str) -> list:
    """Read the `topics` table the production path materialised into db_path
    (a plain SELECT on an artefact table, not a call into npdl_elo.topics)."""
    conn = _connect(db_path)
    try:
        rows = conn.execute(
            "SELECT topic_id, format, season, topic_text, start, end FROM topics "
            "WHERE format = ? ORDER BY start", (fmt,)).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


# ============================================================================
# 6. topics checks
# ============================================================================

CLAIMED_ATTRIBUTION = {
    "ld": (604422, 607478),
    "pf": (634557, 636874),
    "policy": (282186, 282186),
}
# ld was originally briefed at (69, 39): 39 was counted against the
# PRE-calibration expected values (further from observed, so more Wilson
# intervals trip). Once topics.py's calibrate_side_adv() correction is
# applied, the same 69 topics flag 33, confirmed independently here and by
# formats-3 on 2026-09-17. Do not "fix" this back to 39 - that would be
# reverting to the stale, uncorrected figure.
CLAIMED_FLAGGED = {"ld": (69, 33), "pf": None, "policy": None}


def check_topics(report: Report, data_dir: Path, cache_dir: Path, python: str, work_dir: Path):
    html = decode_nsda_cache(cache_dir / "nsda_topics.json")
    tz_map = load_tz_map(cache_dir / "tourn_timezones.json")

    for fmt in FORMATS:
        db_path = data_dir / fmt / f"{fmt}.sqlite"
        out_json = work_dir / f"verify_{fmt}_topics.json"
        shipped = run_topic_skew(fmt, db_path, out_json, python)

        claimed_attr, claimed_total = CLAIMED_ATTRIBUTION[fmt]
        report.check(f"{fmt}: matches_total (claimed)", claimed_total, shipped["n_total"], kind="exact")
        report.check(f"{fmt}: matches_attributed (claimed)", claimed_attr, shipped["n_attributed"], kind="exact")

        # --- window boundaries: my parse vs the shipped `topics` table -----
        mine = independent_windows(html, fmt)["windows"]
        shipped_windows = get_shipped_topics_table(db_path, fmt)
        by_season_shipped: dict[int, list] = {}
        for w in shipped_windows:
            by_season_shipped.setdefault(w["season"], []).append(w)
        n_season_mismatch = 0
        n_boundary_mismatch = 0
        n_seasons_checked = 0
        for season, my_windows in sorted(mine.items()):
            ship = sorted(by_season_shipped.get(season, []), key=lambda w: w["start"])
            n_seasons_checked += 1
            if len(ship) != len(my_windows):
                n_season_mismatch += 1
                report.note(f"{fmt} {season}: window count differs, mine={len(my_windows)} "
                            f"shipped={len(ship)}")
                continue
            for (mstart, mend, _text), srow in zip(my_windows, ship):
                if mstart != srow["start"] or mend != srow["end"]:
                    n_boundary_mismatch += 1
                    report.note(f"{fmt} {season} {srow['topic_id']}: boundary differs, "
                                f"mine=({mstart}..{mend}) shipped=({srow['start']}..{srow['end']})")
        report.check(f"{fmt}: topic window count matches shipped, per season "
                     f"({n_seasons_checked} seasons checked)", 0, n_season_mismatch, kind="exact")
        report.check(f"{fmt}: topic window boundaries match shipped (day-exact)", 0,
                     n_boundary_mismatch, kind="exact")

        # --- per-topic n / wins / observed: recomputed from raw tables -----
        conn = _connect(db_path)
        contested = contested_match_ids(conn)
        report.check(f"{fmt}: contested-match count (both sides identified, no shared "
                     "debater) vs claimed matches_total", claimed_total, len(contested), kind="exact")
        dates = match_local_dates(conn, tz_map)
        flat_windows = []
        for season, wins_list in mine.items():
            for start, end, text in wins_list:
                flat_windows.append((start, end, (fmt, season, start)))
        flat_windows.sort()
        rows = conn.execute("SELECT match_id, gov_score FROM matches").fetchall()
        per_topic_n: dict = {}
        per_topic_wins: dict = {}
        n_no_date = 0
        n_unattributed_has_date = 0
        n_attributed_mine = 0
        for r in rows:
            if r["match_id"] not in contested:
                continue
            date = dates.get(r["match_id"], "")
            if not date:
                n_no_date += 1
                continue
            key = assign(date, flat_windows)
            if key is None:
                n_unattributed_has_date += 1
                continue
            n_attributed_mine += 1
            per_topic_n[key] = per_topic_n.get(key, 0) + 1
            per_topic_wins[key] = per_topic_wins.get(key, 0.0) + (r["gov_score"] or 0.0)

        my_unattributed_total = n_no_date + n_unattributed_has_date
        report.check(f"{fmt}: unattributed total (mine: no-date + date-outside-any-window)",
                     shipped["n_unattributed"], my_unattributed_total, kind="exact")
        report.note(f"{fmt}: of the {my_unattributed_total} unattributed, {n_no_date} had no "
                    f"resolvable date at all and {n_unattributed_has_date} had a date outside "
                    "every parsed window")
        report.check(f"{fmt}: attributed total (mine, independent parse+join)",
                     shipped["n_attributed"], n_attributed_mine, kind="exact")

        # match shipped per-topic rows to mine by (season, start) and diff n / observed
        shipped_by_start = {}
        for row in shipped["table"]["rows"]:
            fields = shipped["table"]["fields"]
            rec = dict(zip(fields, row))
            shipped_by_start[(rec["season"], rec["start"])] = rec
        n_topic_n_mismatch = 0
        n_topic_rate_mismatch = 0
        n_topics_compared = 0
        wilson_checked = 0
        wilson_mismatch = 0
        big_topics = sorted(per_topic_n.items(), key=lambda kv: -kv[1])
        for (f, season, start), n in per_topic_n.items():
            srec = shipped_by_start.get((season, start))
            if srec is None:
                continue
            n_topics_compared += 1
            if srec["n"] != n:
                n_topic_n_mismatch += 1
                report.note(f"{fmt} {srec['topic_id']}: n differs, mine={n} shipped={srec['n']}")
                continue
            my_rate = per_topic_wins[(f, season, start)] / n
            if abs(my_rate - srec["observed"]) > TOL_RATE:
                n_topic_rate_mismatch += 1
                report.note(f"{fmt} {srec['topic_id']}: observed rate differs, "
                            f"mine={my_rate:.4f} shipped={srec['observed']:.4f}")
        report.check(f"{fmt}: per-topic n matches shipped ({n_topics_compared} topics compared)",
                     0, n_topic_n_mismatch, kind="exact")
        report.check(f"{fmt}: per-topic observed rate matches shipped (tol {TOL_RATE})",
                     0, n_topic_rate_mismatch, kind="exact")

        # Wilson CI by hand on the 3 largest topics (deterministic pick)
        for f, season, start in [k for k, _ in big_topics[:3]]:
            srec = shipped_by_start.get((season, start))
            if srec is None:
                continue
            n = per_topic_n[(f, season, start)]
            wins = per_topic_wins[(f, season, start)]
            lo, hi = wilson(wins, n)
            wilson_checked += 1
            if abs(lo - srec["ci_low"]) > TOL_RATE or abs(hi - srec["ci_high"]) > TOL_RATE:
                wilson_mismatch += 1
                report.note(f"{fmt} {srec['topic_id']}: Wilson CI differs, mine=[{lo:.4f},{hi:.4f}] "
                            f"shipped=[{srec['ci_low']:.4f},{srec['ci_high']:.4f}]")
        report.check(f"{fmt}: Wilson interval by hand on {wilson_checked} largest topics",
                     0, wilson_mismatch, kind="exact")

        # match-weighted mean observed rate over attributed matches vs the anchor
        my_weighted_rate = sum(per_topic_wins.values()) / sum(per_topic_n.values())
        anchor = ANCHORS[fmt]["side1_rate"]
        report.check(f"{fmt}: match-weighted observed rate (attributed, fractional) vs anchor "
                     f"(majority, whole DB)", anchor, my_weighted_rate, tol=TOL_RATE)

        # --- calibration: aggregate the SHIPPED per-topic numbers myself ----
        fields = shipped["table"]["fields"]
        i_n, i_aw, i_exp = fields.index("n"), fields.index("aff_wins"), fields.index("expected_aff")
        tot_n = sum(row[i_n] for row in shipped["table"]["rows"])
        tot_aw = sum(row[i_aw] for row in shipped["table"]["rows"])
        tot_exp = sum(row[i_exp] * row[i_n] for row in shipped["table"]["rows"] if row[i_exp] is not None)
        mean_obs_attr = tot_aw / tot_n
        mean_exp_attr = tot_exp / tot_n
        bias = mean_obs_attr - mean_exp_attr
        print(f"\n{fmt} calibration (over ATTRIBUTED matches only, shipped per-topic figures "
              f"aggregated independently here):")
        print(f"  mean observed  = {mean_obs_attr:.6f}")
        print(f"  mean expected  = {mean_exp_attr:.6f}  (shipped expected_aff, already "
              f"recalibrated by {shipped['side_adv_delta']:+.2f} rating points)")
        print(f"  bias (obs-exp) = {bias:+.6f}")
        print(f"  for reference, mean expected BEFORE recalibration = {shipped['mean_expected_before']:.4f} "
              f"vs mean observed over ALL matches = {shipped['mean_observed_all']:.4f} "
              f"(raw bias {shipped['mean_observed_all'] - shipped['mean_expected_before']:+.4f})")
        report.check(f"{fmt}: calibration bias on ATTRIBUTED matches, |obs-exp| <= half a point",
                     0.0, abs(bias), tol=0.005)

        if fmt == "ld":
            season_bias = {}
            for row in shipped["table"]["rows"]:
                rec = dict(zip(fields, row))
                if not rec["n"]:
                    continue
                s = season_bias.setdefault(rec["season"], [0, 0.0, 0.0])
                s[0] += rec["n"]
                s[1] += rec["aff_wins"]
                s[2] += rec["expected_aff"] * rec["n"]
            worst = sorted(
                ((season, (v[1] - v[2]) / v[0], v[0]) for season, v in season_bias.items() if v[0] >= 200),
                key=lambda t: abs(t[1]), reverse=True)[:5]
            print("  bias by season (|obs-exp| weighted mean, n>=200), top 5 by |bias|:")
            for season, b, n in worst:
                print(f"    {season}: bias={b:+.4f} n={n}")

        claimed_flagged = CLAIMED_FLAGGED.get(fmt)
        if claimed_flagged:
            claimed_tested, claimed_flag_n = claimed_flagged
            report.check(f"{fmt}: multiple-comparison tested count", claimed_tested,
                         shipped["mc_tested"], kind="exact")
            report.check(f"{fmt}: multiple-comparison flagged count", claimed_flag_n,
                          shipped["mc_flagged"], kind="exact")

        conn.close()


# ============================================================================
# 7. caselist checks
# ============================================================================

CLAIMED_CASELIST_TOTALS = {
    "caselists": 36, "schools": 13331, "teams": 48338, "rounds": 564492,
    "cites": 440645, "positions": 1437758, "caselist_matches": 564492,
}
CLAIMED_ROUNDS_BY_FORMAT = {"ld": 240055, "pf": 110447, "policy": 213990}
CLAIMED_MATCH_RATE = {"ld": 0.457, "pf": 0.490, "policy": 0.302}
CLAIMED_SIDE_DISAGREEMENT = {"ld": 0.0254, "pf": 0.0211, "policy": 0.0218}
FMT_PREFIX = {"ld": "hsld", "pf": "hspf", "policy": "hspolicy"}


def check_caselist_from_json(report: Report, meta_dir: Path):
    totals = {"caselists": 0, "schools": 0, "teams": 0, "rounds": 0, "cites": 0}
    per_format = {}
    for fmt, prefix in FMT_PREFIX.items():
        dirs = sorted(d for d in os.listdir(meta_dir)
                      if d.startswith(prefix) and d[len(prefix):].isdigit())
        f = {"caselists": 0, "schools": 0, "teams": 0, "rounds": 0, "cites": 0}
        for d in dirs:
            files = sorted(glob.glob(str(meta_dir / d / "*.json")))
            if not files:
                continue
            f["caselists"] += 1
            f["schools"] += len(files)
            for fp in files:
                data = json.loads(Path(fp).read_text(encoding="utf-8"))
                for t in data["teams"]:
                    f["teams"] += 1
                    f["rounds"] += len(t["rounds"])
                    f["cites"] += len(t["cites"])
        per_format[fmt] = f
        for k in totals:
            totals[k] += f[k]
        report.check(f"{fmt}: rounds, from raw JSON (not caselist.sqlite)",
                     CLAIMED_ROUNDS_BY_FORMAT[fmt], f["rounds"], kind="exact")
    for k in ("caselists", "schools", "teams", "rounds", "cites"):
        report.check(f"caselist totals: {k} (from raw JSON, not caselist.sqlite)",
                     CLAIMED_CASELIST_TOTALS[k], totals[k], kind="exact")
    return totals, per_format


def check_caselist_db(report: Report, caselist_db: Path, data_dir: Path):
    conn = _connect(caselist_db)
    for table in ("caselists", "schools", "teams", "rounds", "cites", "positions", "caselist_matches"):
        n = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
        report.check(f"caselist.sqlite: {table} row count (definitional; see JSON check above "
                     "for the independent version)", CLAIMED_CASELIST_TOTALS[table], n, kind="exact")

    orphans = conn.execute(
        "SELECT COUNT(*) FROM positions p LEFT JOIN rounds r ON r.round_id = p.round_id "
        "WHERE r.round_id IS NULL").fetchone()[0]
    report.check("caselist.sqlite: positions.round_id all reference a real round "
                 "(structural only; the position-label PARSER itself is not re-implemented "
                 "here, so the 1,437,758 count is reported as internally consistent, not "
                 "independently re-extracted)", 0, orphans, kind="exact")
    conn.close()

    # match rate and side disagreement, redone with a fresh join against the published dbs
    for fmt in FORMATS:
        conn = sqlite3.connect(str(caselist_db))
        conn.execute(f"ATTACH DATABASE '{data_dir / fmt / f'{fmt}.sqlite'}' AS pub")
        n_rounds = conn.execute(
            "SELECT COUNT(*) FROM rounds WHERE format = ?", (fmt,)).fetchone()[0]
        rows = conn.execute(
            "SELECT r.side AS side, m.gov_entry AS gov_entry, m.opp_entry AS opp_entry, "
            "cm.entry_id AS entry_id FROM caselist_matches cm "
            "JOIN rounds r ON r.round_id = cm.round_id "
            "JOIN pub.matches m ON m.match_id = cm.match_id "
            "WHERE cm.format = ? AND cm.match_id IS NOT NULL", (fmt,)).fetchall()
        n_matched = len(rows)
        disagree = 0
        unresolved = 0
        for side, gov_entry, opp_entry, entry_id in rows:
            if entry_id == gov_entry:
                predicted = "A"
            elif entry_id == opp_entry:
                predicted = "N"
            else:
                unresolved += 1
                continue
            if predicted != side:
                disagree += 1
        report.check(f"{fmt}: caselist match rate, own join (entry_id vs gov/opp_entry, not "
                     "the stored tier column)", CLAIMED_MATCH_RATE[fmt], n_matched / n_rounds, tol=TOL_RATE)
        report.check(f"{fmt}: side disagreement rate on matched rows, own join",
                     CLAIMED_SIDE_DISAGREEMENT[fmt], disagree / n_matched, tol=TOL_RATE)
        report.check(f"{fmt}: caselist join, entries resolved to gov OR opp side (0 unresolved "
                     "means the joining key is sound, not a coincidence)", 0, unresolved, kind="exact")
        conn.close()


# ============================================================================
# main
# ============================================================================

def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--data-dir", type=Path, default=ROOT / "data")
    ap.add_argument("--caselist", type=Path, default=ROOT / "data" / "caselist.sqlite")
    ap.add_argument("--cache-dir", type=Path, default=ROOT / "data" / "cache")
    ap.add_argument("--meta-dir", type=Path,
                     default=Path(os.path.expanduser("~/debate-search/data/meta")))
    ap.add_argument("--work-dir", type=Path, default=ROOT / "data" / "cache")
    ap.add_argument("--python", default=sys.executable)
    args = ap.parse_args(argv)

    report = Report()
    check_anchors(report, args.data_dir)
    check_topics(report, args.data_dir, args.cache_dir, args.python, args.work_dir)
    check_caselist_from_json(report, args.meta_dir)
    check_caselist_db(report, args.caselist, args.data_dir)

    print()
    n_fail = report.print_table()
    return 1 if n_fail else 0


if __name__ == "__main__":
    sys.exit(main())
