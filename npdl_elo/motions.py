"""Motion archive (roadmap 2.6).

Tabroom's own per-tournament dumps carry no motion or resolution text at all -
verified across the whole cache (every parli round/section/ballot key was
inventoried; the only "topic" key anywhere is an unrelated extemp/congress
speech-topic tag, and a corpus-wide search for real motion phrasing such as
"this house would" or "resolved that" turned up nothing). Tabroom's data model
for parli simply never captures the motion; it is announced live and never
entered into a Tabroom field.

The NPDL keeps its own public record instead: a shared Airtable view, "NPDL
Round Recordings Database" (https://www.parliamentarydebate.org/resolutions),
listing motions by tournament, round, gov/opp and the ballot result. That view
has no CSV-export affordance for an anonymous viewer and its internal
`readSharedViewData` API rejects a replayed request (signed, single-use), so it
was captured by rendering the page and reading the grid's own DOM text (the
grid is plain HTML, not canvas - virtualised, so the capture scrolls through
it collecting every `.dataRow[data-rowid]`). That is a one-time, interactive
fetch, not something this module repeats: it reads whatever CSV export sits in
``data/cache/`` already and never touches the network.

Matching a sheet row to OUR data is two independent, best-effort joins, and
each is reported honestly rather than assumed:

* **tournament** - the sheet's free-text "Tournament & Season" column (e.g.
  "NYPDL Oct Virtual 2025-26") against ``tournaments.name`` for the season
  parsed off the trailing "20XX-YY", by token overlap after expanding a small
  table of the sheet's own abbreviations (Oct -> October, OL -> Online, ...).
* **teams**, once a tournament is matched - the sheet's "Gov"/"Opp" strings
  (e.g. "Stuyvesant GM") against that tournament's ``entries.code``, to reach
  the debaters behind them and compute a rating-expected gov score with
  exactly the same ``expected``/``team_strength`` call ``judges.py`` uses.

Neither join is assumed to succeed. A motion with no tournament match still
ships (text, sheet season, sheet round, gov/opp strings, ballot score); it
just carries no ``tourn_id`` and no ``expected_gov``. ``load_and_match``
returns the match-rate counts so publish can report them rather than bury
them in a silent JOIN.
"""
from __future__ import annotations

import csv
import glob
import os
import re
import unicodedata
from collections import defaultdict

from .ratings import BASE_RATING, EloParams, expected, team_strength

CACHE_GLOB = "npdl_resolutions.*.csv"

# ---------------------------------------------------------------- cleaning --

_WS_RE = re.compile(r"\s+")


def normalise_text(s: str | None) -> str:
    """Collapse whitespace/unicode quirks so two renderings of the same
    motion compare equal. Does not touch wording or punctuation choices."""
    if not s:
        return ""
    s = unicodedata.normalize("NFKC", s)
    s = s.replace("’", "'").replace("‘", "'")
    s = s.replace("“", '"').replace("”", '"')
    return _WS_RE.sub(" ", s).strip()


_SEASON_RE = re.compile(r"(\d{4})-\d{2}\s*$")


def parse_season(tournament_season: str) -> int | None:
    """"NYPDL Oct Virtual 2025-26" -> 2025, matching the engine's own
    "season = the year it starts" convention."""
    m = _SEASON_RE.search(tournament_season or "")
    return int(m.group(1)) if m else None


def strip_season(tournament_season: str) -> str:
    return _SEASON_RE.sub("", tournament_season or "").strip()


# ------------------------------------------------------------------- load --

def find_latest_csv(cache_dir: str) -> str | None:
    """Newest ``npdl_resolutions.<date>.csv`` in ``cache_dir``, or None.

    Sorted on the filename's own date stamp, not mtime, so a re-copy of an
    older export (same rsync mirror, different local clock) does not appear
    to be the freshest one.
    """
    paths = glob.glob(os.path.join(cache_dir, CACHE_GLOB))
    if not paths:
        return None
    return max(paths, key=lambda p: os.path.basename(p))


def load_raw(path: str) -> list[dict]:
    """Every row of the sheet export, normalised but unmatched.

    A row with no tournament text at all (the sheet's own placeholder/template
    row) is dropped here - it carries no motion.
    """
    out = []
    with open(path, newline="", encoding="utf-8") as fh:
        for row in csv.DictReader(fh):
            ts = normalise_text(row.get("tournament_season"))
            text = normalise_text(row.get("resolution"))
            if not ts or not text:
                continue
            out.append({
                "record_id": row.get("record_id"),
                "tournament_raw": ts,
                "season": parse_season(ts),
                "round_raw": normalise_text(row.get("round")),
                "gov_raw": normalise_text(row.get("gov")),
                "opp_raw": normalise_text(row.get("opp")),
                "gov_opp_raw": normalise_text(row.get("gov_opp")),
                "text": text,
                "region": normalise_text(row.get("region")),
            })
    return out


_SCORE_RE = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*-\s*(\d+(?:\.\d+)?)\s*$")


def parse_gov_opp(s: str) -> tuple[float, float] | None:
    """"3-0" -> (3.0, 0.0): ballots for gov, ballots for opp."""
    m = _SCORE_RE.match(s or "")
    if not m:
        return None
    return float(m.group(1)), float(m.group(2))


# ------------------------------------------------------- tournament match --

# The sheet's own shorthand, expanded before token-overlap matching. Kept
# short and specific rather than a general abbreviation dictionary - every
# entry here was seen in the actual sheet.
_ABBREV = {
    "oct": "october", "nov": "november", "dec": "december", "jan": "january",
    "feb": "february", "mar": "march", "apr": "april", "jun": "june",
    "jul": "july", "aug": "august", "sep": "september", "sept": "september",
    "ol": "online", "ip": "in person", "i-p": "in person",
    "ndpl-toc": "national parliamentary debate league toc",
    "toc": "tournament of champions toc",
}
_TOKEN_RE = re.compile(r"[a-z0-9]+")


def _tokens(s: str) -> set[str]:
    words = _TOKEN_RE.findall(s.lower())
    out: set[str] = set()
    for w in words:
        out.add(_ABBREV.get(w, w))
    # Multi-word expansions (e.g. "in person") contribute their own words too,
    # so "i-p" overlaps a tournament named "...In Person...".
    expanded = " ".join(out)
    out.update(_TOKEN_RE.findall(expanded))
    return out


def match_tournament(tournament_raw: str, season: int | None,
                      candidates: list[tuple[int, str]]) -> int | None:
    """Best-effort match against ``[(tourn_id, name), ...]`` for one season.

    Token-overlap (Jaccard) rather than substring: the sheet's words are not
    always a subsequence of the real name ("NYPDL Oct Virtual" vs "NYPDL
    October Virtual Invitational" - both have "invitational" contributing on
    one side only, which a substring test would penalise for no reason).
    Ties and anything under the threshold are left unmatched rather than
    guessed.
    """
    if season is None or not candidates:
        return None
    want = _tokens(strip_season(tournament_raw))
    if not want:
        return None
    best_id, best_score = None, 0.0
    second_score = 0.0
    for tid, name in candidates:
        have = _tokens(name)
        if not have:
            continue
        overlap = len(want & have) / len(want | have)
        if overlap > best_score:
            second_score = best_score
            best_id, best_score = tid, overlap
        elif overlap > second_score:
            second_score = overlap
    if best_score < 0.5:
        return None
    if best_score - second_score < 0.05 and second_score > 0:
        return None  # too close to call
    return best_id


# -------------------------------------------------------------- entry match

def match_entry(team_raw: str, entries: list[tuple[int, str, str]]) -> int | None:
    """``entries`` is ``[(entry_id, code, name), ...]`` for one tournament.

    Exact case-insensitive code match first (the common case - the sheet
    copies Tabroom's own entry code); otherwise the entry whose code shares
    the same trailing initials AND whose leading word matches the team
    string's leading word (school name), which survives minor school-name
    abbreviation drift ("Bard Queens" vs "Bard HS Early College Queens").
    """
    if not team_raw:
        return None
    want = team_raw.strip().lower()
    for eid, code, _name in entries:
        if code and code.strip().lower() == want:
            return eid
    parts = want.split()
    if len(parts) < 2:
        return None
    initials, first_word = parts[-1], parts[0]
    hits = [eid for eid, code, _n in entries
            if code and code.strip().lower().endswith(initials)
            and code.strip().lower().split()[0] == first_word]
    return hits[0] if len(hits) == 1 else None


def expected_gov_for_entries(gov_people: list[int], opp_people: list[int],
                              ratings: dict[int, float], params: EloParams) -> float | None:
    if not gov_people or not opp_people:
        return None
    gr = [ratings.get(p, BASE_RATING) for p in gov_people]
    orr = [ratings.get(p, BASE_RATING) for p in opp_people]
    return round(expected(team_strength(gr, params.partner_alpha),
                          team_strength(orr, params.partner_alpha), params.side_adv), 4)


# --------------------------------------------------------------- category --

# Rule-based, multi-label, keyword/phrase cues. Deliberately simple regexes
# over the motion text - see tests/test_motions.py for the worked examples
# each category is built from. A motion matching nothing lands in
# "uncategorised" rather than being forced into the nearest guess.
CATEGORIES = ("policy", "value", "fact", "actor-specific", "domestic",
              "international", "economic", "social", "tech", "environment",
              "education", "criminal justice")

_CATEGORY_PATTERNS: dict[str, re.Pattern] = {
    "policy": re.compile(
        r"\b(should|shall|ban(s|ned)?|legaliz|adopt|implement|mandat|"
        r"requir(e|es|ed)|impose(s|d)?|repeal|abolish|regulat|prioritiz)\b",
        re.I),
    "value": re.compile(
        r"\b(justified|outweighs?|more important|on balance|morally|"
        r"ethic(al|s)?|better than|is (not )?better|ought)\b", re.I),
    "fact": re.compile(
        r"\b(is likely|will (lead|cause)|primary cause|does more (harm|good)|"
        r"exists?|is the (main|root) (cause|reason))\b", re.I),
    "actor-specific": re.compile(
        r"\b(as an?\b|as the\b|as india|as china|as [A-Z][a-z]+,)", re.I),
    "domestic": re.compile(
        r"\b(united states|u\.s\.|american|congress|federal government|"
        r"state government|supreme court)\b", re.I),
    "international": re.compile(
        r"\b(international|united nations|nato|european union|\beu\b|"
        r"foreign policy|global|india|china|iran|bosnia|herzegovina|"
        r"world\b)\b", re.I),
    "economic": re.compile(
        r"\b(economic|economy|tax(es|ation)?|financial|bank(s|ing)?|trade|"
        r"market(s)?|subsid(y|ies)|bailout|champerty|litigation financing|"
        r"budget|fiscal|oil reserves?)\b", re.I),
    "social": re.compile(
        r"\b(social|society|community|culture|gender|race|religion|"
        r"immigra(tion|nt)|housing|poverty|veganism|vegan)\b", re.I),
    "tech": re.compile(
        r"\b(technology|artificial intelligence|\bai\b|internet|social media|"
        r"algorithm|robot(s|ic)?|automat(e|ion)|digital|cyber|app(s)?)\b",
        re.I),
    "environment": re.compile(
        r"\b(environment(al)?|climate|carbon|pollution|conservation|"
        r"sustainab|renewable|energy)\b", re.I),
    "education": re.compile(
        r"\b(school(s)?|student(s)?|education|university|college|"
        r"curriculum|teacher(s)?|judge paradigms?)\b", re.I),
    "criminal justice": re.compile(
        r"\b(crime|criminal|prison(s)?|police|sentenc(e|ing)|"
        r"incarcerat|law enforcement|justice system|bail)\b", re.I),
}


def classify_motion(text: str) -> list[str]:
    """Multi-label category tags for one motion's text, sorted for
    determinism. ``["uncategorised"]`` when nothing matches."""
    hits = [cat for cat, pat in _CATEGORY_PATTERNS.items() if pat.search(text or "")]
    return sorted(hits) if hits else ["uncategorised"]


# -------------------------------------------------------------- top level --

def load_and_match(conn, params: EloParams, cache_dir: str) -> dict:
    """Read the newest resolutions CSV (if any) and match it against `conn`.

    Returns ``{"rows": [...], "stats": {...}}``. ``rows`` is empty and
    ``stats["source"]`` is None when no CSV is present - publish must not fail
    just because nobody has captured the NPDL sheet yet.
    """
    path = find_latest_csv(cache_dir)
    if not path:
        return {"rows": [], "stats": {"source": None, "sheet_rows": 0}}

    raw = load_raw(path)

    tourn_by_season: dict[int, list[tuple[int, str]]] = defaultdict(list)
    for tid, name, season in conn.execute(
            "SELECT tourn_id, name, season FROM tournaments"):
        tourn_by_season[season].append((tid, name))

    tourn_dates = {tid: date for tid, date in
                   conn.execute("SELECT tourn_id, start FROM tournaments")}

    ratings = {pid: elo for pid, elo in conn.execute(
        "SELECT person_id, elo FROM debater_ratings WHERE elo IS NOT NULL")}

    entries_by_tourn: dict[int, list[tuple[int, str, str]]] = defaultdict(list)
    for eid, tid, code, name in conn.execute(
            "SELECT entry_id, tourn_id, code, name FROM entries"):
        entries_by_tourn[tid].append((eid, code or name or "", name or ""))

    people_by_entry: dict[int, list[int]] = defaultdict(list)
    for eid, pid in conn.execute("SELECT entry_id, person_id FROM entry_debaters"):
        people_by_entry[eid].append(pid)

    tourn_matched = 0
    entries_matched = 0
    rows = []
    for r in raw:
        tid = match_tournament(r["tournament_raw"], r["season"],
                                tourn_by_season.get(r["season"], []))
        expected_gov = None
        if tid is not None:
            tourn_matched += 1
            cands = entries_by_tourn.get(tid, [])
            gov_id = match_entry(r["gov_raw"], cands)
            opp_id = match_entry(r["opp_raw"], cands)
            if gov_id is not None and opp_id is not None:
                entries_matched += 1
                expected_gov = expected_gov_for_entries(
                    people_by_entry.get(gov_id, []),
                    people_by_entry.get(opp_id, []), ratings, params)

        score = parse_gov_opp(r["gov_opp_raw"])
        gov_ballots, opp_ballots = score if score else (None, None)

        rows.append({
            **r,
            "tourn_id": tid,
            "date": (tourn_dates.get(tid) or "")[:10] if tid else "",
            "gov_ballots": gov_ballots,
            "opp_ballots": opp_ballots,
            "gov_score": (gov_ballots / (gov_ballots + opp_ballots)
                          if gov_ballots is not None and (gov_ballots + opp_ballots) > 0
                          else None),
            "expected_gov": expected_gov,
            "categories": classify_motion(r["text"]),
        })

    stats = {
        "source": os.path.basename(path),
        "sheet_rows": len(raw),
        "tournaments_matched": tourn_matched,
        "tournaments_unmatched": len(raw) - tourn_matched,
        "entries_matched": entries_matched,
    }
    return {"rows": rows, "stats": stats}


def dedupe_by_text(rows: list[dict]) -> list[dict]:
    """Collapse rows sharing identical normalised text into one archive
    entry - "obvious duplicates" per the roadmap item. ``n`` is the number of
    recorded ballots behind the pooled gov_score (so a repeated motion's rate
    rests on every occurrence, not just the first).

    The earliest occurrence (by sheet season, then round text) carries the
    entry's tourn_id/round/date for display; ties break on record_id for
    determinism.
    """
    groups: dict[str, list[dict]] = defaultdict(list)
    for r in rows:
        groups[r["text"]].append(r)

    out = []
    for text, items in groups.items():
        items = sorted(items, key=lambda r: (
            r["season"] if r["season"] is not None else -1,
            r["round_raw"], r["record_id"] or ""))
        first = items[0]
        gov_ballots = sum(r["gov_ballots"] for r in items if r["gov_ballots"] is not None)
        opp_ballots = sum(r["opp_ballots"] for r in items if r["opp_ballots"] is not None)
        n = gov_ballots + opp_ballots
        exp = [r["expected_gov"] for r in items if r["expected_gov"] is not None]
        out.append({
            "text": text,
            "date": first["date"],
            "tourn_id": first["tourn_id"],
            "round": first["round_raw"],
            "season": first["season"],
            "n": n,
            "gov_wins": gov_ballots,
            "expected_gov": (sum(exp) / len(exp)) if exp else None,
            "categories": first["categories"],
            "occurrences": len(items),
        })
    out.sort(key=lambda r: (r["text"]))
    return out


def category_season_aggregates(deduped: list[dict]) -> list[dict]:
    """Per (season, category): motions, ballots, pooled gov win rate and the
    rating-expected rate, for every category a motion carries (a multi-label
    motion counts once toward each of its categories)."""
    agg: dict[tuple, dict] = {}
    for r in deduped:
        if r["season"] is None:
            continue
        for cat in r["categories"]:
            key = (r["season"], cat)
            a = agg.setdefault(key, {"season": r["season"], "category": cat,
                                      "motions": 0, "n": 0.0, "gov_wins": 0.0,
                                      "exp_sum": 0.0, "exp_n": 0})
            a["motions"] += 1
            a["n"] += r["n"]
            a["gov_wins"] += r["gov_wins"]
            if r["expected_gov"] is not None:
                a["exp_sum"] += r["expected_gov"] * r["n"]
                a["exp_n"] += r["n"]

    out = []
    for a in agg.values():
        out.append({
            "season": a["season"],
            "category": a["category"],
            "motions": a["motions"],
            "n": a["n"],
            "gov_win_rate": round(a["gov_wins"] / a["n"], 4) if a["n"] else None,
            "expected_gov_rate": round(a["exp_sum"] / a["exp_n"], 4) if a["exp_n"] else None,
        })
    out.sort(key=lambda r: (r["season"], r["category"]))
    return out
