"""The searchable vocabulary, derived from the schema rather than typed out.

The first version of the question parser enumerated phrases: a tuple of synonyms per
metric, per subject, per filter. That does not scale and it is the wrong shape - every
new column needs a new list, every phrasing nobody thought of fails silently, and the
lists grow without ever being complete. "winrate" failing because the list said "win
rate" is not a language problem, it is a design problem.

So the vocabulary is **discovered**:

*Columns* become terms by splitting their own names. ``win_pct`` yields "win", "pct",
"win pct"; ``z_adj_mean`` yields "z", "adj", "mean". Add a column to the database and
it is searchable, with no code change.

*Values* become terms by querying them. The divisions are whatever ``divisions``
actually contains; the regions are whatever the school directory has; the break depths
are whatever ``best_break`` holds. Nothing is asserted about what the data contains.

*Entities* come from the search index, which already knows every name, alias, acronym
and entry code.

Matching is then fuzzy rather than exact, using the same machinery as the search
index: fold, prefix, stem, one edit. That is what makes "winrate" reach ``win_pct``,
"partnership" reach the partnerships table, and "speaks" reach ``z_adj_mean``, without
any of those three strings being written down here.

A small SEED remains, and it is genuinely irreducible: no amount of introspection
reveals that "elo" and "rating" are the same idea, or that "grandmaster" is a title
code. It is kept to the mappings that a column name cannot imply.
"""
from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass

from . import search

# Irreducible seed: things the schema cannot tell you. Deliberately small - if this
# starts growing per-question, the matcher is too weak rather than the seed too short.
SEED: dict[str, tuple[str, ...]] = {
    # column -> extra words that mean it but share no letters with its name.
    # MULTI-WORD entries matter as much as single ones: "strength of schedule" is the
    # canonical NAME of `sos`, and without it the greedy left-to-right scan matched
    # "strength" -> elo and never read "schedule", losing 37 of 724 metric labels.
    "elo": ("rating", "rated", "skill", "quality", "good"),
    "peak_elo": ("peak", "ceiling", "prime", "height", "peak rating",
                 "highest rating", "highest ever", "best ever"),
    # "seasoned" is here because it STEMS to "season", so "most seasoned" was
    # matching the `seasons` column instead of meaning experience.
    "rounds": ("experience", "activity", "debates", "matches", "seasoned",
               "most seasoned", "prolific", "most prolific"),
    "win_pct": ("winrate", "winratio", "record", "win rate", "win pct",
                "win percentage", "winning percentage", "best record"),
    "z_adj_mean": ("speaks", "speaker", "speaking", "points", "speaker points",
                   "speaker score", "speaker average", "highest scoring"),
    "sos": ("schedule", "opposition", "difficulty", "strength of schedule",
            "schedule strength", "toughest schedule", "hardest opposition",
            "strength of competition"),
    "elo_rel": ("reliability", "established", "trustworthy"),
    "dissent": ("dissent", "disagree", "disagreement", "split", "minority"),
    "generosity": ("generous", "harsh", "stingy", "inflated"),
    # NOT "judged" - it stems to the same thing as the `judge` SUBJECT, so "top 5
    # judges" was read as a ranking by ballot count of debaters. NOT "experience"
    # either; that already means `rounds`.
    "ballots": ("ballots", "workload", "busy", "busiest", "ballots judged"),
    "best_break": ("break", "broke", "deepest", "furthest"),
}

# Verb/interrogative -> intent. Generic language, not per-entity phrasing.
INTENT_SEED: dict[str, tuple[str, ...]] = {
    "count": ("how many", "how much", "number", "count", "tally"),
    "aggregate": ("average", "mean", "median", "typical", "total", "sum"),
    "h2h": ("beat", "beaten", "defeat", "defeated", "lost", "lose", "versus",
            "vs", "against", "head to head"),
    "opponents": ("opponent", "opponents", "opposition", "faced", "face",
                  "facing", "drew", "matchup", "opposing"),
    "partners": ("partner", "partners", "partnered", "teammate", "teammates",
                 "with"),
    "compare": ("compare", "comparison", "better", "worse"),
    # "who" is deliberately absent: it appears in most questions and is a far weaker
    # signal than a verb, so as an equal-weight term it beat "partner" in "who did X
    # partner with". A single mention with no metric already falls through to lookup.
    "lookup": ("profile", "about", "stats", "tell", "info", "information"),
    "rank": ("best", "top", "worst", "highest", "lowest", "rank", "ranking",
             "leaderboard", "list", "show", "greatest", "strongest", "leading"),
}

DIRECTION_SEED = {
    "desc": ("best", "top", "highest", "most", "greatest", "strongest", "leading",
             "biggest", "largest", "longest", "deepest"),
    "asc": ("worst", "lowest", "least", "fewest", "weakest", "smallest",
            "shortest"),
}

# Region names, which are the one enum whose codes nobody types. Discovered values
# give "CA1" and "OR"; these give the words people use for them.
REGION_SEED = {
    "OR": ("oregon", "portland", "pnw", "pacific northwest"),
    "NY": ("new york", "nyc"), "NJ": ("new jersey",), "CT": ("connecticut",),
    "PA": ("pennsylvania", "philadelphia", "philly"),
    "MA": ("massachusetts", "boston"), "DC": ("washington dc",),
    "CA": ("california", "cali", "bay area", "socal", "norcal"),
}

TITLE_SEED = {
    "ATGM": ("all time grandmaster", "pantheon"),
    "GM": ("grandmaster", "grand master"),
    "IM": ("international master",), "FM": ("master",),
    "CM": ("candidate master",),
}

STOP = frozenset("""a an the of in on at for from to with and or is are was were be
been being do does did has have had that this these those it its their his her they
them there here me my your our i you please can could would should what which whom
whose when where why get got give show tell find list all any some more most
by via per across among between during over under within into onto out up down
than then also just even only ever never both each every other others such same
who whom did does done had has have was were been being will would shall may might
must can could should ought am are is not no nor but if while as at so too very
one many much few several lot lots kind sort type way ways time times please thanks
thank ok okay hey hi hello""".split())

COMPARATOR = [("at least", ">="), ("no fewer than", ">="), ("or more", ">="),
              ("at most", "<="), ("no more than", "<="), ("or fewer", "<="),
              ("more than", ">"), ("greater than", ">"), ("over", ">"),
              ("above", ">"), ("fewer than", "<"), ("less than", "<"),
              ("under", "<"), ("below", "<"), ("exactly", "=")]

# Subjects map to a table and its key. Discovered columns hang off these.
SUBJECT_TABLE = {
    "debater": ("debater_ratings", "person_id"),
    "team": ("partnerships", "person_a"),
    "school": ("debater_ratings", "school"),
    "tournament": ("tournaments", "tourn_id"),
    "judge": ("ballots", "judge_id"),
    # Introspected for its columns only; `debater_speaks` is where `ballots` and the
    # speaker aggregates live, and without it "by ballots" matched no metric at all.
    "_speaks": ("debater_speaks", "person_id"),
    "round": ("matches", "match_id"),
}
# Words for each subject, generated from the table/subject name plus plurals; the
# only hand-written ones are the genuine synonyms.
SUBJECT_SEED = {
    "debater": ("debater", "competitor", "student", "speaker", "person", "kid",
                "individual"),
    "team": ("team", "partnership", "pair", "duo", "partners"),
    "school": ("school", "program", "programme", "academy", "club"),
    "tournament": ("tournament", "tourney", "invitational", "competition", "meet"),
    "judge": ("judge", "critic", "adjudicator", "panel"),
    "round": ("round", "debate", "match", "ballot"),
}

_WORD = re.compile(r"[a-z0-9]+")

# Numeric columns that identify or scope a row rather than measure it. `season` is the
# clearest: it is an integer, so type alone cannot exclude it, and "in 2023" would
# otherwise set the ranking metric to `season`.
_NOT_A_METRIC = frozenset((
    # team_elo is reachable as "elo" and the team executor selects the right column;
    # leaving it in made "best team by rating" resolve the metric to `team_elo`.
    "team_elo", "pair_elo", "pair_peak", "synergy",
    "season", "first_season", "last_season", "person_a", "person_b", "rank",
    "name_certain", "is_elim", "n_ballots", "gov_ballots", "opp_ballots",
    "section_id", "dropped", "avg_n", "z_n", "peak_window",
))


def _stems(w: str) -> set[str]:
    """Every plausible stem of a word, not one.

    A single-stem function has to choose, and choosing wrongly breaks matching
    silently: stripping "es" first turned "judges" into "judg" while "judge" stemmed
    to itself, so the plural of the commonest subject in the vocabulary matched
    nothing. Indexing and looking up ALL the candidates removes the choice.
    """
    out = {w}
    for suf in ("ies", "es", "s", "ing", "ed"):
        if len(w) > 3 and w.endswith(suf):
            out.add(w[: -len(suf)])
    if w.endswith("ies") and len(w) > 4:
        out.add(w[:-3] + "y")
    return out


@dataclass(frozen=True)
class Term:
    """One vocabulary entry: a phrase that means (slot, value)."""
    phrase: str
    slot: str          # metric | subject | intent | direction | filter | value
    value: object
    field: str | None = None   # for filter values, which column they constrain
    weight: float = 1.0


class Vocabulary:
    """Everything the parser can recognise, plus fuzzy lookup over it."""

    def __init__(self, conn: sqlite3.Connection | None = None):
        self.terms: dict[str, list[Term]] = {}
        self.max_words = 1
        self._seed()
        if conn is not None:
            self._from_schema(conn)
        # Stem and deletion indexes, for fuzzy matching.
        self.by_stem: dict[str, list[Term]] = {}
        self.dels: dict[str, list[Term]] = {}
        for phrase, terms in self.terms.items():
            if " " in phrase:
                continue
            for st in _stems(phrase):
                self.by_stem.setdefault(st, []).extend(terms)
            if len(phrase) >= 5:
                for d in search.deletions(phrase, 1):
                    self.dels.setdefault(d, []).extend(terms)

    # --- construction ---------------------------------------------------

    def _add(self, phrase: str, slot: str, value, field=None, weight=1.0) -> None:
        phrase = search.fold(phrase)
        if not phrase or phrase in STOP:
            return
        self.max_words = max(self.max_words, phrase.count(" ") + 1)
        self.terms.setdefault(phrase, []).append(
            Term(phrase, slot, value, field, weight))

    def _seed(self) -> None:
        for intent, words in INTENT_SEED.items():
            for w in words:
                self._add(w, "intent", intent)
        for d, words in DIRECTION_SEED.items():
            for w in words:
                self._add(w, "direction", d)
        for subj, words in SUBJECT_SEED.items():
            for w in words:
                self._add(w, "subject", subj)
        for code, words in REGION_SEED.items():
            for w in words:
                self._add(w, "value", code, field="region")
        for code, words in TITLE_SEED.items():
            for w in words:
                self._add(w, "value", code, field="title")
            self._add(code, "value", code, field="title")
        for col, words in SEED.items():
            for w in words:
                self._add(w, "metric", col, weight=1.1)

    def _from_schema(self, conn: sqlite3.Connection) -> None:
        """Columns become metrics; low-cardinality values become filters."""
        for subject, (table, _key) in SUBJECT_TABLE.items():
            try:
                info = list(conn.execute(f"PRAGMA table_info({table})"))
            except sqlite3.Error:
                continue
            for row in info:
                col, decl, is_pk = row[1], (row[2] or "").upper(), row[5]
                # Only NUMERIC, non-key columns can be a metric. Introspection made
                # every column one, so `team`, `school` and `name` competed as metrics -
                # and their whole-name weight beat the seed synonyms, so "best team by
                # rating" ranked by the `team` column and "from Nueva" set the metric to
                # `school`. 51 of 724 metric labels failed this way.
                if is_pk or not any(t in decl for t in ("INT", "REAL", "NUM", "FLOA",
                                                        "DOUB")):
                    continue
                if col.endswith("_id") or col in _NOT_A_METRIC:
                    continue
                words = _WORD.findall(col)
                if not words:
                    continue
                self._add(" ".join(words), "metric", col, weight=1.2)
                for w in words:
                    if len(w) >= 3:
                        self._add(w, "metric", col, weight=0.9)

        # Discovered enum values. Only columns with few distinct values are worth
        # treating as filters - a free-text column would flood the vocabulary.
        for table, col, field in (("debater_ratings", "divisions", "division"),
                                  ("debater_ratings", "best_break", "best_break")):
            try:
                vals = [r[0] for r in conn.execute(
                    f"SELECT DISTINCT {col} FROM {table} WHERE {col} IS NOT NULL")]
            except sqlite3.Error:
                continue
            if len(vals) > 40:
                continue
            for v in vals:
                for piece in str(v).split(","):
                    piece = piece.strip()
                    if piece:
                        self._add(piece, "value", piece, field=field)

        for name in search.BRACKET_ORDER:
            self._add(name, "value", name, field="bracket")
            self._add(name.replace("finals", ""), "value", name, field="bracket")

    # --- lookup ------------------------------------------------------------

    def lookup(self, phrase: str) -> list[tuple[Term, float]]:
        """Best vocabulary matches for a phrase: exact, prefix, stem, one edit."""
        out: list[tuple[Term, float]] = []
        if phrase in self.terms:
            out += [(t, 1.0 * t.weight) for t in self.terms[phrase]]
            return out
        if " " in phrase:
            return out
        seen_terms: set = set()
        for st in _stems(phrase):
            for t in self.by_stem.get(st, ()):
                if (t.slot, t.value) in seen_terms:
                    continue
                seen_terms.add((t.slot, t.value))
                out.append((t, 0.9 * t.weight))
        if not out and len(phrase) >= 5:
            # A prefix is a strong signal for a typed-out metric ("reliab").
            for cand, terms in self.terms.items():
                if " " in cand:
                    continue
                if cand.startswith(phrase) or phrase.startswith(cand):
                    if min(len(cand), len(phrase)) >= 5:
                        out += [(t, 0.75 * t.weight) for t in terms]
        if not out and len(phrase) >= 6:
            seen: set = set()
            for d in search.deletions(phrase, 1):
                for t in self.dels.get(d, ()):
                    if t.phrase in seen:
                        continue
                    seen.add(t.phrase)
                    if t.phrase and t.phrase[0] == phrase[0]:
                        out.append((t, 0.6 * t.weight))
        out.sort(key=lambda x: -x[1])
        return out[:6]

    def describe(self) -> dict:
        by_slot: dict[str, int] = {}
        for terms in self.terms.values():
            for t in terms:
                by_slot[t.slot] = by_slot.get(t.slot, 0) + 1
        return {"phrases": len(self.terms), "by_slot": by_slot,
                "max_words": self.max_words}
