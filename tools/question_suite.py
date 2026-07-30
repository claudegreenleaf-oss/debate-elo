"""A question suite big enough to choose between approaches.

The 27-question set could not do its job. Comparing 70.0% against 73.3% on 30 slots is
comparing 21 successes with 22: the 95% interval on a binomial at n=30 is about +/-16
points, so every model tested came out "the same" and a margin threshold could not be
tuned without fitting the noise.

This builds a suite two orders of magnitude larger, from three sources, because each
catches a different kind of failure:

**generated** - templates crossed with real entities, metrics, filters and phrasings
drawn from the database. Cheap, wide, and the labels are exact by construction: the
template knows which slots it set. This is the bulk, and it is what makes a threshold
tunable.

**adversarial** - the hand-written paraphrases whose metric, subject or intent word is
deliberately absent from the seed lexicon ("most talented", "feeblest", "institution").
Generated questions cannot produce these, because a generator only knows the words it
was given. Kept as a separate, harder split.

**recorded** - the questions actually asked during development, with the answer that was
finally judged correct. Small, but the only part grounded in a real person's phrasing
rather than mine.

Splitting matters as much as size. Templates are assigned to TRAIN or TEST and never
both, so a threshold fitted on "who is the best X" cannot be validated on "who was the
best Y" - which would be memorising the template, not learning the language.

Run: python3 tools/question_suite.py --build      # write the suite
     python3 tools/question_suite.py --score      # parser accuracy on it
"""
from __future__ import annotations

import argparse
import json
import random
import sys

from _paths import DATA, REPORTS, connect

# --- generation vocabulary --------------------------------------------------
# Phrasings a person actually uses, kept separate from vocab.SEED so that the suite
# tests the parser rather than echoing it. Words the seed already knows are marked
# `easy`; words it does not are `hard`, and the split is reported separately.

# (phrase, difficulty, form). `form` is "noun" or "super":
#
# A SUPERLATIVE-bearing metric phrase already carries a direction, so crossing it with
# {d} produces questions that are not English - "who is the feeblest tournament by
# strongest" - and whose correct label is genuinely ambiguous, since "strongest" could
# fill either slot. 55 of 585 direction labels were unanswerable nonsense of this shape.
# Superlative forms are therefore used ONLY in templates without {d}.
METRIC_WORDS = {
    "elo": [("rating", "easy", "noun"), ("elo", "easy", "noun"),
            ("skill", "easy", "noun"), ("strongest", "easy", "super"),
            ("most talented", "hard", "super"),
            ("most accomplished", "hard", "super"),
            ("most dominant", "hard", "super")],
    "rounds": [("rounds", "easy", "noun"), ("experience", "easy", "noun"),
               ("most rounds", "easy", "super"),
               ("most prolific", "hard", "super"),
               ("most seasoned", "hard", "super")],
    "win_pct": [("win rate", "easy", "noun"), ("winrate", "easy", "noun"),
                ("win percentage", "easy", "noun"),
                ("most consistent", "hard", "super"),
                ("best record", "easy", "super")],
    "peak_elo": [("peak", "easy", "noun"), ("peak rating", "easy", "noun"),
                 ("highest ever", "hard", "super"), ("ceiling", "easy", "noun")],
    "z_adj_mean": [("speaks", "easy", "noun"), ("speaker points", "easy", "noun"),
                   ("highest scoring", "hard", "super")],
    "sos": [("strength of schedule", "easy", "noun"),
            ("toughest schedule", "hard", "super"),
            ("hardest opposition", "hard", "super")],
    "ballots": [("ballots", "easy", "noun"), ("busiest", "hard", "super"),
                ("workload", "easy", "noun")],
}

SUBJECT_WORDS = {
    "debater": [("debater", "easy"), ("debaters", "easy"), ("competitor", "easy"),
                ("student", "easy"), ("speaker", "easy")],
    "team": [("team", "easy"), ("teams", "easy"), ("partnership", "easy"),
             ("pair", "easy"), ("duo", "easy"), ("pairing", "hard")],
    "judge": [("judge", "easy"), ("judges", "easy"), ("adjudicator", "easy"),
              ("critic", "easy")],
    "school": [("school", "easy"), ("schools", "easy"), ("program", "easy"),
               ("institution", "hard")],
    "tournament": [("tournament", "easy"), ("tournaments", "easy"),
                   ("invitational", "easy"), ("meet", "hard")],
}

# Templates whose {s} slot reads as a countable noun. "who is the least institution"
# is not English; "the least active institution" would be, but the template does not
# produce that, so the singular-subject templates take the plain subject words only.
SINGULAR_SUBJECT_TEMPLATES = {0, 4}

DIRECTION_WORDS = {
    "desc": [("best", "easy"), ("top", "easy"), ("highest", "easy"),
             ("greatest", "easy"), ("most", "easy")],
    "asc": [("worst", "easy"), ("lowest", "easy"), ("weakest", "easy"),
            ("feeblest", "hard"), ("least", "easy")],
}

# Templates. {d} direction, {m} metric, {s} subject, {n} limit, plus filter slots.
# Each carries the slots it PINS, so labels never have to be guessed.
TEMPLATES = [
    ("who is the {d} {s} by {m}", {"intent": "rank"}),
    ("{d} {s} by {m}", {"intent": "rank"}),
    ("show me the {n} {d} {s} by {m}", {"intent": "rank"}),
    ("top {n} {s} by {m}", {"intent": "rank"}),
    ("which {s} has the {d} {m}", {"intent": "rank"}),
    ("list the {d} {s} by {m}", {"intent": "rank"}),
    ("{d} {m} of any {s}", {"intent": "rank"}),
    ("who has the {d} {m}", {"intent": "rank"}),
    ("{d} {s} in {season}", {"intent": "rank", "season": None}),
    ("{d} {s} by {m} in {season}", {"intent": "rank", "season": None}),
    ("{d} {s} from {school}", {"intent": "rank", "school": None}),
    ("{d} {s} by {m} from {school}", {"intent": "rank", "school": None}),
    ("{d} {division} {s} by {m}", {"intent": "rank", "division": None}),
    ("{d} {s} by {m} with at least {thresh} rounds",
     {"intent": "rank", "rounds": None}),
    ("{d} {s} by {m} with over {thresh} rounds", {"intent": "rank", "rounds": None}),
    ("how many rounds has {debater} debated", {"intent": "count"}),
    ("average {m} of a {s}", {"intent": "aggregate"}),
    ("typical {m} across {s}", {"intent": "aggregate"}),
    ("who did {debater} face", {"intent": "opponents"}),
    ("who did {debater} compete against", {"intent": "opponents"}),
    ("{debater} opponents in {season}", {"intent": "opponents", "season": None}),
    ("who did {debater} partner with", {"intent": "partners"}),
    ("{debater} teammates", {"intent": "partners"}),
    ("did {debater} beat {debater2}", {"intent": "h2h"}),
    ("{debater} versus {debater2}", {"intent": "h2h"}),
    ("tell me about {debater}", {"intent": "lookup"}),
]

DIVISIONS = ["novice", "open"]


def build(conn, seed: int = 20260730) -> dict:
    """Cross the templates with real entities and phrasings."""
    rng = random.Random(seed)

    debaters = [r[0] for r in conn.execute(
        "SELECT name FROM debater_ratings WHERE rounds >= 40 AND name_certain = 1"
        " ORDER BY elo DESC LIMIT 120")]
    schools = [r[0] for r in conn.execute(
        "SELECT school FROM debater_ratings WHERE school IS NOT NULL"
        " GROUP BY school HAVING COUNT(*) >= 12 ORDER BY COUNT(*) DESC LIMIT 40")]
    seasons = [r[0] for r in conn.execute(
        "SELECT DISTINCT season FROM tournaments ORDER BY season")]

    def short(name):
        return name.split(" (")[0]

    cases = []
    for ti, (template, pins) in enumerate(TEMPLATES):
        # Every template is TRAIN or TEST, never split across them.
        split = "test" if ti % 3 == 0 else "train"
        needs_m = "{m}" in template
        needs_s = "{s}" in template
        needs_d = "{d}" in template
        metrics = list(METRIC_WORDS) if needs_m else [None]
        subjects = list(SUBJECT_WORDS) if needs_s else [None]
        for metric in metrics:
            for subject in subjects:
                # Judge-only and debater-only metrics must not be crossed blindly.
                if subject == "judge" and metric not in (None, "ballots"):
                    continue
                if subject and subject != "judge" and metric == "ballots":
                    continue
                for _rep in range(2):
                    want = {k: v for k, v in pins.items() if v is not None}
                    text = template
                    hard = False
                    if needs_d:
                        d = rng.choice(["desc", "asc"])
                        word, tag = rng.choice(DIRECTION_WORDS[d])
                        hard |= tag == "hard"
                        text = text.replace("{d}", word)
                        want["direction"] = d
                    if needs_m:
                        pool = METRIC_WORDS[metric]
                        if needs_d:
                            # {d} already supplies the direction; a superlative metric
                            # phrase here would compete with it.
                            pool = [x for x in pool if x[2] == "noun"] or pool
                        word, tag, _form = rng.choice(pool)
                        hard |= tag == "hard"
                        text = text.replace("{m}", word)
                        want["metric"] = metric
                    if needs_s:
                        spool = SUBJECT_WORDS[subject]
                        if ti in SINGULAR_SUBJECT_TEMPLATES:
                            spool = [x for x in spool if x[1] == "easy"] or spool
                        word, tag = rng.choice(spool)
                        hard |= tag == "hard"
                        text = text.replace("{s}", word)
                        want["subject"] = subject
                    if "{n}" in text:
                        n = rng.choice([3, 5, 10, 20])
                        text = text.replace("{n}", str(n))
                        want["limit"] = n
                    if "{season}" in text:
                        s = rng.choice(seasons)
                        text = text.replace("{season}", str(s))
                        want["season"] = s
                    if "{school}" in text:
                        sc = rng.choice(schools)
                        text = text.replace("{school}", sc)
                        want["school"] = sc
                    if "{division}" in text:
                        dv = rng.choice(DIVISIONS)
                        text = text.replace("{division}", dv)
                        want["division"] = dv
                    if "{thresh}" in text:
                        th = rng.choice([10, 20, 50, 100])
                        text = text.replace("{thresh}", str(th))
                        want["rounds"] = th
                    if "{debater2}" in text:
                        a, b = rng.sample(debaters, 2)
                        text = text.replace("{debater2}", short(b))
                        text = text.replace("{debater}", short(a))
                    elif "{debater}" in text:
                        text = text.replace("{debater}",
                                            short(rng.choice(debaters)))
                    if "{" in text:
                        continue
                    cases.append({"question": text, "want": want,
                                  "source": "generated", "split": split,
                                  "difficulty": "hard" if hard else "easy",
                                  "template": ti})

    # De-duplicate: the crossing produces repeats for templates with few slots.
    seen = set()
    uniq = []
    for c in cases:
        if c["question"] in seen:
            continue
        seen.add(c["question"])
        uniq.append(c)

    # The adversarial set, imported so there is one copy of it.
    from paraphrase_eval import CASES as ADVERSARIAL
    for q, want in ADVERSARIAL:
        if q in seen:
            continue
        seen.add(q)
        uniq.append({"question": q, "want": want, "source": "adversarial",
                     "split": "test", "difficulty": "hard", "template": -1})

    # Questions actually asked during development, with the reading judged correct.
    recorded = [
        ("vesta thomas MLK round 3 opponents",
         {"intent": "opponents", "subject": "team", "round_label": "3"}),
        ("best winrate in 2019 of a partnership",
         {"intent": "rank", "subject": "team", "metric": "win_pct", "season": 2019}),
        ("highest speaks from Tim Zhu",
         {"intent": "rank", "metric": "z_adj_mean"}),
        ("top 5 judges by ballots",
         {"intent": "rank", "subject": "judge", "metric": "ballots", "limit": 5}),
        ("who did keira chatwin partner with", {"intent": "partners"}),
        ("top 3 teams from nueva by rating",
         {"intent": "rank", "subject": "team", "school": "Nueva", "limit": 3}),
        ("top 3 schools by average rating",
         {"intent": "rank", "subject": "school", "limit": 3}),
        ("how many rounds has arishka jha debated", {"intent": "count"}),
    ]
    for q, want in recorded:
        if q in seen:
            continue
        seen.add(q)
        uniq.append({"question": q, "want": want, "source": "recorded",
                     "split": "test", "difficulty": "hard", "template": -2})

    return {"seed": seed, "cases": uniq}


def score(suite: dict) -> dict:
    """Parser slot accuracy, broken out by split, source and difficulty."""
    from npdl_elo import ask, search
    conn = connect()
    asker = ask.Asker(conn, search.build(conn))
    from paraphrase_eval import slots_of

    buckets: dict[tuple, list[int]] = {}
    per_slot: dict[str, list[int]] = {}
    for case in suite["cases"]:
        got = slots_of(asker.parse(case["question"]))
        for slot, value in case["want"].items():
            ok = 1 if got.get(slot) == value else 0
            for key in (("all", "all", "all"),
                        (case["split"], "all", "all"),
                        ("all", case["source"], "all"),
                        ("all", "all", case["difficulty"]),
                        (case["split"], "all", case["difficulty"])):
                b = buckets.setdefault(key, [0, 0])
                b[0] += ok
                b[1] += 1
            s = per_slot.setdefault(slot, [0, 0])
            s[0] += ok
            s[1] += 1
    return {"buckets": {"|".join(k): v for k, v in buckets.items()},
            "per_slot": per_slot}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--build", action="store_true")
    ap.add_argument("--score", action="store_true")
    ap.add_argument("--path", default=str(DATA / "question_suite.json"))
    args = ap.parse_args()

    if args.build or not args.score:
        conn = connect()
        suite = build(conn)
        with open(args.path, "w") as fh:
            json.dump(suite, fh, indent=1)
        n = len(suite["cases"])
        slots = sum(len(c["want"]) for c in suite["cases"])
        print(f"built {n:,} questions, {slots:,} labelled slots -> {args.path}")
        for key in ("source", "split", "difficulty"):
            counts: dict[str, int] = {}
            for c in suite["cases"]:
                counts[c[key]] = counts.get(c[key], 0) + 1
            print(f"  by {key:<11}{counts}")

    if args.score:
        suite = json.load(open(args.path))
        res = score(suite)
        print(f"\nPARSER SLOT ACCURACY")
        print(f"  {'split|source|difficulty':<32}{'correct':>10}{'n':>8}{'%':>8}")
        for key in sorted(res["buckets"]):
            hit, tot = res["buckets"][key]
            print(f"  {key:<32}{hit:>10}{tot:>8}{hit/tot*100:>7.1f}%")
        print(f"\n  {'slot':<16}{'correct':>10}{'n':>8}{'%':>8}")
        for slot in sorted(res["per_slot"], key=lambda s: -res["per_slot"][s][1]):
            hit, tot = res["per_slot"][slot]
            print(f"  {slot:<16}{hit:>10}{tot:>8}{hit/tot*100:>7.1f}%")
        REPORTS.mkdir(exist_ok=True)
        json.dump(res, open(REPORTS / "question_suite_score.json", "w"), indent=1)
        print(f"\nwrote {REPORTS / 'question_suite_score.json'}")


if __name__ == "__main__":
    main()
