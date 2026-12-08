"""A precomputed search index for the bundle.

The page already has a good search *algorithm*: a bigram inverted index for
substring candidates, a 28-bit character mask to reject subsequence candidates, a
phonetic tier for misspellings, and a capped result list. It answers in 0.08-2.4 ms
over 32,000 entities. Nothing here tries to make that faster, because on a corpus of
24,505 strings there is nothing to win - swapping in FlexSearch or MiniSearch would
add a dependency and a build step to solve a problem that does not exist.

What the search actually gets wrong is the DATA it runs on, and all four faults are
fixable here rather than in the page:

**Folding.** ``lc()`` in the page is bare ``toLowerCase()``. So "Zoe Katz" does not
find "Zoë Katz", "Acuna" does not find "Kayla Acuña", and "O'Neill" typed with a
straight quote does not reliably find a name stored with a curly one - and one
debater is stored as "Nathan O´Connor" with U+00B4 ACUTE ACCENT standing in for the
apostrophe. 24 names carry non-ASCII characters and are effectively unfindable to
anyone typing normally.

**Judges have no context and no prominence.** They are indexed as
``indexEntity('judge', j, j.name, '', 0)`` - an empty extra field and a zero bonus -
and there are 10,942 named judges, close to the debater count. They can only be
found by getting the name exactly right, and they sort below everything.

**Prominence is a flat constant per kind** (debater 300, team 120, school 80,
tournament 40, judge 0). Within a kind there is no ordering at all, so a query like
"chen" returns whichever Chens happen to score best on string distance rather than
the ones a reader is likely to mean. A debater with 250 rounds and a 1900 rating
ranks level with someone who competed twice.

**Nicknames.** Nobody types "Alexander". The index has no alias material, so a
search for a name people actually use fails on the name Tabroom recorded.

The output is deliberately a flat, column-oriented table like everything else in the
bundle, so the page can keep its own index-building step and simply read better
inputs - or ignore the precomputed prominence and use its own. Nothing here forces a
change on the view layer.
"""
from __future__ import annotations

import math
import re
import sqlite3
import unicodedata

# Punctuation that means "apostrophe" or "hyphen" somewhere in this data, mapped to
# one canonical form so O'Neill / O’Neill / O´Connor all fold together.
_PUNCT = {
    0x2019: "'", 0x2018: "'", 0x00B4: "'", 0x0060: "'", 0x02BC: "'",
    0x2013: "-", 0x2014: "-", 0x2212: "-", 0x00A0: " ",
}
_STRIP = re.compile(r"[^a-z0-9'\- ]+")
_WS = re.compile(r"\s+")
# The trailing " (School)" that debater_ratings.name carries. The page strips it
# with short() before indexing, and the school belongs in the context field rather
# than the name: leaving it in makes "Rhea Jain (Aisha)" fold to "rhea jain aisha",
# so a school name scores as though it were part of the person's name.
_SUFFIX = re.compile(r"\s*\([^)]*\)\s*$")


def short(s: str) -> str:
    """Drop the trailing parenthetical school, as the page's short() does."""
    return _SUFFIX.sub("", str(s or "")).strip()


def fold(s: str) -> str:
    """Lowercase, strip diacritics, canonicalise punctuation, collapse spaces.

    NFKD splits an accented letter into its base plus a combining mark, so dropping
    the marks leaves "Zoe" from "Zoë" and "Acuna" from "Acuña". This is the function
    the QUERY must also be folded through - a fold applied to only one side of a
    comparison is worse than none, because it silently stops exact matches working.
    """
    if not s:
        return ""
    s = str(s).translate(_PUNCT)
    s = unicodedata.normalize("NFKD", s)
    s = "".join(c for c in s if not unicodedata.combining(c))
    s = s.lower()
    s = _STRIP.sub(" ", s)
    return _WS.sub(" ", s).strip()


# Common English given-name short forms. Kept deliberately short and one-directional
# in the data (both directions are emitted at build time) - this is not a linguistics
# project, it is the handful of names that actually appear on a US high-school
# debate roster.
NICKNAMES: dict[str, tuple[str, ...]] = {
    "alexander": ("alex", "xander", "sasha"), "alexandra": ("alex", "lexi", "sandra"),
    "andrew": ("andy", "drew"), "anthony": ("tony",), "benjamin": ("ben", "benji"),
    "bradley": ("brad",), "cameron": ("cam",), "catherine": ("cathy", "kate", "katie"),
    "charles": ("charlie", "chuck"), "christopher": ("chris",), "daniel": ("dan", "danny"),
    "david": ("dave",), "deborah": ("debbie", "deb"), "dominic": ("dom",),
    "edward": ("ed", "eddie", "ted"), "elizabeth": ("liz", "beth", "eliza", "lizzie"),
    "emmanuel": ("manny",), "frederick": ("fred",), "gabriel": ("gabe",),
    "gregory": ("greg",), "isabella": ("bella", "izzy"), "jacob": ("jake",),
    "james": ("jim", "jamie"), "jeffrey": ("jeff",), "jennifer": ("jen", "jenny"),
    "jeremy": ("jerry",), "jonathan": ("jon", "jonny"), "joseph": ("joe", "joey"),
    "joshua": ("josh",), "katherine": ("kate", "katie", "kathy", "kat"),
    "kenneth": ("ken",), "lawrence": ("larry",), "leonardo": ("leo",),
    "madeline": ("maddie",), "margaret": ("maggie", "meg", "peggy"),
    "matthew": ("matt",), "maximilian": ("max",), "michael": ("mike", "mikey"),
    "nathaniel": ("nate", "nathan"), "nicholas": ("nick", "nico"),
    "olivia": ("liv", "livvy"), "patricia": ("patty", "trish"), "patrick": ("pat",),
    "peter": ("pete",), "philip": ("phil",), "rebecca": ("becca", "becky"),
    "richard": ("rick", "dick", "rich"), "robert": ("rob", "bob", "bobby"),
    "ronald": ("ron",), "samantha": ("sam",), "samuel": ("sam", "sammy"),
    "sebastian": ("seb",), "stephanie": ("steph",), "stephen": ("steve",),
    "steven": ("steve",), "susan": ("sue", "susie"), "theodore": ("theo", "ted"),
    "thomas": ("tom", "tommy"), "timothy": ("tim",), "veronica": ("ronnie",),
    "victoria": ("vicky", "tori"), "vincent": ("vince",), "william": ("will", "bill", "billy"),
    "zachary": ("zach", "zack"),
}

# short form -> full names, built once from the table above.
_REVERSE: dict[str, set[str]] = {}
for _full, _shorts in NICKNAMES.items():
    for _s in _shorts:
        _REVERSE.setdefault(_s, set()).add(_full)


# Words that carry no identifying information in a tournament name, so an acronym
# built over them ("JLMLKJI") is not what anybody types.
_NOISE_WORDS = frozenset("""invitational tournament tourney classic memorial
championship championships open of the and jr sr high school hs debate parli
parliamentary annual season fall spring winter round robin varsity novice""".split())


def acronyms(folded_name: str) -> list[str]:
    """Initialisms a person might type for a tournament name.

    "MLK" is how everybody refers to the "James Logan Martin Luther King Jr
    Invitational", and it appears nowhere in that string. Initialisms are therefore
    generated over every contiguous run of 2-4 SIGNIFICANT words, which yields "mlk"
    from "martin luther king" and "jl" from "james logan" without also producing the
    unusable full-name initialism.
    """
    words = [w for w in folded_name.split() if w not in _NOISE_WORDS and len(w) > 1]
    out: set[str] = set()
    for width in (2, 3, 4):
        for i in range(len(words) - width + 1):
            run = words[i:i + width]
            out.add("".join(w[0] for w in run))
    # Also the first-letters of everything significant, for short names.
    if 2 <= len(words) <= 4:
        out.add("".join(w[0] for w in words))
    return sorted(a for a in out if len(a) >= 2)


def aliases(folded_name: str) -> list[str]:
    """Alternate spellings worth indexing alongside a folded name.

    Covers the short-form/full-form swap in both directions, plus the two forms a
    person is likely to type when they only half-remember a name: surname alone, and
    "surname forename".
    """
    parts = folded_name.split()
    if not parts:
        return []
    out: set[str] = set()
    first, last = parts[0], parts[-1]

    for alt in NICKNAMES.get(first, ()):
        out.add(" ".join([alt] + parts[1:]))
    for alt in _REVERSE.get(first, ()):
        out.add(" ".join([alt] + parts[1:]))

    if len(parts) > 1:
        out.add(last)
        out.add(f"{last} {first}")
        # Initial forms: "a georgatos" and "georgatos a".
        out.add(f"{first[0]} {last}")
        # The FORENAME alone. People say "vesta" and "shannon", not only surnames,
        # and without this "vesta thomas mlk round 3" resolved neither debater. Gated
        # at four characters so "al", "jo" and "ed" do not become entity magnets;
        # ambiguity between the many Jameses is settled by prominence.
        if len(first) >= 4:
            out.add(first)
    out.discard(folded_name)
    return sorted(out)


# Aliases are multi-word ("alex georgatos"), so they CANNOT be joined by spaces -
# the field becomes unsplittable and every form degrades to loose single tokens.
# Measured: a space-joined alias field made recall@1 worse on every query shape.
ALIAS_SEP = "|"

# --- prominence --------------------------------------------------------------
# ``prom`` is added DIRECTLY to a string score, matching how the page already uses
# its per-kind bonus, so the two numbers have to live on the same scale.
#
# BASE keeps the kind ordering the page chose (debaters first, judges last) and is
# unchanged from it. SPAN is what is new, and it is deliberately TINY: a substring
# score spans about 100 points and moves 4 points per character of match position,
# so a span of 12 can reorder matches of near-identical quality - forty debaters
# called Chen - without ever promoting a worse match over a better one.
#
# The first version of this used spans of 140-360. That silently made prominence
# the entire ranking: it overrode up to ninety positions of string quality and cut
# recall@1 from 84.3% to 56.2% on exact full-name queries. Prominence is a
# tiebreaker. If it is ever seen to outrank an exact match, SPAN is too large.
BASE = {"debater": 300, "team": 120, "school": 80, "tournament": 40,
        "round": 28, "judge": 12}
SPAN = {"debater": 12, "team": 12, "school": 12, "tournament": 12,
        "round": 10, "judge": 10}


def _prom(kind: str, activity: float, quality: float, recency: float) -> int:
    """Blend how much someone did, how good they were, and how recent it was.

    ``activity`` and ``quality`` are 0..1. Activity is logarithmic because the
    difference between 2 rounds and 20 matters far more than between 200 and 220.
    Recency matters because a search box is mostly used to look up people who are
    currently competing.
    """
    score = 0.45 * activity + 0.35 * quality + 0.20 * recency
    return int(round(BASE[kind] + SPAN[kind] * max(0.0, min(1.0, score))))


def _log_scale(v: float, cap: float) -> float:
    if v <= 0:
        return 0.0
    return min(1.0, math.log1p(v) / math.log1p(cap))


def build(conn: sqlite3.Connection, seasons: list[int] | None = None) -> dict:
    """The search table for the bundle.

    Columns:
      ``kind``  one of debater / team / school / tournament / judge
      ``ref``   the id the page opens: person_id, tourn_id, judge_id, or a name
      ``label`` what to display
      ``fold``  folded searchable name - match against ``fold(query)``
      ``aka``   alternate forms joined by ALIAS_SEP ("|"), NOT by spaces -
                the forms are themselves multi-word
      ``ctx``   folded context: school, region, seasons, partners, and so on
      ``prom``  prominence 0-1000, comparable across kinds
    """
    rows: list[list] = []

    latest = conn.execute("SELECT MAX(season) FROM tournaments").fetchone()[0] or 0

    def recency(last_season) -> float:
        if not last_season or not latest:
            return 0.0
        gap = latest - last_season
        return max(0.0, 1.0 - gap / 8.0)

    # --- debaters -----------------------------------------------------------
    partners: dict[int, set[str]] = {}
    for r in conn.execute("""
            SELECT p.person_a, p.person_b, a.name AS na, b.name AS nb
            FROM partnerships p
            JOIN debater_ratings a ON a.person_id = p.person_a
            JOIN debater_ratings b ON b.person_id = p.person_b"""):
        partners.setdefault(r["person_a"], set()).add(r["nb"] or "")
        partners.setdefault(r["person_b"], set()).add(r["na"] or "")

    max_rounds = conn.execute(
        "SELECT MAX(rounds) FROM debater_ratings").fetchone()[0] or 1
    elos = [r[0] for r in conn.execute(
        "SELECT elo FROM debater_ratings WHERE elo IS NOT NULL")]
    lo_elo, hi_elo = (min(elos), max(elos)) if elos else (1500.0, 1500.0)
    span_elo = max(1.0, hi_elo - lo_elo)

    # Title and region are not in debater_ratings - titles are derived from peak and
    # regions come from the NPDL school directory - but both are things people search
    # by ("gm nueva", "oregon 2023"), so they are folded into the context here.
    titles: dict[int, str] = {}
    regions: dict[int, str] = {}
    try:
        from . import enrich
        titles = enrich.assign_titles(conn)
        canon = enrich.canonical_schools(conn)
        for r in conn.execute(
                "SELECT person_id, school FROM debaters WHERE school IS NOT NULL"):
            rec = canon.get(r["school"])
            if rec and rec["region"]:
                regions[r["person_id"]] = rec["region"]
    except Exception:                                 # offline: skip, do not fail
        pass
    label_of = {code: name for code, name, _cut in getattr(
        __import__("npdl_elo.enrich", fromlist=["TITLES"]), "TITLES", [])}
    label_of["ATGM"] = "All-Time Grandmaster"

    for r in conn.execute("""
            SELECT person_id, name, school, rounds, elo, first_season, last_season,
                   name_certain, best_break, divisions
            FROM debater_ratings"""):
        label = r["name"] or f"Debater {r['person_id']}"
        f = fold(short(label))
        ctx_bits = [r["school"] or ""]
        # Seasons as plain years, so "chatwin 2022" works.
        if r["first_season"] and r["last_season"]:
            ctx_bits += [str(s) for s in range(r["first_season"],
                                               r["last_season"] + 1)]
        # Partner names: people look a debater up by who they debated with.
        ctx_bits += sorted(partners.get(r["person_id"], ()))[:6]
        # Searchable attributes: "gm", "grandmaster", the region code, how deep they
        # broke, and which divisions they competed in.
        code = titles.get(r["person_id"])
        if code:
            ctx_bits += [code, label_of.get(code, "")]
        if regions.get(r["person_id"]):
            ctx_bits.append(regions[r["person_id"]])
        if r["best_break"]:
            ctx_bits.append(r["best_break"])
        if r["divisions"]:
            ctx_bits.append(r["divisions"].replace(",", " "))
        rows.append([
            "debater", r["person_id"], label, f,
            ALIAS_SEP.join(aliases(f)),
            fold(" ".join(b for b in ctx_bits if b)),
            _prom("debater",
                  _log_scale(r["rounds"] or 0, max_rounds),
                  ((r["elo"] or lo_elo) - lo_elo) / span_elo,
                  recency(r["last_season"])),
        ])

    # --- partnerships -------------------------------------------------------
    # Tabroom entry codes, e.g. "Bentley Pracar & Booth". They are how a pairing
    # sheet names a team, so they are what somebody reading one will type - and they
    # are not derivable from anything else in the bundle.
    # Joined on PERSON IDS, not on the label. partnerships.team is built from full
    # names ("Ethan Park & Taylor Luna") while entries.name is surnames
    # ("Park & Luna"), so a string join silently matches nothing.
    codes: dict[frozenset, set[str]] = {}
    for r in conn.execute("""
            SELECT e.code, GROUP_CONCAT(ed.person_id) AS pids
            FROM entries e
            JOIN entry_debaters ed ON ed.entry_id = e.entry_id
            WHERE e.code IS NOT NULL AND TRIM(e.code) <> ''
            GROUP BY e.entry_id"""):
        pids = frozenset(int(x) for x in (r["pids"] or "").split(",") if x)
        if len(pids) == 2:
            codes.setdefault(pids, set()).add(r["code"])
    max_tr = conn.execute("SELECT MAX(rounds) FROM partnerships").fetchone()[0] or 1
    for r in conn.execute("""
            SELECT person_a, person_b, team, school, rounds, team_elo, seasons
            FROM partnerships"""):
        f = fold(short(r["team"] or ""))
        if not f:
            continue
        code_forms = sorted(codes.get(
            frozenset((r["person_a"], r["person_b"])), ()))
        rows.append([
            "team", r["team"], r["team"] or "", f,
            ALIAS_SEP.join(dict.fromkeys(
                [fold(c) for c in code_forms] + aliases(f))),
            fold(f"{r['school'] or ''} {r['seasons'] or ''} "
                 f"{' '.join(code_forms)}"),
            _prom("team", _log_scale(r["rounds"] or 0, max_tr),
                  ((r["team_elo"] or lo_elo) - lo_elo) / span_elo, 0.5),
        ])

    # --- schools ------------------------------------------------------------
    for r in conn.execute("""
            SELECT school, COUNT(*) n, AVG(elo) e, MAX(last_season) ls
            FROM debater_ratings WHERE school IS NOT NULL
            GROUP BY school"""):
        f = fold(r["school"])
        if not f:
            continue
        rows.append([
            "school", r["school"], r["school"], f, "", "",
            _prom("school", _log_scale(r["n"], 400),
                  ((r["e"] or lo_elo) - lo_elo) / span_elo, recency(r["ls"])),
        ])

    # --- tournaments --------------------------------------------------------
    for r in conn.execute("""
            SELECT t.tourn_id, t.name, t.season, t.city, t.state,
                   (SELECT COUNT(DISTINCT ed.person_id) FROM matches m
                      JOIN entry_debaters ed ON ed.entry_id IN (m.gov_entry, m.opp_entry)
                     WHERE m.tourn_id = t.tourn_id) AS debaters
            FROM tournaments t"""):
        f = fold(short(r["name"] or ""))
        if not f:
            continue
        season = r["season"]
        # A tournament is looked up by year at least as often as by name, and both
        # "2025" and "2025-26" are natural to type.
        # Season strings go in CONTEXT, never in aka. aka is an IDENTITY field - the
        # linker treats anything in it as a name for this entity - so a bare "2023"
        # there made every year resolve to whichever tournament was most prominent,
        # and "best novice from Oregon in 2023" linked 2023 to "Yale Invitational".
        # The year is a season filter, not a tournament's name.
        extra = [str(season), f"{season}-{str(season + 1)[-2:]}"] if season else []
        rows.append([
            "tournament", r["tourn_id"], r["name"], f,
            ALIAS_SEP.join(acronyms(f)),
            fold(f"{r['city'] or ''} {r['state'] or ''} {' '.join(extra)}"),
            _prom("tournament", _log_scale(r["debaters"] or 0, 400), 0.5,
                  recency(season)),
        ])

    # --- judges -------------------------------------------------------------
    # The big win. 10,942 named judges were indexed with an empty context field and
    # a zero prominence, so they were findable only by an exact name and always sorted
    # last. Ballot counts, the schools they judged for and the seasons they were
    # active all exist already.
    jrows = list(conn.execute("""
        SELECT b.judge_id,
               MIN(b.judge_name) AS name,
               COUNT(*) AS ballots,
               MIN(t.season) AS first_season,
               MAX(t.season) AS last_season
        FROM ballots b
        JOIN matches m ON m.match_id = b.match_id
        JOIN tournaments t ON t.tourn_id = m.tourn_id
        WHERE b.judge_name IS NOT NULL AND TRIM(b.judge_name) <> ''
        GROUP BY b.judge_id"""))
    # The tournaments a judge actually sat at. Previously judges had an EMPTY context
    # field, so "berkeley judges" or "who judged calparli" could not work at all.
    jtourn: dict[int, list[str]] = {}
    for r in conn.execute("""
            SELECT b.judge_id, t.name, COUNT(*) n
            FROM ballots b
            JOIN matches m ON m.match_id = b.match_id
            JOIN tournaments t ON t.tourn_id = m.tourn_id
            WHERE b.judge_id IS NOT NULL
            GROUP BY b.judge_id, t.tourn_id
            ORDER BY n DESC"""):
        bucket = jtourn.setdefault(r["judge_id"], [])
        if len(bucket) < 6:
            bucket.append(r["name"] or "")
    max_b = max((r["ballots"] for r in jrows), default=1)
    for r in jrows:
        f = fold(short(r["name"]))
        if not f:
            continue
        seasons_txt = ""
        if r["first_season"] and r["last_season"]:
            seasons_txt = " ".join(str(s) for s in
                                   range(r["first_season"], r["last_season"] + 1))
        seasons_txt += " " + " ".join(jtourn.get(r["judge_id"], ()))
        rows.append([
            "judge", r["judge_id"], r["name"], f,
            ALIAS_SEP.join(aliases(f)),
            fold(seasons_txt),
            _prom("judge", _log_scale(r["ballots"], max_b), 0.5,
                  recency(r["last_season"])),
        ])

    rows += _elim_rounds(conn, recency)

    return {
        "fields": ["kind", "ref", "label", "fold", "aka", "ctx", "prom"],
        "rows": rows,
    }


# How many rooms a round ran in -> what that round is called. Tabroom labels
# elimination rounds with a bare ordinal ("6", "9"), which is unsearchable, so the
# name is derived from the bracket width exactly as the page's roundName() does.
ELIM_NAME = {1: "finals", 2: "semifinals", 4: "quarterfinals", 8: "octofinals",
             16: "double octofinals", 32: "triple octofinals"}


def _elim_name(rooms: int) -> str:
    if rooms in ELIM_NAME:
        return ELIM_NAME[rooms]
    # Partial breaks round UP to the next full bracket, as the page does.
    for width in sorted(ELIM_NAME):
        if rooms <= width:
            return ELIM_NAME[width]
    return "elimination"


def _elim_rounds(conn: sqlite3.Connection, recency) -> list[list]:
    """Elimination rounds, as things you can search for.

    PRELIMS ARE DELIBERATELY EXCLUDED. There are 52,651 rated matches and only 4,239
    elimination rounds; the other 48,000 are "Round 3 at a local", which nobody
    searches for by name and which would cost roughly twelve times as much bundle for
    it. A prelim is still reachable through either debater's round history, which is
    where somebody actually looks for one.
    """
    rooms = {r["round_id"]: r["n"] for r in conn.execute("""
        SELECT round_id, COUNT(*) n FROM matches GROUP BY round_id""")}
    out: list[list] = []
    for r in conn.execute("""
            SELECT m.match_id, m.round_id, t.name AS tourn, t.season,
                   ge.name AS gov, oe.name AS opp,
                   ge.code AS gov_code, oe.code AS opp_code
            FROM matches m
            JOIN rounds rd ON rd.round_id = m.round_id
            JOIN tournaments t ON t.tourn_id = m.tourn_id
            LEFT JOIN entries ge ON ge.entry_id = m.gov_entry
            LEFT JOIN entries oe ON oe.entry_id = m.opp_entry
            WHERE rd.is_elim = 1"""):
        name = _elim_name(rooms.get(r["round_id"], 1))
        gov, opp = r["gov"] or "?", r["opp"] or "?"
        label = f"{r['tourn']} {r['season']} {name}: {gov} vs {opp}"
        # The name field is what a person types: the tournament and the round.
        # The teams go in context, so a round cannot outrank the debaters themselves.
        out.append([
            "round", r["match_id"], label,
            fold(f"{r['tourn']} {name}"),
            ALIAS_SEP.join(dict.fromkeys(
                [fold(f"{r['tourn']} {r['season']} {name}"),
                 fold(f"{name} {r['season']}")])),
            fold(f"{r['season']} {gov} {opp} {r['gov_code'] or ''} "
                 f"{r['opp_code'] or ''}"),
            _prom("round", 1.0 if name in ("finals", "semifinals") else 0.5,
                  0.5, recency(r["season"])),
        ])
    return out


def deletions(term: str, max_edits: int = 1) -> set[str]:
    """Every string reachable from ``term`` by deleting up to ``max_edits`` chars.

    The SymSpell insight (Garbe): a substitution, transposition or insertion in the
    QUERY is a deletion in the dictionary term, so an index of deletions catches all
    four edit types while only ever generating deletes. That makes it roughly 1,870x
    faster than a BK-tree at edit distance 3 and about three orders of magnitude
    faster than generating candidate edits of the query.

    Deliberately NOT shipped in the bundle. A distance-2 index over this corpus is
    ~2.9M entries, and the page can build a distance-1 index at load in one pass over
    the folded names - the same reason the folded strings and derivable aliases are
    not shipped either. What ships is the recipe and the measured gain.
    """
    out = {term}
    frontier = {term}
    for _ in range(max_edits):
        nxt: set[str] = set()
        for s in frontier:
            for i in range(len(s)):
                nxt.add(s[:i] + s[i + 1:])
        out |= nxt
        frontier = nxt
    return out


def compact(conn: sqlite3.Connection,
           optout_ids: frozenset[int] = frozenset()) -> dict:
    """What the bundle should actually carry: only the parts that are NOT derivable.

    The full ``build()`` table came to 4.32 MB, 19.8% of the bundle, and the
    shareable copy is already trimmed to fit 16 MB. Almost all of that bulk was
    material the page can produce itself from data it already has:

    * the folded name - modern JS does the whole of ``fold`` in a few lines
      (``normalize('NFKD')``, drop ``\\p{M}``, map the punctuation, lowercase);
    * the surname / "surname forename" / initial aliases - pure functions of the
      folded name, and 74,245 of the 74,245 alias forms were dominated by these;
    * the context - school, seasons and partners are all in the bundle already.

    Five things are NOT derivable, and those are what ship:

    ``prom``       per-entity prominence, which needs the whole corpus to normalise
                   (log-scaled activity, rating percentile, recency). One integer
                   each, and shipping it guarantees the page ranks by the formula
                   that was actually measured rather than a re-derivation of it.
    ``nicknames``  the short-form table. Not derivable from anything.
    ``fold``       the punctuation map, so the page's folder and this one cannot
                   drift apart - a fold applied to only one side of a comparison
                   silently breaks exact matching, which is how "O´Connor" became
                   unfindable in the first place.
    ``rounds``     elimination rounds as searchable entities. Tabroom labels them
                   with a bare ordinal ("6"), so the name has to be derived from the
                   bracket width, and the two team labels have to be joined in -
                   neither is available to the page from what it already carries.
    ``codes``      Tabroom entry codes per partnership ("Dalton GL",
                   "Bentley Pracar & Booth"). This is what a pairing sheet calls a
                   team, so it is what somebody reading one types, and it exists
                   nowhere else in the bundle.
    """
    full = build(conn)
    F = {n: i for i, n in enumerate(full["fields"])}

    # Grouped by kind as two parallel arrays, so the kind string is stored once
    # instead of 34,116 times and the payload is pure numbers where the ref is an id.
    #
    # Teams are omitted. Their ref is the team NAME, and 9,877 long string keys were
    # a quarter of this payload on their own - while being the least useful class to
    # rank, since the page already ships `pair_elo` and `rounds` per partnership and
    # can order them directly. Everything else keys on an integer id, except schools,
    # which are few enough not to matter.
    prom: dict[str, dict[str, list]] = {}
    for r in full["rows"]:
        kind = r[F["kind"]]
        if kind == "team":
            continue
        slot = prom.setdefault(kind, {"ref": [], "prom": []})
        slot["ref"].append(r[F["ref"]])
        slot["prom"].append(r[F["prom"]])
    # Rounds as IDS, not as text. Shipping label+fold+aka+ctx repeated the same
    # words four times over and cost 1.25 MB; the page can render the label from
    # `tourns`, the bracket name and `byId`, all of which it already has.
    rounds = _elim_round_refs(conn, optout_ids)

    # Entry codes, keyed by the person pair rather than the team name, and only the
    # SHORT forms. Tabroom emits two styles: "Dalton GL" (school plus initials) and
    # "Bentley Pracar & Booth" (school plus surnames). The second is just the school
    # and the team name, both already in the bundle, so shipping it duplicated 0.6 MB
    # of text to add nothing. The initialled form is the one that is unguessable, and
    # it is what a pairing sheet actually prints.
    codes = _short_entry_codes(conn, optout_ids)
    return {
        "prom": prom,
        "rounds": {"fields": ["match_id", "tourn_id", "bracket", "gov", "opp"],
                   "rows": rounds, "bracket_names": BRACKET_ORDER},
        "codes": {"fields": ["person_a", "person_b", "codes"], "rows": codes},
        "nicknames": {k: list(v) for k, v in NICKNAMES.items()},
        "fold": {"punct": {f"{k:04X}": v for k, v in _PUNCT.items()},
                 "keep": "a-z0-9'- "},
        "prom_shape": {"base": BASE, "span": SPAN,
                       "weights": {"activity": 0.45, "quality": 0.35,
                                   "recency": 0.20}},
    }


BRACKET_ORDER = ["finals", "semifinals", "quarterfinals", "octofinals",
                 "double octofinals", "triple octofinals", "elimination"]


def _elim_round_refs(conn: sqlite3.Connection,
                     optout_ids: frozenset[int] = frozenset()) -> list[list]:
    """Elimination rounds as ``[match_id, tourn_id, bracket, gov_ids, opp_ids]``.

    ``bracket`` indexes BRACKET_ORDER. Person ids rather than names, so the page
    renders from ``byId`` and nothing is stored twice.

    An opted-out person's id is dropped from whichever side they were on - the
    round itself still happened and the opponent's context is real, but this
    structure has no name field to fall back to (unlike ``_results``), so
    there is nothing safe to display for them here at all. See
    npdl_elo/optout.py.
    """
    rooms = {r["round_id"]: r["n"] for r in conn.execute(
        "SELECT round_id, COUNT(*) n FROM matches GROUP BY round_id")}
    roster: dict[int, list[int]] = {}
    for r in conn.execute("SELECT entry_id, person_id FROM entry_debaters"):
        if r["person_id"] in optout_ids:
            continue
        roster.setdefault(r["entry_id"], []).append(r["person_id"])
    out = []
    for r in conn.execute("""
            SELECT m.match_id, m.tourn_id, m.round_id, m.gov_entry, m.opp_entry
            FROM matches m JOIN rounds rd ON rd.round_id = m.round_id
            WHERE rd.is_elim = 1"""):
        name = _elim_name(rooms.get(r["round_id"], 1))
        out.append([r["match_id"], r["tourn_id"], BRACKET_ORDER.index(name),
                    roster.get(r["gov_entry"], []), roster.get(r["opp_entry"], [])])
    return out


def _short_entry_codes(conn: sqlite3.Connection,
                       optout_ids: frozenset[int] = frozenset()) -> list[list]:
    """Per person-pair, the entry codes that are not just school plus surnames.

    A pair with either member opted out is dropped entirely, not redacted -
    the code is often just their two surnames ("Bentley Pracar & Booth") and
    there is no way to blank one half of a short string without changing what
    the other half would search-match on. See npdl_elo/optout.py.
    """
    by_pair: dict[frozenset, set[str]] = {}
    for r in conn.execute("""
            SELECT e.code, e.name, e.school, GROUP_CONCAT(ed.person_id) AS pids
            FROM entries e JOIN entry_debaters ed ON ed.entry_id = e.entry_id
            WHERE e.code IS NOT NULL AND TRIM(e.code) <> ''
            GROUP BY e.entry_id"""):
        pids = frozenset(int(x) for x in (r["pids"] or "").split(",") if x)
        if len(pids) != 2 or pids & optout_ids:
            continue
        code = fold(r["code"])
        # Drop the form that is merely "<school> <surname> <surname>" - the page can
        # already build that from the school and the team name.
        surnames = {t for t in fold(r["name"] or "").split() if len(t) > 2}
        school = set(fold(r["school"] or "").split())
        rest = [t for t in code.split() if t not in surnames and t not in school]
        if not rest:
            continue
        by_pair.setdefault(pids, set()).add(code)
    out = []
    for pids, forms in by_pair.items():
        a, b = sorted(pids)
        out.append([a, b, ALIAS_SEP.join(sorted(forms))])
    return out


def stats(index: dict) -> dict:
    """Summary for the data-quality table. Takes the FULL build(), not compact()."""
    by_kind: dict[str, int] = {}
    for row in index["rows"]:
        by_kind[row[0]] = by_kind.get(row[0], 0) + 1
    folded = sum(1 for row in index["rows"] if row[3])
    with_aka = sum(1 for row in index["rows"] if row[4])
    alias_forms = sum(len(row[4].split(ALIAS_SEP)) for row in index["rows"] if row[4])
    return {"entities": len(index["rows"]), "by_kind": by_kind,
            "folded": folded, "with_aliases": with_aka,
            "alias_forms": alias_forms}
