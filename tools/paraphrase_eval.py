"""Does the distilled lexicon understand phrasings the hand-written one does not?

The test set is deliberately adversarial to my own seed: every question uses a word for
its metric, subject or intent that is NOT in ``vocab.SEED``. If the distilled table is
doing real work, these go from unparsed to parsed; if it is only echoing words I
already wrote down, nothing changes and it is not worth shipping.

Scored on SLOTS, not on answers. Whether the SQL returns the right rows is a separate
question (and separately measured); what is being tested here is whether the question
was understood.

Run: python3 tools/paraphrase_eval.py [--lexicon lex_e5.json]
"""
from __future__ import annotations

import argparse
import json

from _paths import DATA, REPORTS, connect

from npdl_elo import ask, search, vocab

# (question, expected slot assignments). Only the slots the question really pins are
# listed; a question that does not name a subject does not have one checked.
CASES: list[tuple[str, dict]] = [
    # metric paraphrases
    ("who is the most talented debater", {"metric": "elo"}),
    ("which competitor is the most accomplished", {"metric": "elo"}),
    ("most prolific debater", {"metric": "rounds"}),
    ("who is the most seasoned competitor", {"metric": "rounds"}),
    ("highest scoring speaker", {"metric": "z_adj_mean"}),
    ("most successful partnership", {"subject": "team"}),
    ("which debater is the most consistent winner", {"metric": "win_pct"}),
    ("toughest schedule faced", {"metric": "sos"}),
    ("which judge is the most lenient", {"metric": "generosity"}),
    ("which judge is the busiest", {"metric": "ballots"}),
    ("judge who most often disagrees with the panel", {"metric": "dissent"}),
    ("who advanced the furthest in brackets", {"metric": "best_break"}),
    # subject paraphrases
    ("strongest duo", {"subject": "team"}),
    ("best pairing", {"subject": "team"}),
    ("which institution produces the best debaters", {"subject": "school"}),
    ("biggest meet", {"subject": "tournament"}),
    ("most active adjudicator", {"subject": "judge"}),
    # intent paraphrases
    ("tally of rounds keira chatwin has debated", {"intent": "count"}),
    ("typical rating of a novice", {"intent": "aggregate"}),
    ("who did austin gordon square off against", {"intent": "opponents"}),
    ("who was keira chatwin paired with", {"intent": "partners"}),
    ("did chatwin defeat gordon", {"intent": "h2h"}),
    # direction paraphrases
    ("feeblest debater with over 50 rounds", {"direction": "asc"}),
    ("most dominant debater", {"direction": "desc"}),
    # combinations
    ("most talented novice from oregon", {"metric": "elo", "region": "OR"}),
    ("finest partnership of 2019", {"subject": "team", "season": 2019}),
    ("most prolific judge in 2023", {"subject": "judge", "season": 2023}),
]


def slots_of(plan) -> dict:
    """Flatten a plan into the slot assignments the test set talks about."""
    out = {"intent": plan.intent, "subject": plan.subject,
           "metric": plan.metric, "direction": plan.direction,
           # `limit` was missing here, so every "top 5" label in the suite was
           # compared against absent and scored 0/103. The parser was setting it
           # correctly the whole time.
           "limit": plan.limit}
    for f in plan.filters:
        out[f.field] = f.value
    return out


def apply_lexicon(v: vocab.Vocabulary, terms: dict[str, list[str]]) -> int:
    """Fold a distilled table into a Vocabulary, returning how many terms landed."""
    added = 0
    for key, words in terms.items():
        slot, value = key.split(":", 1)
        for w in words:
            # A distilled word never overrides one I wrote: the seed is
            # higher-confidence, and the point of this is coverage, not replacement.
            if search.fold(w) in v.terms:
                continue
            v._add(w, slot, value, weight=0.85)
            added += 1
    # Rebuild the fuzzy indexes over the enlarged table.
    v.by_stem, v.dels = {}, {}
    for phrase, terms_ in v.terms.items():
        if " " in phrase:
            continue
        for st in vocab._stems(phrase):
            v.by_stem.setdefault(st, []).extend(terms_)
        if len(phrase) >= 5:
            for d in search.deletions(phrase, 1):
                v.dels.setdefault(d, []).extend(terms_)
    return added


def score(asker, cases) -> tuple[int, int, list]:
    hit = tot = 0
    misses = []
    for question, want in cases:
        plan = asker.parse(question)
        got = slots_of(plan)
        for slot, value in want.items():
            tot += 1
            if got.get(slot) == value:
                hit += 1
            else:
                misses.append((question, slot, value, got.get(slot)))
    return hit, tot, misses


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--lexicon", default=str(DATA / "lexicon_distilled.json"))
    args = ap.parse_args()

    conn = connect()
    index = search.build(conn)

    base = ask.Asker(conn, index)
    hit0, tot0, miss0 = score(base, CASES)
    print(f"HAND-WRITTEN SEED ONLY")
    print(f"  {hit0}/{tot0} slots correct ({hit0/tot0*100:.1f}%)")

    try:
        payload = json.load(open(args.lexicon))
    except FileNotFoundError:
        print(f"\nno distilled lexicon at {args.lexicon}; run tools/distil_lexicon.py")
        return

    grown = ask.Asker(conn, index)
    added = apply_lexicon(grown.vocab, payload["terms"])
    grown.reserved = frozenset(p for p in grown.vocab.terms if " " not in p)
    hit1, tot1, miss1 = score(grown, CASES)
    print(f"\nWITH {payload['model']} DISTILLATION ({added:,} terms added)")
    print(f"  {hit1}/{tot1} slots correct ({hit1/tot1*100:.1f}%)")
    print(f"  change: {hit1 - hit0:+d} slots")

    fixed = {(q, s) for q, s, _w, _g in miss0} - {(q, s) for q, s, _w, _g in miss1}
    broke = {(q, s) for q, s, _w, _g in miss1} - {(q, s) for q, s, _w, _g in miss0}
    if fixed:
        print(f"\n  newly understood ({len(fixed)}):")
        for q, s in sorted(fixed)[:14]:
            print(f"    [{s}] {q}")
    if broke:
        print(f"\n  BROKEN by the distillation ({len(broke)}):")
        for q, s in sorted(broke)[:14]:
            got = next(g for qq, ss, _w, g in miss1 if (qq, ss) == (q, s))
            print(f"    [{s}] {q}  -> {got}")

    REPORTS.mkdir(exist_ok=True)
    json.dump({"model": payload["model"], "terms_added": added,
               "base": {"hit": hit0, "total": tot0},
               "distilled": {"hit": hit1, "total": tot1},
               "fixed": sorted(f"{s}: {q}" for q, s in fixed),
               "broken": sorted(f"{s}: {q}" for q, s in broke)},
              open(REPORTS / "paraphrase_eval.json", "w"), indent=1)
    print(f"\nwrote {REPORTS / 'paraphrase_eval.json'}")


if __name__ == "__main__":
    main()
