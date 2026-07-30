"""Natural-language questions over the debate database, parsed locally.

Why a parser and not embeddings
-------------------------------
The obvious modern move is to embed the question and the entities and take cosine
similarity. It is the wrong tool here, for three reasons that are specific to this
data rather than general objections:

*Names have no semantics.* "Keira Chatwin" and "Kyler Parker" are equidistant from
everything. An embedding of a debater's name carries no information a string match
does not already have, and 38,355 entities at even 64 int8 dimensions is 2.4 MB
against a bundle already at 18 MB.

*The questions are compositional, not fuzzy.* "best novice from Oregon in 2023 with
at least 20 rounds" is four filters, a metric and a superlative. Similarity gives a
ranked blur; what the question needs is a WHERE clause. Getting one term wrong -
2023 versus 2024 - produces a confidently wrong answer that looks right, which is
worse than a miss.

*It has to be explainable.* A leaderboard answer that cannot show its filters is not
checkable. This returns the plan it inferred, so a wrong answer is visibly wrong.

So this is a slot-filling semantic parser: resolve the entity mentions, then read
the intent, metric, filters and limit off a lexicon. It runs in well under a
millisecond, needs no model, and every stage is inspectable.

The pipeline
------------
1. **fold** the question through ``search.fold`` - the same normaliser the index
   uses, so a question can be typed with any apostrophe and no diacritics.
2. **link entities** by longest-match over the search index, with a SymSpell tier
   for misspelled names. A span that resolves to a debater, school, tournament,
   judge or team is consumed so the lexicon never re-reads it as a keyword.
3. **read the lexicon** for intent, metric, direction, comparators, limit, and the
   filters (season, division, region, elim/prelim, round thresholds).
4. **plan**: emit a structured query.
5. **execute** against SQLite, or hand the plan to the page to run on the bundle.

``QueryPlan`` is deliberately JSON-shaped: ``lexicon()`` ships in the bundle so the
page can implement stages 2-4 as an interpreter over shipped data rather than a
second copy of this logic that drifts.
"""
from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass, field, asdict

from . import search

# --- lexicon ----------------------------------------------------------------
# Every phrase is stored FOLDED, because the question is folded before matching.
# Longer phrases are matched first, so "win rate" beats "win".

INTENT = {
    "rank": ("best", "top", "greatest", "strongest", "highest", "leading",
             "worst", "lowest", "weakest", "who is the", "who are the",
             "who was the", "who were the", "rank", "ranking", "leaderboard",
             "show me the", "list the", "list"),
    "count": ("how many", "how much", "number of", "count"),
    "aggregate": ("average", "mean", "median", "total", "sum", "typical"),
    "h2h": ("beat", "beaten", "lost to", "lose to", "against", "versus", "vs",
            "head to head", "record against", "faced", "played"),
    "lookup": ("who is", "who was", "tell me about", "profile", "stats for",
               "how good is", "how good was", "what is", "rating of"),
    "compare": ("compare", "better than", "worse than", "stronger than",
                "higher rated than"),
    "rounds": ("final", "finals", "semifinal", "semifinals", "quarterfinal",
               "quarterfinals", "octofinal", "octofinals", "elimination",
               "elim", "elims", "bracket", "outround", "outrounds"),
    # "vesta thomas mlk round 3 opponents" - who did this pair face in that round.
    "opponents": ("opponent", "opponents", "opposition", "who did they face",
                  "who they faced", "faced", "facing", "played against",
                  "up against", "drew", "matchup", "match up", "against who",
                  "against whom", "other team", "opposing team"),
    "partners": ("partner", "partners", "partnered with", "teammate",
                 "teammates", "who did they debate with"),
}

# Which entity the question is about. Checked after intent so "judge" in
# "which judge" sets the subject rather than being read as an entity mention.
SUBJECT = {
    "debater": ("debater", "debaters", "competitor", "competitors", "student",
                "students", "speaker", "speakers", "person", "people", "kid",
                "kids", "novice", "novices"),
    "team": ("team", "teams", "partnership", "partnerships", "pair", "pairs",
             "duo", "duos"),
    "judge": ("judge", "judges", "critic", "critics", "adjudicator"),
    "school": ("school", "schools", "program", "programs", "programme"),
    "tournament": ("tournament", "tournaments", "tourney", "tourneys", "invitational",
                   "competition", "competitions"),
    "round": ("round", "rounds", "debate", "debates", "match", "matches"),
}

# metric -> (column, needs-join, human label, higher-is-better)
METRIC = {
    "elo": ("elo", None, "rating", True),
    "peak": ("peak_elo", None, "peak rating", True),
    "rounds": ("rounds", None, "rounds", True),
    "wins": ("wins", None, "wins", True),
    "win_pct": ("win_pct", None, "win rate", True),
    "speaks": ("z_adj_mean", "speaks", "speaker points", True),
    "speaks_raw": ("avg", "speaks", "raw speaker average", True),
    "sos": ("sos", None, "strength of schedule", True),
    "seasons": ("seasons", None, "seasons active", True),
    "reliability": ("elo_rel", None, "rating reliability", True),
    "ballots": ("ballots", None, "ballots judged", True),
    "dissent": ("dissent", "judge", "dissent rate", True),
    "generosity": ("generosity", "judge", "speaker-point generosity", True),
    "gov_rate": ("gov_rate", "judge", "government win rate", True),
}

METRIC_WORDS = {
    "elo": ("elo", "rating", "rated", "ranking points", "points"),
    "peak": ("peak", "peak rating", "highest rating", "best ever", "ceiling"),
    "rounds": ("round", "rounds", "experience", "matches", "debates"),
    "wins": ("win", "wins", "victories", "won"),
    "win_pct": ("win rate", "win percentage", "win pct", "winning percentage",
                "percentage of rounds", "win ratio"),
    "speaks": ("speaks", "speaker points", "speaker score", "speaker average",
               "adjusted speaks"),
    "sos": ("strength of schedule", "sos", "schedule strength", "opposition"),
    "seasons": ("seasons", "years active", "longevity"),
    "reliability": ("reliability", "how established", "confidence"),
    "ballots": ("ballots", "ballots judged", "rounds judged", "workload"),
    "dissent": ("dissent", "dissent rate", "disagree", "disagreement",
                "votes against"),
    "generosity": ("generosity", "generous", "harsh", "stingy"),
    "gov_rate": ("gov rate", "government rate", "gov bias", "side bias"),
}

DIRECTION_DESC = ("best", "top", "highest", "most", "greatest", "strongest",
                  "leading", "biggest", "largest", "longest")
DIRECTION_ASC = ("worst", "lowest", "least", "fewest", "weakest", "smallest",
                 "shortest")

DIVISION = {
    "novice": ("novice", "novices", "nov"),
    "open": ("open", "varsity"),
    "jv": ("jv", "junior varsity"),
}

# Region names people type, mapped to the NPDL's own region codes. The codes are
# what the data carries ("CA1", "OR"); nobody types those.
REGION = {
    "OR": ("oregon", "portland", "pacific northwest", "pnw"),
    "NY": ("new york", "nyc", "new york city"),
    "NJ": ("new jersey",),
    "CT": ("connecticut",),
    "PA": ("pennsylvania", "philadelphia", "philly"),
    "Florida": ("florida",),
    "Texas": ("texas",),
    "Massachusetts": ("massachusetts", "boston"),
    "North Carolina": ("north carolina",),
    "Nevada": ("nevada", "las vegas"),
    "DC": ("washington dc", "dc"),
    # California splits into four NPDL regions, so a bare "california" cannot pick
    # one - it becomes a prefix match the executor widens.
    "CA": ("california", "cali", "bay area", "socal", "norcal",
           "southern california", "northern california"),
    "CA1": ("ca1",), "CA2": ("ca2",), "CA3": ("ca3",), "CA4": ("ca4",),
}

TITLE_WORDS = {
    "ATGM": ("atgm", "all time grandmaster", "all-time grandmaster", "pantheon"),
    "GM": ("gm", "grandmaster", "grand master"),
    "IM": ("im", "international master"),
    "FM": ("fm", "master"),
    "CM": ("cm", "candidate master"),
}

# Career-best break. These need an explicit "made"/"reached"/"broke", because a bare
# "octofinals" means the BRACKET ("who did Chatwin beat in octofinals") and reading it
# as a career-best break silently rewrote the question.
BREAK_WORDS = {
    "final": ("made finals", "reached finals", "made the final",
              "reached the final", "won the tournament"),
    "semis": ("made semis", "reached semis", "made semifinals",
              "reached semifinals"),
    "quarters": ("made quarters", "reached quarters", "made quarterfinals",
                 "reached quarterfinals"),
    "octos": ("broke", "broken", "made octos", "reached octos",
              "made octofinals", "made elims", "broke to elims"),
}

# Comparators, longest first so "at least" beats "least".
COMPARATOR = [
    ("at least", ">="), ("no fewer than", ">="), ("or more", ">="),
    ("at most", "<="), ("no more than", "<="), ("or fewer", "<="),
    ("more than", ">"), ("greater than", ">"), ("over", ">"), ("above", ">"),
    ("fewer than", "<"), ("less than", "<"), ("under", "<"), ("below", "<"),
    ("exactly", "="),
]

STOP = frozenset("""a an the of in on at for from to with and or is are was were
be been being do does did has have had how what which who whom whose that this
these those it its their his her they them there here me my show tell give find
list all any some most me please can you i want need about""".split())

def _reserved() -> frozenset:
    """Every single word the grammar needs, which therefore cannot be an entity.

    Without this, "best novice from Oregon" linked "best" to the debater George Best
    and "novice" to whatever it fuzzy-matched. A word the parser depends on must not
    be consumed by entity linking, however prominent the person who shares it.
    """
    words: set[str] = set()
    for group in (INTENT, SUBJECT, METRIC_WORDS, DIVISION, TITLE_WORDS,
                  BREAK_WORDS, REGION):
        for phrases in group.values():
            for phrase in phrases:
                words.update(phrase.split())
    for phrase, _op in COMPARATOR:
        words.update(phrase.split())
    words.update(DIRECTION_DESC)
    words.update(DIRECTION_ASC)
    words.update(("round", "rounds", "rd", "season", "year", "years", "vs",
                  "elim", "elims", "prelim", "prelims"))
    words.update(search.BRACKET_ORDER)
    return frozenset(words)


SEASON_RE = re.compile(r"\b(20\d\d)(?:\s*[-/]\s*(\d\d|20\d\d))?\b")
NUMBER_RE = re.compile(r"\b(\d+)\b")
# "round 3", "r3", "round three" - a PRELIM round, identified by its label.
ROUND_RE = re.compile(r"\b(?:round|rd|r)\s*(\d{1,2})\b")
ROUND_WORD_RE = re.compile(
    r"\brounds?\s+(one|two|three|four|five|six|seven|eight|nine|ten)\b")
RESERVED = _reserved()


@dataclass
class Mention:
    """An entity the question named."""
    kind: str
    ref: object
    label: str
    span: tuple[int, int]
    score: float = 0.0


@dataclass
class Filter:
    field: str
    op: str
    value: object

    def describe(self) -> str:
        return f"{self.field} {self.op} {self.value}"


@dataclass
class QueryPlan:
    """A structured reading of the question. JSON-shaped on purpose."""
    question: str
    intent: str = "rank"
    subject: str = "debater"
    metric: str = "elo"
    direction: str = "desc"
    limit: int = 10
    filters: list[Filter] = field(default_factory=list)
    mentions: list[Mention] = field(default_factory=list)
    bracket: str | None = None
    unparsed: list[str] = field(default_factory=list)
    confidence: float = 0.0

    def to_json(self) -> dict:
        d = asdict(self)
        d["filters"] = [asdict(f) for f in self.filters]
        d["mentions"] = [asdict(m) for m in self.mentions]
        return d

    def explain(self) -> str:
        """A sentence a reader can check the answer against."""
        m = METRIC.get(self.metric, (None, None, self.metric, True))[2]
        bits = []
        if self.intent == "rank":
            word = "highest" if self.direction == "desc" else "lowest"
            bits.append(f"{self.subject}s by {word} {m}, top {self.limit}")
        elif self.intent == "count":
            bits.append(f"count of {self.subject}s")
        elif self.intent == "aggregate":
            bits.append(f"average {m} over {self.subject}s")
        elif self.intent == "h2h":
            who = " vs ".join(x.label for x in self.mentions) or "?"
            bits.append(f"head-to-head record: {who}")
        elif self.intent == "lookup":
            bits.append(f"profile of {self.mentions[0].label if self.mentions else '?'}")
        elif self.intent == "rounds":
            bits.append(f"{self.bracket or 'elimination'} rounds")
        for f in self.filters:
            bits.append(f.describe())
        if self.unparsed:
            bits.append("ignored: " + " ".join(self.unparsed))
        return "; ".join(bits)


# --- entity linking ---------------------------------------------------------

class Linker:
    """Resolves entity mentions using the search index."""

    def __init__(self, index: dict):
        self.F = {n: i for i, n in enumerate(index["fields"])}
        self.rows = index["rows"]
        # phrase -> best row, by prominence. Names AND alias forms, so "chatwin"
        # and "keira chatwin" both resolve.
        self.exact: dict[str, int] = {}
        self.max_words = 1
        for i, r in enumerate(self.rows):
            forms = [r[self.F["fold"]]]
            aka = r[self.F["aka"]]
            if aka:
                forms += aka.split(search.ALIAS_SEP)
            for form in forms:
                if not form or len(form) < 3:
                    continue
                self.max_words = max(self.max_words, form.count(" ") + 1)
                cur = self.exact.get(form)
                if cur is None or r[self.F["prom"]] > self.rows[cur][self.F["prom"]]:
                    self.exact[form] = i
        self.max_words = min(self.max_words, 6)
        # SymSpell tier over single tokens, for misspelled names.
        self.dels: dict[str, list[int]] = {}
        for form, i in self.exact.items():
            if " " in form:
                continue
            for d in search.deletions(form, 1):
                self.dels.setdefault(d, []).append(i)

    def link(self, tokens: list[str], want: set[str] | None = None
             ) -> list[Mention]:
        """Longest-match entity linking, left to right, non-overlapping."""
        out: list[Mention] = []
        i = 0
        n = len(tokens)
        while i < n:
            hit = None
            for width in range(min(self.max_words, n - i), 0, -1):
                phrase = " ".join(tokens[i:i + width])
                # A single stopword or grammar keyword is never an entity; a longer
                # phrase may legitimately contain one ("the nueva school").
                if width == 1 and (phrase in STOP or phrase in RESERVED
                                   or len(phrase) < 3):
                    continue
                row = self.exact.get(phrase)
                if row is None and width == 1:
                    row = self._fuzzy(phrase)
                if row is None:
                    continue
                r = self.rows[row]
                if want and r[self.F["kind"]] not in want:
                    continue
                hit = Mention(r[self.F["kind"]], r[self.F["ref"]],
                              r[self.F["label"]], (i, i + width),
                              float(r[self.F["prom"]]))
                i += width
                break
            if hit:
                out.append(hit)
            else:
                i += 1
        return out

    def _fuzzy(self, token: str) -> int | None:
        """One-edit fallback, so a misspelled surname still resolves.

        Deliberately strict. A loose version matched "parli" to the debater "Pearl"
        and "oregon" to "Yale Invitational", which is worse than not matching: a
        wrong entity silently rewrites the whole question. So a candidate must be at
        least six characters, share the first letter, and be within one edit of a
        similar-length form.
        """
        if len(token) < 6 or token in RESERVED or token in STOP:
            return None
        best, best_prom = None, -1
        for d in search.deletions(token, 1):
            for i in self.dels.get(d, ()):
                form = self.rows[i][self.F["fold"]]
                cand = form.split()[-1] if " " in form else form
                if not cand or cand[0] != token[0]:
                    continue
                if abs(len(cand) - len(token)) > 1:
                    continue
                prom = self.rows[i][self.F["prom"]]
                if prom > best_prom:
                    best, best_prom = i, prom
        return best


# --- parsing ----------------------------------------------------------------

def _find_phrase(text: str, phrases) -> str | None:
    for p in sorted(phrases, key=len, reverse=True):
        if re.search(rf"(?<![a-z]){re.escape(p)}(?![a-z])", text):
            return p
    return None


def parse(question: str, linker: Linker) -> QueryPlan:
    """Question -> QueryPlan. Never raises; an unreadable question plans a default."""
    folded = search.fold(question)
    plan = QueryPlan(question=question)
    tokens = folded.split()

    # 1. Entities first, so their words are not read as keywords.
    plan.mentions = linker.link(tokens)
    consumed = set()
    for m in plan.mentions:
        consumed.update(range(*m.span))
    rest_tokens = [t for i, t in enumerate(tokens) if i not in consumed]
    rest = " ".join(rest_tokens)

    hits = 0

    # 1b. Comparator thresholds are extracted and REMOVED before anything else
    #     reads the text. "at least 20 rounds" otherwise triggered the direction word
    #     "least" and set the ranking metric to "rounds" from the threshold's own
    #     field - two wrong slots from one correct phrase.
    threshold: tuple[str, int] | None = None
    for phrase, op in COMPARATOR:
        mm = re.search(rf"{re.escape(phrase)}\s+(\d+)", rest)
        if not mm:
            mm = re.search(rf"(\d+)\s+{re.escape(phrase)}", rest)
        if mm:
            span = mm.span()
            tail = rest[span[1]:span[1] + 24]
            field_name = "rounds"
            for key, words in METRIC_WORDS.items():
                if _find_phrase(tail, words):
                    field_name = key
                    break
            threshold = (field_name, int(mm.group(1)))
            # Remove the phrase, its number, and the field word that follows it.
            rest = (rest[:span[0]] + " " + re.sub(
                r"^\s*\w+", "", rest[span[1]:], count=1)).strip()
            rest_tokens = rest.split()
            hits += 1
            break

    # 2. Subject.
    for subj, words in SUBJECT.items():
        if _find_phrase(rest, words):
            plan.subject = subj
            hits += 1
            break
    else:
        # No explicit subject: infer from the mentions.
        kinds = [m.kind for m in plan.mentions]
        if "judge" in kinds:
            plan.subject = "judge"
        elif "tournament" in kinds and _find_phrase(rest, INTENT["rounds"]):
            plan.subject = "round"

    # 3. Intent. Order matters: h2h and count are more specific than rank.
    for intent in ("opponents", "partners", "h2h", "count", "aggregate",
                   "compare", "rounds", "lookup", "rank"):
        if _find_phrase(rest, INTENT[intent]):
            plan.intent = intent
            hits += 1
            break
    else:
        # A bare entity with no verb is a lookup; anything else is a ranking.
        plan.intent = "lookup" if len(plan.mentions) == 1 else "rank"

    if plan.intent == "h2h" and len(plan.mentions) < 2:
        # "who beat Gordon" is a relation, not a two-sided record.
        plan.intent = "rank" if not plan.mentions else "lookup"
    if plan.intent == "h2h" and len(plan.mentions) == 1:
        # "who did Chatwin beat in octofinals" - one person named, so this is the
        # set of opponents they defeated, not a two-sided record.
        plan.intent = "opponents"
        plan.filters.append(Filter("outcome", "=", "won"))
    if plan.intent in ("opponents", "partners"):
        # The subject of the answer is a team, whoever was named.
        plan.subject = "team" if plan.intent == "opponents" else "debater"
        if not any(m.kind == "debater" for m in plan.mentions):
            # Named a team rather than two debaters; that is fine.
            pass

    # 3b. A specific prelim round: "round 3". Checked before the bracket, because
    #     "round 3" is a prelim and must not be read as an elimination round.
    WORDS10 = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6,
               "seven": 7, "eight": 8, "nine": 9, "ten": 10}
    rnum = ROUND_RE.search(folded) or ROUND_RE.search(rest)
    rword = ROUND_WORD_RE.search(folded)
    if rnum:
        plan.filters.append(Filter("round_label", "=", rnum.group(1)))
        hits += 1
    elif rword:
        plan.filters.append(Filter("round_label", "=",
                                   str(WORDS10[rword.group(1)])))
        hits += 1

    # 4. Bracket, for round questions.
    for name in search.BRACKET_ORDER:
        if _find_phrase(rest, (name, name.replace("finals", "s"))):
            plan.bracket = name
            if plan.intent not in ("count", "aggregate"):
                plan.intent = "rounds"
                plan.subject = "round"
            hits += 1
            break
    else:
        if _find_phrase(rest, ("elim", "elims", "elimination", "outround",
                               "outrounds", "bracket")):
            plan.bracket = "elimination"
            hits += 1

    # 5. Metric.
    for key, words in METRIC_WORDS.items():
        if _find_phrase(rest, words):
            plan.metric = key
            hits += 1
            break
    else:
        if plan.subject == "judge":
            plan.metric = "ballots"
        elif plan.intent == "count":
            plan.metric = "rounds"

    # 6. Direction.
    if _find_phrase(rest, DIRECTION_ASC):
        plan.direction = "asc"
        hits += 1
    elif _find_phrase(rest, DIRECTION_DESC):
        plan.direction = "desc"
        hits += 1

    # 7. Filters from the mentions.
    for m in plan.mentions:
        if m.kind == "school":
            plan.filters.append(Filter("school", "=", m.ref))
        elif m.kind == "tournament":
            plan.filters.append(Filter("tournament", "=", m.ref))

    # 8. Season. "2023-24" and "2023" both mean season 2023.
    for match in SEASON_RE.finditer(folded):
        plan.filters.append(Filter("season", "=", int(match.group(1))))
        hits += 1
        break

    # 9. Division, region, title, break depth.
    for div, words in DIVISION.items():
        if _find_phrase(rest, words):
            plan.filters.append(Filter("division", "=", div))
            hits += 1
            break
    for code, words in TITLE_WORDS.items():
        if _find_phrase(rest, words):
            plan.filters.append(Filter("title", "=", code))
            hits += 1
            break
    # Region. Longest phrase across ALL codes, so "north carolina" is not read as
    # two separate hits and "ca1" beats "california".
    best_region, best_len = None, 0
    for code, words in REGION.items():
        hit = _find_phrase(rest, words)
        if hit and len(hit) > best_len:
            best_region, best_len = code, len(hit)
    if best_region:
        plan.filters.append(Filter("region", "=", best_region))
        hits += 1
    for depth, words in BREAK_WORDS.items():
        if _find_phrase(rest, words):
            plan.filters.append(Filter("best_break", "=", depth))
            hits += 1
            break

    # 10. The threshold pulled out in step 1b.
    if threshold:
        for phrase, op in COMPARATOR:
            if re.search(rf"(?<![a-z]){re.escape(phrase)}(?![a-z])",
                         search.fold(question)):
                plan.filters.append(Filter(threshold[0], op, threshold[1]))
                break
        else:
            plan.filters.append(Filter(threshold[0], ">=", threshold[1]))

    # 11. Limit: "top 10", "5 best", "top three".
    WORD_NUM = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6,
                "seven": 7, "eight": 8, "nine": 9, "ten": 10, "twenty": 20,
                "fifty": 50, "hundred": 100}
    limit = None
    mm = re.search(r"\b(?:top|first|best|worst|bottom)\s+(\d+)\b", rest)
    if mm:
        limit = int(mm.group(1))
    else:
        mm = re.search(r"\b(?:top|first|best|worst|bottom)\s+(\w+)\b", rest)
        if mm and mm.group(1) in WORD_NUM:
            limit = WORD_NUM[mm.group(1)]
    if limit is None:
        # A bare number that is not a season and not part of a comparator.
        used = {f.value for f in plan.filters if isinstance(f.value, int)}
        for num in NUMBER_RE.findall(rest):
            v = int(num)
            if v not in used and v <= 500 and not (1990 <= v <= 2100):
                limit = v
                break
    if limit is not None:
        plan.limit = max(1, min(limit, 500))
        hits += 1
    elif plan.intent == "lookup":
        plan.limit = 1
    elif _find_phrase(rest, ("who is the", "who was the", "best", "worst")) \
            and not _find_phrase(rest, ("top", "list", "show")):
        plan.limit = 1

    # 12. What was left over, so a wrong answer shows why.
    plan.unparsed = [t for t in rest_tokens if t not in STOP
                     and not t.isdigit()
                     and not any(t in " ".join(w) for w in
                                 list(METRIC_WORDS.values())
                                 + list(SUBJECT.values())
                                 + [sum(INTENT.values(), ())])]
    plan.confidence = min(1.0, hits / 4.0) if hits else 0.2
    return plan


def lexicon() -> dict:
    """The grammar, for the page to interpret rather than reimplement."""
    return {
        "intent": {k: list(v) for k, v in INTENT.items()},
        "subject": {k: list(v) for k, v in SUBJECT.items()},
        "metric": {k: list(v) for k, v in METRIC_WORDS.items()},
        "metric_columns": {k: {"column": v[0], "join": v[1], "label": v[2],
                               "higher_is_better": v[3]}
                           for k, v in METRIC.items()},
        "direction": {"desc": list(DIRECTION_DESC), "asc": list(DIRECTION_ASC)},
        "division": {k: list(v) for k, v in DIVISION.items()},
        "region": {k: list(v) for k, v in REGION.items()},
        "title": {k: list(v) for k, v in TITLE_WORDS.items()},
        "break": {k: list(v) for k, v in BREAK_WORDS.items()},
        "comparator": [[p, op] for p, op in COMPARATOR],
        "stopwords": sorted(STOP),
        "brackets": search.BRACKET_ORDER,
    }
