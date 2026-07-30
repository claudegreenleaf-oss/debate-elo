"""Ask the database a question in English, and get an answer.

General-purpose by construction. The parser does not know what a "win rate" is; it
knows that the question contains a token, that the token fuzzy-matches a vocabulary
term, and that the term names a column. The vocabulary is discovered from the schema
(``npdl_elo/vocab.py``), so "winrate", "win pct", "win percentage" and "record" all
reach ``win_pct`` without any of them being enumerated, and a new column becomes
askable the moment it exists.

    best winrate in 2019 of a partnership
      -> rank teams by win_pct, season 2019

    highest speaks from Tim Zhu
      -> rank debaters by speaker points, awarded by judge Tim Zhu

    vesta thomas MLK round 3 opponents
      -> the team those two faced in round 3 of the James Logan MLK Invitational

Three stages, all local, all inspectable:

1. **link** entity mentions against the search index (names, aliases, acronyms,
   entry codes) with a strict one-edit fallback;
2. **slot-fill** every remaining token against the discovered vocabulary, taking the
   best-scoring assignment per slot;
3. **execute** the resulting plan as SQL, or hand the plan to the page.

Every answer carries the plan that produced it, because a question engine that cannot
show its filters is not checkable - and a wrong filter looks exactly like a right one.
"""
from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass, field, asdict

from . import search, vocab
from .vocab import COMPARATOR, STOP, SUBJECT_TABLE, Vocabulary

SEASON_RE = re.compile(r"\b(20\d\d)(?:\s*[-/]\s*(?:\d\d|20\d\d))?\b")
ROUND_RE = re.compile(r"\b(?:round|rd|r)\s*(\d{1,2})\b")
# "top 5", and also "the 5 best" - the number can precede the superlative, which is
# how a third of the suite's limit labels were phrased.
LIMIT_RE = re.compile(
    r"\b(?:top|first|best|worst|bottom|last)\s+(\d+)\b"
    r"|\b(\d+)\s+(?:top|best|worst|highest|lowest|greatest|strongest|most|leading)\b")
NUMBER_RE = re.compile(r"\b(\d+)\b")
# How many readings of one ambiguous phrase to keep, and how many whole-question
# interpretations to try before giving up. Both small: this is a disambiguation
# mechanism, not a search over the database.
MAX_CANDIDATES = 6
MAX_INTERPRETATIONS = 24
WORD_NUM = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6,
            "seven": 7, "eight": 8, "nine": 9, "ten": 10, "twenty": 20,
            "twentyfive": 25, "fifty": 50, "hundred": 100}


@dataclass
class Mention:
    kind: str
    ref: object
    label: str
    span: tuple[int, int]
    prom: float = 0.0


@dataclass
class Filter:
    field: str
    op: str
    value: object

    def describe(self) -> str:
        return f"{self.field} {self.op} {self.value}"


@dataclass
class Plan:
    question: str
    intent: str = "rank"
    subject: str = "debater"
    metric: str = "elo"
    direction: str = "desc"
    limit: int = 10
    filters: list[Filter] = field(default_factory=list)
    mentions: list[Mention] = field(default_factory=list)
    ignored: list[str] = field(default_factory=list)
    confidence: float = 0.0

    def to_json(self) -> dict:
        d = asdict(self)
        d["filters"] = [asdict(f) for f in self.filters]
        d["mentions"] = [asdict(m) for m in self.mentions]
        return d

    def explain(self) -> str:
        bits = []
        if self.intent == "rank":
            word = "highest" if self.direction == "desc" else "lowest"
            bits.append(f"{self.subject}s by {word} {self.metric}, top {self.limit}")
        elif self.intent == "count":
            bits.append(f"count of {self.subject}s")
        elif self.intent == "aggregate":
            bits.append(f"average {self.metric} across {self.subject}s")
        elif self.intent in ("opponents", "partners"):
            who = ", ".join(m.label for m in self.mentions if m.kind == "debater")
            bits.append(f"{self.intent} of {who or '?'}")
        elif self.intent == "h2h":
            bits.append("head-to-head: "
                        + " vs ".join(m.label for m in self.mentions))
        elif self.intent == "lookup":
            bits.append("profile: "
                        + ", ".join(m.label for m in self.mentions))
        for f in self.filters:
            bits.append(f.describe())
        if self.ignored:
            bits.append("ignored: " + " ".join(self.ignored))
        return "; ".join(bits)


class Linker:
    """Entity linking over the search index."""

    def __init__(self, index: dict):
        F = {n: i for i, n in enumerate(index["fields"])}
        self.F, self.rows = F, index["rows"]
        # phrase -> ALL rows that answer to it, best first. Keeping the
        # alternatives is what lets an ambiguous name be resolved by whether it
        # produces an answer rather than by prominence alone: "Tim Zhu" is both a
        # debater and a judge, and "MLK" is seven different tournaments.
        self.candidates: dict[str, list[int]] = {}
        self.max_words = 1
        for i, r in enumerate(self.rows):
            forms = [r[F["fold"]]]
            if r[F["aka"]]:
                forms += r[F["aka"]].split(search.ALIAS_SEP)
            for form in forms:
                if not form or len(form) < 3:
                    continue
                self.max_words = max(self.max_words, form.count(" ") + 1)
                self.candidates.setdefault(form, []).append(i)
        for form, ids in self.candidates.items():
            ids.sort(key=lambda i: -self.rows[i][F["prom"]])
            del ids[MAX_CANDIDATES:]
        self.exact = {f: ids[0] for f, ids in self.candidates.items()}
        self.max_words = min(self.max_words, 6)
        self.dels: dict[str, list[int]] = {}
        for form, i in self.exact.items():
            if " " in form or len(form) < 5:
                continue
            for d in search.deletions(form, 1):
                self.dels.setdefault(d, []).append(i)

    def link_candidates(self, tokens: list[str], reserved: frozenset
                        ) -> list[list[Mention]]:
        """One list of alternative mentions per matched span, best first."""
        out: list[list[Mention]] = []
        i, n = 0, len(tokens)
        while i < n:
            group = None
            for width in range(min(self.max_words, n - i), 0, -1):
                phrase = " ".join(tokens[i:i + width])
                # Two-character school codes are real ("AC", "BZ"), so the floor is
                # length 2 rather than 3 - but a two-letter token must be an EXACT
                # index hit, never a fuzzy one, or every preposition would match one.
                if width == 1 and (phrase in STOP or phrase in reserved
                                   or len(phrase) < 2 or phrase.isdigit()):
                    continue
                # A multi-word entity never begins or ends with a preposition. Tabroom
                # entry codes are "<school> <initials>" - "Nueva BY", "Dalton GL" - so
                # without this guard "teams from nueva by rating" matched the code
                # "nueva by" and, being the longer match, beat `nueva` the SCHOOL. The
                # school filter then vanished silently.
                if width > 1 and (tokens[i] in STOP or tokens[i + width - 1] in STOP):
                    continue
                ids = self.candidates.get(phrase)
                if ids is None and width == 1 and len(phrase) >= 3:
                    one = self._fuzzy(phrase, reserved)
                    ids = [one] if one is not None else None
                if not ids:
                    continue
                group = [Mention(self.rows[k][self.F["kind"]],
                                 self.rows[k][self.F["ref"]],
                                 self.rows[k][self.F["label"]], (i, i + width),
                                 float(self.rows[k][self.F["prom"]]))
                         for k in ids]
                i += width
                break
            if group:
                out.append(group)
            else:
                i += 1
        return out

    def link(self, tokens: list[str], reserved: frozenset) -> list[Mention]:
        out: list[Mention] = []
        i, n = 0, len(tokens)
        while i < n:
            hit = None
            for width in range(min(self.max_words, n - i), 0, -1):
                phrase = " ".join(tokens[i:i + width])
                # Two-character school codes are real ("AC", "BZ"), so the floor is
                # length 2 rather than 3 - but a two-letter token must be an EXACT
                # index hit, never a fuzzy one, or every preposition would match one.
                if width == 1 and (phrase in STOP or phrase in reserved
                                   or len(phrase) < 2 or phrase.isdigit()):
                    continue
                # A multi-word entity never begins or ends with a preposition. Tabroom
                # entry codes are "<school> <initials>" - "Nueva BY", "Dalton GL" - so
                # without this guard "teams from nueva by rating" matched the code
                # "nueva by" and, being the longer match, beat `nueva` the SCHOOL. The
                # school filter then vanished silently.
                if width > 1 and (tokens[i] in STOP or tokens[i + width - 1] in STOP):
                    continue
                row = self.exact.get(phrase)
                if row is None and width == 1:
                    row = self._fuzzy(phrase, reserved)
                if row is None:
                    continue
                r = self.rows[row]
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

    def _fuzzy(self, token: str, reserved: frozenset) -> int | None:
        if len(token) < 6 or token in reserved or token in STOP:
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


class Asker:
    """Parses and answers questions. Build once, ask many times."""

    def __init__(self, conn: sqlite3.Connection, index: dict | None = None):
        self.conn = conn
        self.index = index if index is not None else search.build(conn)
        self.linker = Linker(self.index)
        self.vocab = Vocabulary(conn)
        # Any single word the vocabulary needs is not available as an entity name.
        self.reserved = frozenset(
            p for p in self.vocab.terms if " " not in p)

    # --- parsing ---------------------------------------------------------

    def parse(self, question: str, choice: tuple[int, ...] = ()) -> Plan:
        folded = search.fold(question)
        plan = Plan(question=question)
        tokens = folded.split()

        # 1. Entities. `choice` selects which reading of each ambiguous span to use;
        #    the default takes the most prominent of each.
        groups = self.linker.link_candidates(tokens, self.reserved)
        plan.mentions = [g[choice[k]] if k < len(choice) and choice[k] < len(g)
                         else g[0] for k, g in enumerate(groups)]
        used = set()
        for m in plan.mentions:
            used.update(range(*m.span))
        rest = [t for i, t in enumerate(tokens) if i not in used]
        text = " ".join(rest)

        # 2. Numbers, claimed in priority order so one number fills one slot.
        claimed: set[str] = set()
        season = SEASON_RE.search(folded)
        if season:
            plan.filters.append(Filter("season", "=", int(season.group(1))))
            claimed.add(season.group(1))
        rnd = ROUND_RE.search(folded)
        if rnd and rnd.group(1) not in claimed:
            plan.filters.append(Filter("round_label", "=", rnd.group(1)))
            claimed.add(rnd.group(1))
        # A threshold constrains the field NAMED AFTER IT, which is usually not the
        # ranking metric: "best win rate with at least 20 rounds" ranks by win_pct and
        # filters on ROUNDS. Attaching it to plan.metric produced "win_pct >= 20" and
        # scored 22% on the suite's 100 threshold labels.
        threshold = None
        for phrase, op in COMPARATOR:
            mm = (re.search(rf"{re.escape(phrase)}\s+(\d+)\s*(\w+)?", text)
                  or re.search(rf"(\d+)\s+{re.escape(phrase)}", text))
            if mm and mm.group(1) not in claimed:
                field = None
                tail = mm.group(2) if mm.lastindex and mm.lastindex >= 2 else None
                if tail:
                    for term, _score in self.vocab.lookup(tail):
                        if term.slot == "metric":
                            field = term.value
                            break
                threshold = (phrase, op, int(mm.group(1)), mm.span(), field)
                claimed.add(mm.group(1))
                # Strip the whole phrase. Left in, "at least 100 rounds" put "least"
                # back in front of the direction reader and flipped desc to asc.
                text = (text[:mm.span()[0]] + " " + text[mm.span()[1]:]).strip()
                rest = text.split()
                break
        limit = None
        mm = LIMIT_RE.search(text)
        if mm:
            got = mm.group(1) or mm.group(2)
            if got and got not in claimed:
                limit = int(got)
                claimed.add(got)
        if limit is None:
            for w, v in WORD_NUM.items():
                if re.search(rf"\b(?:top|first|best|worst)\s+{w}\b", text):
                    limit = v
                    break

        # 3. Slot-fill everything else against the discovered vocabulary. Each slot
        #    takes its single best-scoring match, so no slot needs a phrase list.
        # A span may fill SEVERAL slots - "best" genuinely expresses both the rank
        # intent and the descending direction, and forcing one slot per span cost 19
        # points of direction accuracy. But SUBJECT and METRIC compete: "speaker" is a
        # subject word and a seed for z_adj_mean, and letting it fill both meant "worst
        # speaker by win percentage" ranked by speaker points. So a span that is best
        # read as a subject does not also set the metric, and vice versa.
        best: dict[str, tuple[float, object, object]] = {}
        i, n = 0, len(rest)
        while i < n:
            matched = False
            for width in range(min(self.vocab.max_words, n - i), 0, -1):
                phrase = " ".join(rest[i:i + width])
                hits = self.vocab.lookup(phrase)
                if not hits:
                    continue
                # One PRIMARY slot per span, which is what gets the metric right
                # ("worst speaker by win percentage" must not rank by speaker points).
                # The one exception is intent and direction, which a superlative
                # genuinely expresses at the same time - "best" means both "rank" and
                # "descending", and forcing a choice there cost 19 points of direction
                # accuracy while gaining nothing.
                CO_EXPRESSED = {"intent", "direction"}
                primary = hits[0][0].slot
                for term, score in hits:
                    if term.slot != primary and not (
                            {term.slot, primary} <= CO_EXPRESSED):
                        continue
                    # A longer phrase is a stronger signal, so a multi-word metric
                    # name outranks a one-word rival at equal similarity.
                    score += 0.05 * (width - 1)
                    key = term.slot if term.slot != "value" else f"value:{term.field}"
                    cur = best.get(key)
                    if cur is None or score > cur[0]:
                        best[key] = (score, term.value, term.field)
                i += width
                matched = True
                break
            if not matched:
                i += 1

        if "intent" in best:
            plan.intent = best["intent"][1]
        if "subject" in best:
            plan.subject = best["subject"][1]
        if "metric" in best:
            plan.metric = best["metric"][1]
        if "direction" in best:
            plan.direction = best["direction"][1]
        for key, (_s, value, fld) in best.items():
            if key.startswith("value:") and fld:
                plan.filters.append(Filter(fld, "=", value))

        # 4. Mentions become filters or relation targets.
        kinds = {m.kind for m in plan.mentions}
        for m in plan.mentions:
            if m.kind == "school":
                plan.filters.append(Filter("school", "=", m.ref))
            elif m.kind == "tournament":
                plan.filters.append(Filter("tournament", "=", m.ref))
            elif m.kind == "judge":
                plan.filters.append(Filter("judge", "=", m.ref))
        # A judge named in a metric question constrains the metric, it is not the
        # subject: "highest speaks from Tim Zhu" ranks DEBATERS by what he awarded.
        if "subject" not in best:
            if "judge" in kinds and "metric" in best:
                plan.subject = "debater"
            elif "judge" in kinds:
                plan.subject = "judge"
            elif plan.intent == "lookup" and plan.mentions:
                plan.subject = plan.mentions[0].kind

        # 5. Intent repairs that follow from how many entities were named.
        debaters = [m for m in plan.mentions if m.kind == "debater"]
        if plan.intent == "h2h" and len(debaters) == 1:
            plan.intent = "opponents"
            plan.filters.append(Filter("outcome", "=", "won"))
        if plan.intent in ("opponents", "partners") and not debaters:
            plan.intent = "rank"
        if plan.intent == "rank" and len(plan.mentions) == 1 and \
                "metric" not in best and "direction" not in best:
            plan.intent = "lookup"
            plan.subject = plan.mentions[0].kind

        if threshold:
            # The named field wins; fall back to rounds, which is what an unqualified
            # count means in this domain.
            fld = threshold[4] or "rounds"
            plan.filters.append(Filter(fld, threshold[1], threshold[2]))
        if limit is not None:
            plan.limit = max(1, min(limit, 500))
        elif plan.intent == "lookup":
            plan.limit = 1
        elif best.get("direction") and not LIMIT_RE.search(text) \
                and "list" not in text and "show" not in text:
            plan.limit = 1 if plan.intent == "rank" and "top" not in text else 10

        plan.ignored = [t for t in rest
                        if t not in STOP and not t.isdigit()
                        and not self.vocab.lookup(t)]
        plan.confidence = min(1.0, (len(best) + len(plan.mentions)) / 4.0)
        return plan

    # --- execution -------------------------------------------------------

    def ask(self, question: str) -> dict:
        """Answer a question, trying alternative readings until one produces rows.

        An ambiguous name is resolved by CONSEQUENCE rather than by prominence. "MLK"
        is seven tournaments and only one of them is the one those two debaters
        attended; "Tim Zhu" is a debater and a judge and only one reading has speaker
        points to rank. Trying the readings in order of prominence and keeping the
        first that answers gets both right without a rule about either.
        """
        folded = search.fold(question)
        tokens = folded.split()
        groups = self.linker.link_candidates(tokens, self.reserved)
        sizes = [len(g) for g in groups]

        attempts: list[tuple[int, ...]] = [tuple(0 for _ in sizes)]
        # Vary one span at a time, nearest-first: enough to disambiguate without
        # exploding, and the common case is exactly one ambiguous name.
        for k, size in enumerate(sizes):
            for alt in range(1, size):
                choice = [0] * len(sizes)
                choice[k] = alt
                attempts.append(tuple(choice))
        attempts = attempts[:MAX_INTERPRETATIONS]

        scored: list[tuple[float, int, dict]] = []
        first = None
        for n_try, choice in enumerate(attempts):
            plan = self.parse(question, choice)
            try:
                rows, columns = self._execute(plan)
            except sqlite3.Error as exc:
                if first is None:
                    first = {"plan": plan, "error": str(exc), "rows": [],
                             "columns": []}
                continue
            result = {"plan": plan, "rows": rows, "columns": columns,
                      "readings_tried": n_try + 1}
            if first is None:
                first = result
            if rows:
                scored.append((self._score_reading(plan), -n_try, result))
        if scored:
            scored.sort(key=lambda x: (-x[0], -x[1]))
            best = scored[0][2]
            best["readings_scored"] = len(scored)
            return best
        return first or {"plan": self.parse(question), "rows": [], "columns": []}

    @staticmethod
    def _score_reading(plan: Plan) -> float:
        """How well does this reading actually USE what the question said?

        Returning the first reading that produced any rows is not enough. "highest
        speaks from Tim Zhu" has a debater and a judge of that name; the debater
        reading yields a global speaker-points ranking - plenty of rows, and the
        person named contributes nothing to it. An interpretation that leaves a named
        entity unused is worse than one that constrains on it, whatever it returns.
        """
        used = {f.field for f in plan.filters}
        score = 0.0
        for m in plan.mentions:
            if m.kind == "school" and "school" in used:
                score += 1.0
            elif m.kind == "tournament" and "tournament" in used:
                score += 1.0
            elif m.kind == "judge" and "judge" in used:
                score += 1.0
            elif m.kind == "debater" and plan.intent in (
                    "opponents", "partners", "h2h", "lookup"):
                score += 1.0
            else:
                score -= 1.0        # named and then ignored
        score -= 0.25 * len(plan.ignored)
        return score

    def _fv(self, plan: Plan, name: str):
        for f in plan.filters:
            if f.field == name:
                return f
        return None

    def _execute(self, plan: Plan):
        if plan.intent in ("opponents", "partners"):
            return self._rounds_relation(plan)
        if plan.intent == "h2h":
            return self._h2h(plan)
        if plan.subject == "judge":
            return self._judges(plan)
        if plan.subject == "team":
            return self._teams(plan)
        if plan.subject == "tournament":
            return self._tournaments(plan)
        if plan.subject == "school":
            return self._schools(plan)
        return self._debaters(plan)

    # Each executor is a small, explicit query. The plan is generic; the SQL is not,
    # because a generated join across six tables would be unreadable and unsafe.

    def _debaters(self, plan: Plan):
        col = {"elo": "r.elo", "peak": "r.peak_elo", "peak_elo": "r.peak_elo",
               "rounds": "r.rounds", "wins": "r.wins", "win_pct": "r.win_pct",
               "sos": "r.sos", "seasons": "r.seasons", "elo_rel": "r.elo_rel",
               "z_adj_mean": "s.z_adj_mean", "avg": "s.avg",
               }.get(plan.metric, "r.elo")
        where, args = ["r.rounds >= 1"], []
        season = self._fv(plan, "season")
        judge = self._fv(plan, "judge")
        tourn = self._fv(plan, "tournament")

        if judge is not None and plan.metric in ("z_adj_mean", "avg", "speaks"):
            # Speaker points awarded BY a named judge.
            sql = """SELECT d.display_name AS name, d.school,
                            ROUND(AVG(sp.points),2) AS value, COUNT(*) AS n
                     FROM speaker_points sp
                     JOIN ballots b USING (ballot_id)
                     JOIN debaters d ON d.person_id = sp.person_id
                     JOIN matches m ON m.match_id = b.match_id
                     JOIN tournaments t ON t.tourn_id = m.tourn_id
                     WHERE b.judge_id = ?"""
            args = [judge.value]
            if season is not None:
                sql += " AND t.season = ?"
                args.append(season.value)
            # A single ballot is not a speaker average. Without this the answer
            # to "highest speaks from Tim Zhu" was whoever he scored once, highest.
            sql += (" GROUP BY sp.person_id HAVING n >= 3"
                    f" ORDER BY value {'DESC' if plan.direction == 'desc' else 'ASC'}"
                    " LIMIT ?")
            args.append(plan.limit)
            cur = self.conn.execute(sql, args)
            return [list(r) for r in cur], [d[0] for d in cur.description]

        joins = " LEFT JOIN debater_speaks s USING (person_id)"
        if season is not None:
            joins = (" JOIN season_ratings sr ON sr.person_id = r.person_id"
                     " AND sr.season = ?" + joins)
            args.append(season.value)
            if plan.metric in ("elo", "peak", "peak_elo", "rounds", "wins",
                               "win_pct"):
                col = {"elo": "sr.elo", "peak": "sr.peak", "peak_elo": "sr.peak",
                       "rounds": "sr.rounds", "wins": "sr.wins",
                       "win_pct": "sr.win_pct"}[plan.metric]
        if tourn is not None:
            where.append("""r.person_id IN (
                SELECT ed.person_id FROM entry_debaters ed
                JOIN entries e USING (entry_id) WHERE e.tourn_id = ?)""")
            args.append(tourn.value)
        for f in plan.filters:
            if f.field == "school":
                where.append("r.school = ?")
                args.append(f.value)
            elif f.field == "division":
                where.append("r.divisions LIKE ?")
                args.append(f"%{f.value}%")
            elif f.field == "best_break":
                where.append("r.best_break = ?")
                args.append(f.value)
            elif f.field in ("rounds", "wins", "win_pct", "elo", "seasons") \
                    and f.op != "=":
                where.append(f"r.{f.field} {f.op} ?")
                args.append(f.value)
            elif f.field == "region":
                where.append("""r.person_id IN (SELECT person_id FROM debaters
                    WHERE school IN (SELECT school FROM debater_ratings))""")
        where.append(f"{col} IS NOT NULL")
        order = "DESC" if plan.direction == "desc" else "ASC"
        sql = (f"SELECT r.name, r.school, {col} AS value, r.rounds"
               f" FROM debater_ratings r{joins}"
               f" WHERE {' AND '.join(where)}"
               f" ORDER BY value {order} LIMIT ?")
        args.append(plan.limit)
        cur = self.conn.execute(sql, args)
        return [list(r) for r in cur], [d[0] for d in cur.description]

    def _teams(self, plan: Plan):
        col = {"elo": "p.team_elo", "team_elo": "p.team_elo",
               "rounds": "p.rounds", "wins": "p.wins",
               "win_pct": "p.win_pct"}.get(plan.metric, "p.team_elo")
        where, args = ["p.rounds >= 1"], []
        season = self._fv(plan, "season")
        if season is not None:
            where.append("p.seasons LIKE ?")
            args.append(f"%{season.value}%")
        for f in plan.filters:
            if f.field == "school":
                # partnerships.school is frequently NULL, so matching on it alone
                # dropped the filter silently - "top 3 teams from nueva" returned
                # Los Altos. Fall back to either MEMBER's school, which is always set.
                where.append("""(p.school = ? OR EXISTS (
                    SELECT 1 FROM debater_ratings r
                     WHERE r.person_id IN (p.person_a, p.person_b)
                       AND r.school = ?))""")
                args += [f.value, f.value]
            elif f.field in ("rounds", "wins", "win_pct") and f.op != "=":
                where.append(f"p.{f.field} {f.op} ?")
                args.append(f.value)
        # A win rate over three rounds is not a win rate; guard it unless the
        # question set its own threshold.
        if plan.metric == "win_pct" and not any(
                f.field == "rounds" for f in plan.filters):
            where.append("p.rounds >= 10")
        where.append(f"{col} IS NOT NULL")
        order = "DESC" if plan.direction == "desc" else "ASC"
        sql = (f"SELECT p.team, p.school, {col} AS value, p.rounds, p.seasons"
               f" FROM partnerships p WHERE {' AND '.join(where)}"
               f" ORDER BY value {order} LIMIT ?")
        args.append(plan.limit)
        cur = self.conn.execute(sql, args)
        return [list(r) for r in cur], [d[0] for d in cur.description]

    def _schools(self, plan: Plan):
        """Schools, aggregated over their debaters.

        A school has no rating of its own, so every metric is an aggregate over the
        people who competed for it - and it needs a size floor, because a programme
        with one debater would otherwise win every average.
        """
        agg = {"elo": "AVG(r.elo)", "peak_elo": "MAX(r.peak_elo)",
               "rounds": "SUM(r.rounds)", "wins": "SUM(r.wins)",
               "win_pct": "AVG(r.win_pct)", "sos": "AVG(r.sos)",
               }.get(plan.metric, "AVG(r.elo)")
        where, args = ["r.school IS NOT NULL", "r.rounds >= 1"], []
        season = self._fv(plan, "season")
        if season is not None:
            where.append("""r.person_id IN (SELECT person_id FROM season_ratings
                            WHERE season = ?)""")
            args.append(season.value)
        for f in plan.filters:
            if f.field == "division":
                where.append("r.divisions LIKE ?")
                args.append(f"%{f.value}%")
        order = "DESC" if plan.direction == "desc" else "ASC"
        sql = (f"SELECT r.school, COUNT(*) AS debaters, ROUND({agg},1) AS value,"
               f" SUM(r.rounds) AS rounds FROM debater_ratings r"
               f" WHERE {' AND '.join(where)}"
               f" GROUP BY r.school HAVING debaters >= 3"
               f" ORDER BY value {order} LIMIT ?")
        args.append(plan.limit)
        cur = self.conn.execute(sql, args)
        return [list(r) for r in cur], [d[0] for d in cur.description]

    def _judges(self, plan: Plan):
        having = []
        args: list = []
        season = self._fv(plan, "season")
        where = ["b.judge_name IS NOT NULL"]
        if season is not None:
            where.append("t.season = ?")
            args.append(season.value)
        metric_sql = {
            "ballots": "COUNT(*)",
            "gov_rate": "AVG(CASE WHEN b.side=1 THEN b.won END)",
        }.get(plan.metric, "COUNT(*)")
        order = "DESC" if plan.direction == "desc" else "ASC"
        sql = (f"SELECT MIN(b.judge_name) AS judge, COUNT(*) AS ballots,"
               f" ROUND({metric_sql},4) AS value,"
               f" COUNT(DISTINCT m.tourn_id) AS tournaments"
               f" FROM ballots b JOIN matches m USING (match_id)"
               f" JOIN tournaments t ON t.tourn_id = m.tourn_id"
               f" WHERE {' AND '.join(where)}"
               f" GROUP BY b.judge_id HAVING ballots >= 4"
               f" ORDER BY value {order} LIMIT ?")
        args.append(plan.limit)
        cur = self.conn.execute(sql, args)
        return [list(r) for r in cur], [d[0] for d in cur.description]

    def _tournaments(self, plan: Plan):
        args: list = []
        where = ["1=1"]
        season = self._fv(plan, "season")
        if season is not None:
            where.append("t.season = ?")
            args.append(season.value)
        order = "DESC" if plan.direction == "desc" else "ASC"
        sql = (f"SELECT t.name, t.season, t.state,"
               f" (SELECT COUNT(*) FROM matches m WHERE m.tourn_id=t.tourn_id)"
               f" AS value FROM tournaments t WHERE {' AND '.join(where)}"
               f" ORDER BY value {order} LIMIT ?")
        args.append(plan.limit)
        cur = self.conn.execute(sql, args)
        return [list(r) for r in cur], [d[0] for d in cur.description]

    def _rounds_relation(self, plan: Plan):
        """Opponents or partners, optionally narrowed to a tournament and round.

        The named people must all sit on the SAME entry, which is what makes
        "vesta thomas ... opponents" one team's fixture rather than two lookups.
        Expressed as a count over that entry's roster, so it works for a pair, a
        single debater, or a maverick.
        """
        people = [m.ref for m in plan.mentions if m.kind == "debater"]
        if not people:
            return [], []
        holders = ",".join("?" for _ in people)
        where = [f"""(SELECT COUNT(DISTINCT ed.person_id) FROM entry_debaters ed
                       WHERE ed.entry_id = e.entry_id
                         AND ed.person_id IN ({holders})) = ?"""]
        args: list = list(people) + [len(people)]

        for name, col in (("tournament", "m.tourn_id"), ("round_label", "rd.label"),
                          ("season", "t.season")):
            f = self._fv(plan, name)
            if f is not None:
                where.append(f"{col} = ?")
                args.append(str(f.value) if name == "round_label" else f.value)

        sql = f"""
            SELECT t.name AS tourn, t.season, rd.label AS round, m.gov_score,
                   CASE WHEN e.entry_id = m.gov_entry THEN 'GOV' ELSE 'OPP' END AS side,
                   CASE WHEN e.entry_id = m.gov_entry THEN m.opp_entry
                        ELSE m.gov_entry END AS other,
                   e.entry_id AS mine
            FROM matches m
            JOIN rounds rd ON rd.round_id = m.round_id
            JOIN tournaments t ON t.tourn_id = m.tourn_id
            JOIN entries e ON e.entry_id IN (m.gov_entry, m.opp_entry)
            WHERE {' AND '.join(where)}
            ORDER BY t.season DESC, rd.label"""
        cur = self.conn.execute(sql, args)
        found = [dict(zip([d[0] for d in cur.description], r)) for r in cur]

        outcome = self._fv(plan, "outcome")
        rows = []
        for f in found:
            target = f["mine"] if plan.intent == "partners" else f["other"]
            names = [r[0] for r in self.conn.execute(
                """SELECT d.display_name FROM entry_debaters ed
                   JOIN debaters d USING (person_id)
                   WHERE ed.entry_id = ?""", (target,))]
            if plan.intent == "partners":
                names = [n for n, pid in zip(names, names) if True]
                names = [r[0] for r in self.conn.execute(
                    f"""SELECT d.display_name FROM entry_debaters ed
                        JOIN debaters d USING (person_id)
                        WHERE ed.entry_id = ? AND ed.person_id NOT IN ({holders})""",
                    [target] + list(people))]
            won = (f["gov_score"] > 0.5) == (f["side"] == "GOV")
            if outcome is not None and outcome.value == "won" and not won:
                continue
            if not names:
                continue
            rows.append([f["tourn"], f["season"], f["round"],
                         " & ".join(search.short(n) for n in names),
                         "won" if won else "lost"])
        return rows[:plan.limit], ["tournament", "season", "round",
                                   plan.intent, "result"]

    def _h2h(self, plan: Plan):
        people = [m.ref for m in plan.mentions if m.kind == "debater"][:2]
        if len(people) < 2:
            return [], []
        a, b = people
        sql = """
            SELECT t.name, t.season, rd.label, m.gov_score,
                   EXISTS (SELECT 1 FROM entry_debaters ed
                           WHERE ed.entry_id = m.gov_entry AND ed.person_id = ?) AS a_gov
            FROM matches m
            JOIN rounds rd ON rd.round_id = m.round_id
            JOIN tournaments t ON t.tourn_id = m.tourn_id
            WHERE (EXISTS (SELECT 1 FROM entry_debaters ed WHERE ed.entry_id=m.gov_entry AND ed.person_id=?)
                   AND EXISTS (SELECT 1 FROM entry_debaters ed WHERE ed.entry_id=m.opp_entry AND ed.person_id=?))
               OR (EXISTS (SELECT 1 FROM entry_debaters ed WHERE ed.entry_id=m.opp_entry AND ed.person_id=?)
                   AND EXISTS (SELECT 1 FROM entry_debaters ed WHERE ed.entry_id=m.gov_entry AND ed.person_id=?))
            ORDER BY t.season DESC"""
        cur = self.conn.execute(sql, (a, a, b, a, b))
        rows = []
        for name, season, label, gov_score, a_gov in cur:
            a_won = (gov_score > 0.5) == bool(a_gov)
            rows.append([name, season, label, "A won" if a_won else "B won"])
        return rows[:plan.limit], ["tournament", "season", "round", "result"]


def format_answer(result: dict, width: int = 100) -> str:
    """Human-readable answer, with the interpretation above it."""
    plan = result["plan"]
    out = [f"  interpreted as: {plan.explain()}"]
    if result.get("error"):
        out.append(f"  error: {result['error']}")
        return "\n".join(out)
    rows, cols = result["rows"], result["columns"]
    if not rows:
        out.append("  no rows matched")
        return "\n".join(out)
    widths = [max(len(str(c)), max((len(str(r[i])) for r in rows), default=0))
              for i, c in enumerate(cols)]
    widths = [min(w, 34) for w in widths]
    out.append("  " + "  ".join(str(c)[:w].ljust(w) for c, w in zip(cols, widths)))
    out.append("  " + "  ".join("-" * w for w in widths))
    for r in rows:
        out.append("  " + "  ".join(str(v)[:w].ljust(w)
                                    for v, w in zip(r, widths)))
    return "\n".join(out)
