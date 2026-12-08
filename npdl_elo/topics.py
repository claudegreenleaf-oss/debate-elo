"""Topic calendar and skew: which resolutions ran when, and whether side 1 won
that resolution more than the ratings already predicted.

LD topics change every two months (then monthly from January), PF monthly or
bimonthly, policy once a season - so a topic that ran for a single month can be
lopsided in a way a season-long policy resolution hides. This module builds a
calendar of every published resolution, lines each round's own date up with the
window it falls in, and measures the gap between the observed side-1 win rate
and what the engine's own ratings already expected.

The calendar comes from the NSDA's own historical topics page, fetched once and
cached - see `fetch_nsda_cache`. Nothing here makes a network call; `tools/
topic_skew.py` is the one entry point that may, and only when the cache is
missing.
"""
from __future__ import annotations

import base64
import calendar
import datetime
import gzip
import html as html_lib
import json
import math
import re
import sqlite3
import urllib.request
from dataclasses import dataclass
from pathlib import Path

from . import config
from .ratings import (EloParams, load_leagues, load_matches, load_schools,
                      load_speaks, run_elo)

NSDA_TOPICS_URL = "https://www.speechanddebate.org/topics/"
CACHE_NAME = "nsda_topics.json"

# The three "Past Topics" accordions on the page, in the order they appear.
# Each block runs from its own <h5 class="et_pb_toggle_title"> title to the
# next one, so the boundary is found structurally rather than by hardcoding
# what follows - the page has reordered sections before this project existed
# and may again.
_TOGGLE_TITLES = {
    "ld": "Past Topics - Lincoln-Douglas Debate",
    "pf": "Past Topics - Public Forum Debate",
    "policy": "Past Topics - Policy Debate",
}

_MONTHS = ["january", "february", "march", "april", "may", "june", "july",
           "august", "september", "october", "november", "december"]
_MONTH_NUM = {m: i + 1 for i, m in enumerate(_MONTHS)}
_MONTH_RE = re.compile(r"\b(" + "|".join(_MONTHS) + r")\b", re.IGNORECASE)


# --- fetch + cache -----------------------------------------------------------

def cache_path() -> Path:
    return config.CACHE / CACHE_NAME


def fetch_nsda_cache(dest: Path | None = None, force: bool = False) -> Path:
    """Fetch the NSDA topics page once and cache the raw HTML.

    Never re-fetches when the cache already exists, unless `force` is passed
    explicitly - the whole point of caching a page whose oldest rows date to
    1927 is that it does not need asking again every run. The cache carries
    its own provenance (source URL, fetch date) so a reader never has to trust
    that the file next to it is what it claims to be.
    """
    dest = dest or cache_path()
    if dest.exists() and not force:
        return dest
    with urllib.request.urlopen(NSDA_TOPICS_URL, timeout=30) as resp:  # noqa: S310
        raw = resp.read()
    dest.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "source_url": NSDA_TOPICS_URL,
        "fetched_at": datetime.date.today().isoformat(),
        "html_gzip_b64": base64.b64encode(gzip.compress(raw)).decode("ascii"),
    }
    dest.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return dest


def load_cached_html(path: Path | None = None) -> tuple[str, dict]:
    """Return (html_text, meta) from a cache file written by `fetch_nsda_cache`."""
    path = path or cache_path()
    payload = json.loads(path.read_text(encoding="utf-8"))
    raw = gzip.decompress(base64.b64decode(payload["html_gzip_b64"]))
    return raw.decode("utf-8", errors="replace"), {
        "source_url": payload.get("source_url"),
        "fetched_at": payload.get("fetched_at"),
    }


# --- parsing -------------------------------------------------------------

@dataclass(frozen=True)
class TopicWindow:
    topic_id: str
    format: str
    season: int          # the year the season starts, per config.season_of
    topic_text: str
    start: str            # YYYY-MM-DD, inclusive
    end: str              # YYYY-MM-DD, inclusive
    source: str


def _toggle_block(html: str, title: str) -> str:
    """The content of one "Past Topics" accordion, by title.

    Bounded by the next toggle's own title heading rather than a fixed offset,
    so a reordering of the page's sections does not silently truncate or merge
    two formats' topics.
    """
    marker = f">{title}<"
    i = html.find(marker)
    if i < 0:
        raise ValueError(f"NSDA topics page: toggle not found: {title!r}")
    content_marker = '<div class="et_pb_toggle_content clearfix">'
    ci = html.find(content_marker, i)
    if ci < 0:
        raise ValueError(f"NSDA topics page: no content div after {title!r}")
    start = ci + len(content_marker)
    j = html.find('<h5 class="et_pb_toggle_title"', start)
    return html[start: j if j >= 0 else len(html)]


def _season_chunks(block: str):
    """Yield (season_label, chunk) for each `<h5>YYYY-YYYY</h5>` section."""
    marks = list(re.finditer(r"<h5>(\d{4}-\d{4})</h5>", block))
    for idx, m in enumerate(marks):
        start = m.end()
        end = marks[idx + 1].start() if idx + 1 < len(marks) else len(block)
        yield m.group(1), block[start:end]


def _season_year(label: str) -> int:
    return int(label.split("-")[0])


def _month_year_for(month_num: int, season_y: int,
                     prev: tuple[int, int] | None) -> int:
    """Which calendar year a named month belongs to within a season.

    A season labelled "2025-2026" runs August 2025 to July 2026: a month from
    August to December is in the first calendar year, January to July the
    second. A multi-month span ("December/January/February") can cross that
    boundary mid-label, so later months are resolved relative to the one
    before them, not independently from the season label alone.
    """
    if prev is None:
        return season_y if month_num >= 8 else season_y + 1
    prev_num, prev_year = prev
    return prev_year + 1 if month_num < prev_num else prev_year


def _parse_period_label(label: str, season_y: int) -> tuple[str, str, str] | None:
    """(start, end, period_code) from a free-text period label, or None.

    Deliberately reads whichever month names appear, in order, rather than a
    table of the five or six standard slots - the source uses "September/
    October", "October/November", "December/January/February" and single
    months depending on the era, and a hardcoded table silently drops whatever
    it does not expect instead of parsing it.
    """
    months = _MONTH_RE.findall(label)
    if not months:
        return None
    resolved: list[tuple[int, int]] = []
    for mo in months:
        n = _MONTH_NUM[mo.lower()]
        y = _month_year_for(n, season_y, resolved[-1] if resolved else None)
        resolved.append((n, y))
    (first_n, first_y), (last_n, last_y) = resolved[0], resolved[-1]
    last_day = calendar.monthrange(last_y, last_n)[1]
    start = f"{first_y:04d}-{first_n:02d}-01"
    end = f"{last_y:04d}-{last_n:02d}-{last_day:02d}"
    code = "".join(_MONTHS[n - 1][:3] for n, _ in resolved)
    return start, end, code


def _is_nationals(label: str) -> bool:
    l = label.lower()
    return "national" in l and "ncfl" not in l


def _is_ncfl(label: str) -> bool:
    return "ncfl" in label.lower()


_TAG_RE = re.compile(r"<[^>]+>")
_TRAILING_SEP_RE = re.compile(r"[\s:\u2013\u2014-]+$")
_LEADING_SEP_RE = re.compile(r"^[\s:\u2013\u2014-]+")


def _clean(text: str) -> str:
    return re.sub(r"\s+", " ", html_lib.unescape(_TAG_RE.sub("", text))).strip()


def parse_ld_pf(block: str, fmt: str, source: str) -> tuple[list[TopicWindow], list[dict], list[dict]]:
    """Parse an LD or PF "Past Topics" block into windows.

    Returns (windows, excluded, unparsed). `excluded` is NCFL rows: the
    National Catholic Forensic League sets its own topic for its own
    Nationals, the page includes it as a footnoted aside, and it would
    otherwise overlap the NSDA Nationals window for the same dates with no way
    to tell from Tabroom which one a given tournament actually ran - so it is
    left out of the calendar rather than guessed. `unparsed` is anything that
    was neither a month-bearing label nor a Nationals-style one; on this page
    that is a handful of stray empty `<li>` elements, recorded rather than
    silently dropped.
    """
    windows: list[TopicWindow] = []
    excluded: list[dict] = []
    unparsed: list[dict] = []
    for season_label, chunk in _season_chunks(block):
        season_y = _season_year(season_label)
        li_items = re.findall(r"<li>(.*?)</li>", chunk, re.S)
        month_rows: list[tuple[str, str, str, str, str]] = []
        nationals_text: str | None = None
        for raw_li in li_items:
            li_text = _clean(raw_li)
            if not li_text:
                continue
            m = re.search(r"resolved", li_text, re.IGNORECASE)
            if m:
                raw_label, raw_text = li_text[:m.start()], li_text[m.end():]
            else:
                # A few Nationals rows skip the word "Resolved" and go
                # straight from the tournament name to the text, still
                # dash-separated - fall back to that split.
                parts = re.split(r"\s[\u2013\u2014-]\s", li_text, maxsplit=1)
                if len(parts) != 2:
                    unparsed.append({"format": fmt, "season": season_y,
                                      "raw": li_text,
                                      "reason": "no 'Resolved' marker or dash"})
                    continue
                raw_label, raw_text = parts
            label = _TRAILING_SEP_RE.sub("", raw_label)
            text = _LEADING_SEP_RE.sub("", raw_text).strip()
            if _is_ncfl(label):
                excluded.append({"format": fmt, "season": season_y, "label": label,
                                  "reason": "NCFL sets its own topic"})
                continue
            if _is_nationals(label):
                if nationals_text is not None:
                    unparsed.append({"format": fmt, "season": season_y, "raw": li_text,
                                      "reason": "duplicate Nationals entry"})
                    continue
                nationals_text = text
                continue
            parsed = _parse_period_label(label, season_y)
            if parsed is None:
                unparsed.append({"format": fmt, "season": season_y, "raw": li_text,
                                  "reason": "no month name or Nationals keyword"})
                continue
            start, end, code = parsed
            month_rows.append((start, end, code, text, label))
        month_rows.sort()
        for start, end, code, text, label in month_rows:
            windows.append(TopicWindow(
                topic_id=f"{fmt}-{season_y}-{code}", format=fmt, season=season_y,
                topic_text=text, start=start, end=end, source=source))
        if nationals_text is not None:
            # Nationals is the residual: whatever the season's last named
            # window did not cover, through the end of the debate season
            # (season boundaries run August to July - config.season_of).
            if month_rows:
                last_end = max(r[1] for r in month_rows)
                nstart = (datetime.date.fromisoformat(last_end)
                          + datetime.timedelta(days=1)).isoformat()
            else:
                nstart = f"{season_y:04d}-08-01"
            nend = f"{season_y + 1:04d}-07-31"
            windows.append(TopicWindow(
                topic_id=f"{fmt}-{season_y}-nationals", format=fmt, season=season_y,
                topic_text=nationals_text, start=nstart, end=nend, source=source))
    return windows, excluded, unparsed


def parse_policy(block: str, source: str) -> tuple[list[TopicWindow], list[dict]]:
    """Parse the Policy "Past Topics" block: one resolution per season."""
    windows: list[TopicWindow] = []
    unparsed: list[dict] = []
    for season_label, chunk in _season_chunks(block):
        season_y = _season_year(season_label)
        # The oldest row on the live page (1927-1928) is missing its closing
        # </p>, so the terminator is whichever of </p>, the next <h5>, or the
        # enclosing </div> comes first, not just </p>.
        paras = re.findall(r"<p>(.*?)(?=</p>|<h5>|</div>)", chunk, re.S)
        found = False
        for raw_p in paras:
            text = _clean(raw_p)
            m = re.search(r"resolved", text, re.IGNORECASE)
            if not m:
                continue
            topic_text = _LEADING_SEP_RE.sub("", text[m.end():]).strip()
            windows.append(TopicWindow(
                topic_id=f"policy-{season_y}-season", format="policy", season=season_y,
                topic_text=topic_text, start=f"{season_y:04d}-08-01",
                end=f"{season_y + 1:04d}-07-31", source=source))
            found = True
            break
        if not found:
            unparsed.append({"format": "policy", "season": season_y,
                              "raw": chunk[:120], "reason": "no 'Resolved' paragraph"})
    return windows, unparsed


def parse_calendar(html: str, source: str) -> dict:
    """Every format's topic windows, parsed from one cached HTML page.

    Returns {"windows": [TopicWindow, ...], "excluded": [...], "unparsed": [...]}.
    Raises if a whole format yields zero windows - that means the page's
    structure changed under the parser, not that a season is missing, and a
    silently empty calendar for an entire format is worse than a loud failure.
    """
    ld_windows, ld_excluded, ld_unparsed = parse_ld_pf(
        _toggle_block(html, _TOGGLE_TITLES["ld"]), "ld", source)
    pf_windows, pf_excluded, pf_unparsed = parse_ld_pf(
        _toggle_block(html, _TOGGLE_TITLES["pf"]), "pf", source)
    policy_windows, policy_unparsed = parse_policy(
        _toggle_block(html, _TOGGLE_TITLES["policy"]), source)

    windows = ld_windows + pf_windows + policy_windows
    for fmt, ws in (("ld", ld_windows), ("pf", pf_windows), ("policy", policy_windows)):
        if not ws:
            raise ValueError(f"NSDA topics page: parsed zero windows for {fmt!r}; "
                              "the page structure likely changed")
    _check_no_overlaps(windows)
    return {
        "windows": windows,
        "excluded": ld_excluded + pf_excluded,
        "unparsed": ld_unparsed + pf_unparsed + policy_unparsed,
    }


def _check_no_overlaps(windows: list[TopicWindow]) -> None:
    """Fail loudly if the calendar itself contains overlapping windows.

    Real NSDA data partitions cleanly (checked against the full 1927-2026
    history at parse time); an overlap here means a parsing bug, not a fact
    about debate topics, and would otherwise show up downstream as silent
    double-counted or arbitrarily-chosen attribution.
    """
    by_fs: dict[tuple[str, int], list[TopicWindow]] = {}
    for w in windows:
        by_fs.setdefault((w.format, w.season), []).append(w)
    for (fmt, season), ws in by_fs.items():
        ws = sorted(ws, key=lambda w: w.start)
        for a, b in zip(ws, ws[1:]):
            if a.end >= b.start:
                raise ValueError(
                    f"overlapping topic windows in {fmt} {season}: "
                    f"{a.topic_id} ({a.start}..{a.end}) vs "
                    f"{b.topic_id} ({b.start}..{b.end})")


# --- database --------------------------------------------------------------

TOPICS_SCHEMA = """
CREATE TABLE IF NOT EXISTS topics (
    topic_id   TEXT PRIMARY KEY,
    format     TEXT,
    season     INTEGER,
    topic_text TEXT,
    start      TEXT,
    end        TEXT,
    source     TEXT
);
"""


def ensure_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(TOPICS_SCHEMA)


def materialize(conn: sqlite3.Connection, fmt: str, windows: list[TopicWindow]) -> int:
    """Write this format's topic calendar into the database, replacing what was there.

    Scoped to `fmt` so re-running one format's build never touches rows a
    sibling package materialised for another - each per-format database is
    only ever asked about its own format anyway, but the delete is scoped in
    case a shared database is ever used for testing.
    """
    ensure_schema(conn)
    conn.execute("DELETE FROM topics WHERE format = ?", (fmt,))
    conn.executemany(
        "INSERT INTO topics (topic_id, format, season, topic_text, start, end, source)"
        " VALUES (?,?,?,?,?,?,?)",
        [(w.topic_id, w.format, w.season, w.topic_text, w.start, w.end, w.source)
         for w in windows if w.format == fmt])
    conn.commit()
    return len([w for w in windows if w.format == fmt])


def load_windows(conn: sqlite3.Connection, fmt: str) -> list[TopicWindow]:
    ensure_schema(conn)
    return [TopicWindow(**dict(r)) for r in conn.execute(
        "SELECT topic_id, format, season, topic_text, start, end, source"
        " FROM topics WHERE format = ? ORDER BY start", (fmt,))]


# --- attribution -------------------------------------------------------------

TOURN_TZ_CACHE_NAME = "tourn_timezones.json"


def tourn_tz_cache_path() -> Path:
    return config.CACHE / TOURN_TZ_CACHE_NAME


def load_tourn_timezones() -> dict[str, str]:
    """`{tourn_id (str): IANA zone name}`, from `tools/build_tourn_timezones.py`.

    Empty (not an error) if the cache has not been built yet - callers fall
    back to treating a date as already-local, same as before this existed.
    """
    path = tourn_tz_cache_path()
    if not path.exists():
        return {}
    return json.loads(path.read_text(encoding="utf-8")).get("timezones", {})


def _to_local_date(utc_str: str, tz_name: str | None) -> str:
    """The calendar date `utc_str` (Tabroom's stored "YYYY-MM-DD HH:MM:SS")
    falls on in `tz_name`, given the value is UTC.

    Confirmed, not assumed: a tournament whose own `timezone` field is
    "America/New_York" has round 1 stored as "13:00:00" on a day that was
    EDT (UTC-4) - 09:00 local, a plausible first-round time; read as local
    time directly it would be 1pm, an implausible time to START a one-day
    tournament with five more rounds after it. Confirmed independently
    against a west-coast tournament by `w2-formats` (16:00 stored, 09:00
    Pacific). Round times are otherwise unusable for month-boundary topics:
    a Friday-evening Pacific round can carry Saturday's UTC date, which
    matters exactly when that boundary is also a topic boundary.

    Falls back to the naive date (no conversion) when `tz_name` is unknown or
    invalid - the caller counts how often that happens.
    """
    if not utc_str:
        return ""
    if not tz_name:
        return utc_str[:10]
    try:
        from zoneinfo import ZoneInfo
        dt = datetime.datetime.strptime(utc_str[:19], "%Y-%m-%d %H:%M:%S")
        local = dt.replace(tzinfo=datetime.timezone.utc).astimezone(ZoneInfo(tz_name))
        return local.date().isoformat()
    except (ValueError, KeyError, LookupError):
        return utc_str[:10]


def match_dates(conn: sqlite3.Connection,
                 tz_map: dict[str, str] | None = None) -> tuple[dict[int, str], dict[str, int]]:
    """The best available LOCAL date for each match, and how it was resolved.

    Rounds carry Tabroom's own per-round `start_time` for 99%+ of rounds
    across LD/PF/policy, which is what actually lines a multi-day tournament
    up against a topic boundary - the tournament's start date alone would put
    every one of its rounds on one side of a boundary it may straddle. But
    that timestamp is UTC (see `_to_local_date`), so it is converted using
    the tournament's own timezone before the date is taken; a tournament
    whose timezone was not recovered (see `load_tourn_timezones`) falls back
    to the naive UTC-as-local date, same as before timezone conversion
    existed here.

    Returns `(dates, resolution_counts)`. `resolution_counts` keys:
    `round_converted`, `round_no_tz`, `tournament_converted`,
    `tournament_no_tz`, `no_date` - report these, per `w2-formats`' request to
    count how often each path was taken.
    """
    tz_map = tz_map if tz_map is not None else load_tourn_timezones()
    rows = conn.execute("""
        SELECT m.match_id AS match_id, m.tourn_id AS tourn_id,
               r.start_time AS round_time, t.start AS tourn_start
        FROM matches m
        LEFT JOIN rounds r ON r.round_id = m.round_id
        LEFT JOIN tournaments t ON t.tourn_id = m.tourn_id
    """)
    dates: dict[int, str] = {}
    counts = {"round_converted": 0, "round_no_tz": 0, "tournament_converted": 0,
              "tournament_no_tz": 0, "no_date": 0}
    for row in rows:
        tz = tz_map.get(str(row["tourn_id"]))
        raw = row["round_time"] or ""
        if raw:
            dates[row["match_id"]] = _to_local_date(raw, tz)
            counts["round_converted" if tz else "round_no_tz"] += 1
            continue
        raw = row["tourn_start"] or ""
        if raw:
            dates[row["match_id"]] = _to_local_date(raw, tz)
            counts["tournament_converted" if tz else "tournament_no_tz"] += 1
            continue
        dates[row["match_id"]] = ""
        counts["no_date"] += 1
    return dates, counts


def assign_topic(date: str, sorted_windows: list[TopicWindow]) -> tuple[str | None, bool]:
    """(topic_id, ambiguous) for one date against a format's sorted windows.

    Attribution rule: a match belongs to the topic whose window contains its
    OWN round's date (see `match_dates`); where a tournament's rounds fall on
    both sides of a boundary, each round is attributed separately by its own
    date rather than the whole tournament being pushed to one side. A date
    matching more than one window is `ambiguous` (should not happen against
    the real NSDA calendar - `_check_no_overlaps` already guards it at parse
    time - but a caller building its own windows, e.g. in a test, can still
    construct one, and reporting it beats picking an end and calling it fact).
    A date matching no window is unattributed: `(None, False)`.
    """
    if not date:
        return None, False
    hits = [w.topic_id for w in sorted_windows if w.start <= date <= w.end]
    if len(hits) > 1:
        return None, True
    return (hits[0], False) if hits else (None, False)


# --- statistics --------------------------------------------------------------

def wilson_interval(successes: float, n: float, z: float = 1.959963984540054) -> tuple[float, float]:
    """Wilson score interval on a proportion, at the given z (default 95%).

    Covers the OBSERVED side-1 win rate `successes / n`, treating each match
    as one trial at its fractional ballot share (a 2-1 panel counts as two
    thirds of a win, matching how this codebase reports win_pct everywhere
    else). That slightly understates the true uncertainty on a split-panel
    match, which really carries more information than a single coin flip -
    but it is the standard treatment of a fractional proportion and the same
    approximation every other rate in this codebase already makes.
    """
    if n <= 0:
        return 0.0, 1.0
    phat = successes / n
    denom = 1.0 + z * z / n
    center = phat + z * z / (2 * n)
    margin = z * math.sqrt(phat * (1.0 - phat) / n + z * z / (4 * n * n))
    lo = (center - margin) / denom
    hi = (center + margin) / denom
    return max(0.0, lo), min(1.0, hi)


def _month_bucket(date: str, window: TopicWindow) -> str:
    """The bucket a date falls into within a topic's life: calendar month for
    a window longer than ~6 weeks, ISO week for a one-month window (most PF
    monthly topics) - a monthly bucket on a 4-week topic would be one bucket.
    """
    span_days = (datetime.date.fromisoformat(window.end)
                 - datetime.date.fromisoformat(window.start)).days
    d = datetime.date.fromisoformat(date)
    if span_days > 45:
        return f"{d.year:04d}-{d.month:02d}"
    iso = d.isocalendar()
    return f"{iso[0]:04d}-W{iso[1]:02d}"


@dataclass
class TopicStats:
    window: TopicWindow
    n: int = 0
    aff_wins: float = 0.0
    expected_aff: float = 0.0
    prelim_n: int = 0
    prelim_aff_wins: float = 0.0
    prelim_expected: float = 0.0
    elim_n: int = 0
    elim_aff_wins: float = 0.0
    elim_expected: float = 0.0
    by_month: dict = None  # bucket -> [n, aff_wins, expected]

    def __post_init__(self):
        if self.by_month is None:
            self.by_month = {}


def _recalibrate_expected(expected_orig: float, delta: float, scale: float = 400.0) -> float:
    """`expected_orig` (from `Pred.expected`) as it would read if `side_adv` had
    been `delta` points higher, holding the match's own rating gap fixed.

    Closed-form inverse-then-forward of `ratings.expected`: that function is
    `1/(1+10**((r_opp-r_gov-side_adv)/scale))`, so `expected_orig` alone
    determines `10**((r_opp-r_gov-side_adv0)/scale)` as `1/expected_orig - 1`,
    and shifting `side_adv0` by `delta` multiplies that quantity by
    `10**(-delta/scale)`. This needs neither the raw ratings nor a second Elo
    replay - only the probability the engine already produced.
    """
    if expected_orig <= 0.0:
        return 0.0
    if expected_orig >= 1.0:
        return 1.0
    odds = (1.0 / expected_orig - 1.0) * 10.0 ** (-delta / scale)
    return 1.0 / (1.0 + odds)


def calibrate_side_adv(preds: list, tol: float = 1e-5, max_iter: int = 60) -> float:
    """The additional side_adv (rating points) that zeroes this dataset's own
    aggregate gap between mean predicted and mean observed side-1 rate.

    A per-format `elo_params.json` is tuned once and can go stale against a
    database that is later rebuilt or re-cleaned with a different tournament
    population; when it does, `expected` is a constant amount too high or too
    low for EVERY match, and topic-level skew then measures that constant, not
    the topics. The engine's own aggregate prediction should reproduce its own
    aggregate outcome - if it does not, this finds the shift that makes it,
    monotonic in `delta` (see `_recalibrate_expected`) so bisection applies.

    See the report to the lead / w2-formats for when this fired: LD needed a
    +15-point correction against the 2026-09 rebuild (elo_params.json ships
    side_adv=-10, stale against that database); PF and policy needed under a
    point and are effectively unchanged.
    """
    n = len(preds)
    if not n:
        return 0.0
    target = sum(p.actual for p in preds) / n
    lo, hi = -300.0, 300.0
    for _ in range(max_iter):
        mid = (lo + hi) / 2.0
        got = sum(_recalibrate_expected(p.expected, mid) for p in preds) / n
        if got < target:
            lo = mid
        else:
            hi = mid
        if hi - lo < tol:
            break
    return (lo + hi) / 2.0


def compute_stats(conn: sqlite3.Connection, fmt: str, params: EloParams,
                   windows: list[TopicWindow] | None = None) -> dict:
    """The full skew analysis for one format.

    Runs the engine's own Elo replay to get each match's pre-round win
    probability (`Pred.expected`) - "expected" here means what the ratings
    already say, not a fresh model - and compares it against the observed
    result, per topic. See RATING_NOTES in enrich.py for the plain-language
    version of every number this returns.

    Before that comparison, the whole dataset's `side_adv` is recalibrated
    (see `calibrate_side_adv`) so the model's own OVERALL predicted side-1
    rate matches its OVERALL observed rate exactly. Without this, a stale
    `side_adv` in `elo_params.json` (tuned against an earlier build of the
    database) would show up as the SAME roughly-constant skew on every topic -
    a model artifact, not a topic effect - and the large-n topics would clear
    a significance test first purely because they have the least noise on
    that same constant error. `calibration` in the return value reports the
    correction applied and is never silent about it.
    """
    windows = windows if windows is not None else load_windows(conn, fmt)
    sorted_windows = sorted(windows, key=lambda w: w.start)
    by_id = {w.topic_id: w for w in sorted_windows}
    dates, date_resolution = match_dates(conn)

    matches = load_matches(conn)
    if not matches:
        raise ValueError(f"no matches loaded for format {fmt!r}; run `build` first")
    _state, preds = run_elo(matches, params, schools=load_schools(conn),
                            leagues=load_leagues(conn), speaks=load_speaks(conn))

    n_preds = len(preds)
    expected_before = sum(p.expected for p in preds) / n_preds if n_preds else None
    observed_overall = sum(p.actual for p in preds) / n_preds if n_preds else None
    delta = calibrate_side_adv(preds)
    expected_after = (sum(_recalibrate_expected(p.expected, delta) for p in preds) / n_preds
                       if n_preds else None)
    calibration = {
        "side_adv_shipped": params.side_adv, "side_adv_delta": round(delta, 3),
        "mean_expected_before": round(expected_before, 4) if expected_before is not None else None,
        "mean_expected_after": round(expected_after, 4) if expected_after is not None else None,
        "mean_observed": round(observed_overall, 4) if observed_overall is not None else None,
    }

    stats: dict[str, TopicStats] = {tid: TopicStats(window=w) for tid, w in by_id.items()}
    n_unattributed = 0
    n_ambiguous = 0
    n_total = 0
    for p in preds:
        n_total += 1
        exp = _recalibrate_expected(p.expected, delta)
        date = dates.get(p.match.match_id, "")
        topic_id, ambiguous = assign_topic(date, sorted_windows)
        if ambiguous:
            n_ambiguous += 1
            continue
        if topic_id is None:
            n_unattributed += 1
            continue
        st = stats[topic_id]
        st.n += 1
        st.aff_wins += p.actual
        st.expected_aff += exp
        if p.match.is_elim:
            st.elim_n += 1
            st.elim_aff_wins += p.actual
            st.elim_expected += exp
        else:
            st.prelim_n += 1
            st.prelim_aff_wins += p.actual
            st.prelim_expected += exp
        bucket = _month_bucket(date, by_id[topic_id])
        row = st.by_month.setdefault(bucket, [0, 0.0, 0.0])
        row[0] += 1
        row[1] += p.actual
        row[2] += exp

    return {
        "stats": stats,
        "calibration": calibration,
        "n_total": n_total,
        "n_unattributed": n_unattributed,
        "n_ambiguous": n_ambiguous,
        "date_resolution": date_resolution,
        "dates": dates,
    }


def _rate(wins: float, n: int) -> float | None:
    return wins / n if n else None


def topic_rows(stats: dict[str, TopicStats], positions: dict[str, list] | None = None,
               disclosed_n: dict[str, int] | None = None) -> dict:
    """The bundle table: `{"fields": [...], "rows": [...]}`, sorted by topic_id.

    Row shape (documented in site/README.md "The data"):
    [topic_id, season, topic_text, start, end, n, aff_wins, observed,
     expected_aff, skew, ci_low, ci_high, prelim, elim, by_month, positions,
     disclosed_n]

    prelim / elim: [n, observed, expected, skew] or null when n is 0.
    by_month: [[bucket, n, observed, expected, skew], ...], bucket ascending.
    positions: [["<side>: <position>", count], ...] or null when no caselist
    data. disclosed_n: how many of this topic's `n` matches had a disclosed,
    matched caselist round at all - null when no caselist data, so a UI can
    tell "0 disclosed of 40" from "no caselist data to check".
    """
    positions = positions or {}
    disclosed_n = disclosed_n or {}
    fields = ["topic_id", "season", "topic_text", "start", "end", "n", "aff_wins",
              "observed", "expected_aff", "skew", "ci_low", "ci_high", "prelim",
              "elim", "by_month", "positions", "disclosed_n"]
    rows = []
    for tid in sorted(stats):
        st = stats[tid]
        w = st.window
        observed = _rate(st.aff_wins, st.n)
        expected = _rate(st.expected_aff, st.n)
        skew = (observed - expected) if (observed is not None and expected is not None) else None
        if st.n:
            ci_low, ci_high = wilson_interval(st.aff_wins, st.n)
        else:
            ci_low = ci_high = None

        def _side(n, wins, exp):
            if not n:
                return None
            o, e = wins / n, exp / n
            return [n, round(o, 4), round(e, 4), round(o - e, 4)]

        prelim = _side(st.prelim_n, st.prelim_aff_wins, st.prelim_expected)
        elim = _side(st.elim_n, st.elim_aff_wins, st.elim_expected)
        by_month = [
            [bucket, n, round(wins / n, 4), round(exp / n, 4), round(wins / n - exp / n, 4)]
            for bucket, (n, wins, exp) in sorted(st.by_month.items()) if n]

        rows.append([
            tid, w.season, w.topic_text, w.start, w.end, st.n,
            round(st.aff_wins, 3) if st.n else 0,
            round(observed, 4) if observed is not None else None,
            round(expected, 4) if expected is not None else None,
            round(skew, 4) if skew is not None else None,
            round(ci_low, 4) if ci_low is not None else None,
            round(ci_high, 4) if ci_high is not None else None,
            prelim, elim, by_month, positions.get(tid), disclosed_n.get(tid),
        ])
    return {"fields": fields, "rows": rows}


TOPIC_FORMATS = ("ld", "pf", "policy")


def bundle_topics(conn: sqlite3.Connection, fmt: str, params: EloParams) -> dict:
    """The `topics` bundle key: `{"fields": [...], "rows": [...], "meta": {...}}`.

    A cheap no-op for parli, apda and npda: none of them has an NSDA-published
    resolution to attribute rounds to (parli's motion is set per round by the
    tournament), so this never runs the engine for them. For ld/pf/policy it
    reads whatever `topics` table `tools/topic_skew.py` last materialised - it
    does not materialise or fetch anything itself, so a bundle re-export always
    reflects the database on disk without this module reaching the network or
    writing to a connection that may be read-only.
    """
    empty_fields = topic_rows({})["fields"]
    if fmt not in TOPIC_FORMATS:
        return {"fields": empty_fields, "rows": [], "meta": {"applicable": False}}
    windows = load_windows(conn, fmt)
    if not windows:
        return {"fields": empty_fields, "rows": [], "meta": {
            "applicable": True, "materialized": False,
            "note": "topics table not yet materialised - run tools/topic_skew.py"}}
    result = compute_stats(conn, fmt, params, windows=windows)
    stats = result["stats"]
    positions, disclosed_n, caselist_available = load_positions(windows, result["dates"], fmt)
    table = topic_rows(stats, positions, disclosed_n)
    table["meta"] = {
        "applicable": True, "materialized": True,
        "caselist_available": caselist_available,
        "matches_total": result["n_total"],
        "matches_unattributed": result["n_unattributed"],
        "matches_ambiguous": result["n_ambiguous"],
        "date_resolution": result["date_resolution"],
        "calibration": result["calibration"],
        "multiple_comparison": multiple_comparison_note(stats),
    }
    return table


def multiple_comparison_note(stats: dict[str, TopicStats], z: float = 1.959963984540054) -> dict:
    """How many topics look "significant" versus how many chance alone predicts.

    A topic is flagged when the expected rate its own ratings predicted falls
    outside the Wilson interval on the observed rate - a two-sided test at the
    interval's own confidence level. Run across ~50 topics, chance alone
    produces roughly 5% false flags; this reports both numbers side by side so
    a skewed-looking topic can be read against that baseline rather than taken
    at face value.
    """
    tested = 0
    flagged = 0
    for st in stats.values():
        if st.n < 5:
            continue
        tested += 1
        lo, hi = wilson_interval(st.aff_wins, st.n, z=z)
        expected = st.expected_aff / st.n
        if expected < lo or expected > hi:
            flagged += 1
    alpha = 1.0 - (2 * _std_normal_cdf(z) - 1.0)
    return {"tested": tested, "flagged": flagged, "expected_by_chance": round(alpha * tested, 2),
            "alpha": round(alpha, 4)}


def _std_normal_cdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


# --- optional caselist join --------------------------------------------------

def caselist_path() -> Path:
    return config.DATA / "caselist.sqlite"


_CASELIST_TIERS = ("full", "no_opponent_check")


def load_positions(windows: list[TopicWindow], dates: dict[int, str],
                    fmt: str) -> tuple[dict[str, list], dict[str, int], bool]:
    """Normalised top positions per topic, from `data/caselist.sqlite` if it exists.

    Built on `formats-2`'s real schema: `caselist_matches` maps a caselist
    `round_id` to a Tabroom `match_id` with a confidence `tier`, and
    `positions` carries the normalised position text by side for that round.
    Only `full` and `no_opponent_check` tiers are used - `side_disagreement`
    means the caselist's own recorded side conflicted with Tabroom's ballot,
    and every other tier has no Tabroom match at all (`match_id IS NULL`).

    Optional and feature-detected: if the file is not there yet, or does not
    have this shape, this returns `({}, {}, False)` rather than raising, and
    the caller records `caselist_available: False` in the bundle so the UI can
    say "not available" instead of showing an empty table as if it were
    checked and came back empty.

    Returns `(positions, disclosed_n, available)`. `positions[topic_id]` is
    `[["<side>: <position>", count], ...]`, most common first. `disclosed_n
    [topic_id]` is how many of that topic's ATTRIBUTED matches had at least
    one disclosed, matched caselist round at all - the caselist is a
    disclosure sample (mostly national-circuit programmes), not the
    population, so this is what lets a reader tell "few positions were run"
    from "few teams disclosed" before trusting the position counts.
    """
    path = caselist_path()
    if not path.exists():
        return {}, {}, False
    try:
        cconn = sqlite3.connect(str(path))
        cconn.row_factory = sqlite3.Row
        sorted_windows = sorted(windows, key=lambda w: w.start)
        counts: dict[str, dict[str, int]] = {}
        disclosed: dict[str, set] = {}
        placeholders = ",".join("?" * len(_CASELIST_TIERS))
        for row in cconn.execute(
            "SELECT cm.match_id AS match_id, p.side AS side, p.position_norm AS pos"
            " FROM caselist_matches cm JOIN positions p ON p.round_id = cm.round_id"
            f" WHERE cm.format = ? AND cm.match_id IS NOT NULL AND cm.tier IN ({placeholders})",
            (fmt, *_CASELIST_TIERS),
        ):
            date = dates.get(row["match_id"], "")
            topic_id, ambiguous = assign_topic(date, sorted_windows)
            if ambiguous or topic_id is None:
                continue
            disclosed.setdefault(topic_id, set()).add(row["match_id"])
            if not row["pos"]:
                continue
            label = f"{row['side']}: {row['pos']}" if row["side"] else row["pos"]
            bucket = counts.setdefault(topic_id, {})
            bucket[label] = bucket.get(label, 0) + 1
        cconn.close()
        positions = {tid: [list(kv) for kv in sorted(pos.items(), key=lambda kv: (-kv[1], kv[0]))]
                     for tid, pos in counts.items()}
        disclosed_n = {tid: len(matches) for tid, matches in disclosed.items()}
        return positions, disclosed_n, True
    except sqlite3.Error:
        return {}, {}, False
