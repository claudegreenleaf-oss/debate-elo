"""Learn the search ranking function instead of hand-tuning it.

Everything the scorer currently does rests on constants I chose: a substring hit is
worth ``100 - 4*position - 0.15*length``, matching a name PART costs 4, matching an
alias costs 6, prominence spans 12, a context hit is worth 12. Each was picked to fix
a specific failure and each is a guess. Two of them were measurably wrong before the
harness caught them.

The fix is to fit them. There is labelled data: ``search_eval.make_queries`` generates
realistic queries (full name, surname, reversed, nickname, initial, typo, dropped
character) from a known target, so every query comes with its correct answer for free.
That is a learning-to-rank problem with no annotation cost.

Design decisions that matter for honesty:

*Split by TARGET, not by query.* The same entity generates eight query shapes. Putting
some of its queries in train and others in test leaks the answer - the model would see
"katherine doran" in training and be tested on "doran katherine". Entities are
disjoint between the folds.

*Negatives come from the base scorer's top-K*, not from random entities. A random
negative is trivially separable and the model would learn nothing useful; the ones that
matter are the near-misses that currently outrank the right answer.

*Logistic regression, not a forest.* Not because it scores better, but because the
result is 20-odd weights that ship as JSON and can be read. A gradient-boosted ranker
would be a 2 MB artefact the page cannot use and nobody can inspect.

Reported against the hand-tuned scorer on the held-out entities. If it does not beat
them there, it does not ship, and that is a real possible outcome.

Run: WORKERS=100 python3 tools/search_ltr.py
"""
from __future__ import annotations

import json
import math
import os
import random
import sys
from concurrent.futures import ProcessPoolExecutor

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _paths import DATA, REPORTS, connect  # noqa: E402

from npdl_elo import search  # noqa: E402
import search_eval as SE  # noqa: E402

SEED = 20260730
TOPK = 25            # negatives per query, from the base scorer's shortlist
SAMPLE = int(os.environ.get("SAMPLE", "1500"))
WORKERS = int(os.environ.get("WORKERS", "8"))
LIMIT = 5

FEATURES = [
    "exact", "prefix", "substr", "pos_frac", "len_ratio", "tok_overlap",
    "alias_hit", "ctx_hit", "edit1", "same_first", "q_words", "c_words",
    "kind_debater", "kind_team", "kind_school", "kind_tournament",
    "kind_judge", "kind_round", "prom_norm", "bias",
]

_ROWS: list = []
_F: dict = {}


def featurise(q: str, i: int) -> list[float]:
    """Features for one (query, candidate) pair. All bounded, all cheap."""
    r = _ROWS[i]
    name = r[_F["fold"]]
    aka = r[_F["aka"]]
    ctx = r[_F["ctx"]]
    kind = r[_F["kind"]]
    prom = r[_F["prom"]]

    qt = set(q.split())
    ct = set(name.split())
    pos = name.find(q)
    alias_hit = 0.0
    if aka:
        for form in aka.split(search.ALIAS_SEP):
            if form == q:
                alias_hit = 1.0
                break
            if form and q in form:
                alias_hit = max(alias_hit, 0.5)
    return [
        1.0 if name == q else 0.0,
        1.0 if name.startswith(q) else 0.0,
        1.0 if pos >= 0 else 0.0,
        (pos / max(len(name), 1)) if pos >= 0 else 1.0,
        min(len(q), len(name)) / max(len(q), len(name), 1),
        len(qt & ct) / max(len(qt | ct), 1),
        alias_hit,
        1.0 if (ctx and q in ctx) else 0.0,
        1.0 if _within_one(q, name) else 0.0,
        1.0 if (name and q and name[0] == q[0]) else 0.0,
        min(len(qt), 5) / 5.0,
        min(len(ct), 5) / 5.0,
        1.0 if kind == "debater" else 0.0,
        1.0 if kind == "team" else 0.0,
        1.0 if kind == "school" else 0.0,
        1.0 if kind == "tournament" else 0.0,
        1.0 if kind == "judge" else 0.0,
        1.0 if kind == "round" else 0.0,
        prom / 350.0,
        1.0,
    ]


def _within_one(a: str, b: str) -> bool:
    if abs(len(a) - len(b)) > 1:
        return False
    if a == b:
        return True
    if len(a) > len(b):
        a, b = b, a
    # a is the shorter; allow one insertion or one substitution.
    for i in range(len(b)):
        if a[:i] + b[i:i + 1] + a[i:] == b or a[:i] + a[i + 1:] == b[:i] + b[i + 1:]:
            return True
    return a == b[:-1] or a == b[1:]


def base_score(q: str, i: int) -> float:
    r = _ROWS[i]
    return SE.score_entity(q, r[_F["fold"]], r[_F["aka"]], r[_F["ctx"]],
                           r[_F["prom"]])


def _shortlist(q: str) -> list[int]:
    scored = []
    for i in range(len(_ROWS)):
        s = base_score(q, i)
        if s > 0:
            scored.append((s, i))
    scored.sort(key=lambda x: -x[0])
    return [i for _, i in scored[:TOPK]]


def _examples(jobs):
    """Build (features, label, query-id) rows for a slice of targets."""
    out = []
    for qid, (target, label, seed) in enumerate(jobs):
        rng = random.Random(seed)
        for shape, q in SE.make_queries(label, rng).items():
            if len(q) < 2:
                continue
            cands = _shortlist(q)
            if target not in cands:
                cands = cands[:TOPK - 1] + [target]
            for i in cands:
                # The REAL hand-tuned score is stored, not reconstructed later from
                # features. A proxy would be comparing the learned ranker against an
                # approximation of its rival, which is not a comparison.
                out.append((featurise(q, i), 1 if i == target else 0,
                            f"{seed}:{shape}", i, target, base_score(q, i)))
    return out


def main() -> None:
    import numpy as np
    from sklearn.linear_model import LogisticRegression

    conn = connect()
    index = search.build(conn)
    global _ROWS, _F
    _ROWS = index["rows"]
    _F = {n: i for i, n in enumerate(index["fields"])}
    SE._NAMES = [r[_F["fold"]] for r in _ROWS]

    rng = random.Random(SEED)
    by_kind: dict[str, list[int]] = {}
    for i, r in enumerate(_ROWS):
        by_kind.setdefault(r[_F["kind"]], []).append(i)
    targets: list[int] = []
    per = max(1, SAMPLE // len(by_kind))
    for _k, idxs in by_kind.items():
        rng.shuffle(idxs)
        targets += idxs[:per]
    # Resolved names only: a bare surname has no single right answer.
    targets = [t for t in targets
               if len(search.fold(search.short(_ROWS[t][_F["label"]])).split()) > 1]
    rng.shuffle(targets)

    # Split by ENTITY, so no target's queries appear on both sides.
    cut = int(len(targets) * 0.6)
    train_t, test_t = targets[:cut], targets[cut:]
    print(f"{len(_ROWS):,} entities | {len(train_t):,} train targets, "
          f"{len(test_t):,} test targets", flush=True)

    def build(ts):
        jobs = [(t, _ROWS[t][_F["label"]], SEED + t) for t in ts]
        chunks = [jobs[i::WORKERS] for i in range(WORKERS)]
        out = []
        with ProcessPoolExecutor(max_workers=WORKERS) as ex:
            for part in ex.map(_examples, chunks):
                out += part
        return out

    train = build(train_t)
    print(f"  train rows {len(train):,}", flush=True)
    X = np.array([r[0] for r in train], dtype=np.float64)
    y = np.array([r[1] for r in train], dtype=np.int32)
    model = LogisticRegression(max_iter=2000, C=1.0, class_weight="balanced")
    model.fit(X, y)
    weights = dict(zip(FEATURES, model.coef_[0].tolist()))
    weights["_intercept"] = float(model.intercept_[0])

    print("\nfitted weights (largest magnitude first)")
    for k, v in sorted(weights.items(), key=lambda kv: -abs(kv[1]))[:14]:
        print(f"  {k:<18}{v:+.3f}")

    # --- held-out comparison -------------------------------------------
    test = build(test_t)
    print(f"\n  test rows {len(test):,}", flush=True)
    groups: dict[str, list] = {}
    for feats, lab, qid, i, target, base in test:
        groups.setdefault(qid, []).append((feats, lab, i, target, base))

    w = np.array([weights[f] for f in FEATURES])
    hit1 = hit5 = base1 = base5 = n = 0
    for qid, rows in groups.items():
        if not any(lab for _f, lab, _i, _t, _b in rows):
            continue
        n += 1
        target = rows[0][3]
        learned = sorted(rows, key=lambda r: -float(np.dot(w, r[0])))
        top = [r[2] for r in learned[:LIMIT]]
        hit1 += top[0] == target
        hit5 += target in top
        based = sorted(rows, key=lambda r: -r[4])   # stored hand-tuned score
        btop = [r[2] for r in based[:LIMIT]]
        base1 += btop[0] == target
        base5 += target in btop

    print(f"\nHELD-OUT ({n:,} queries over {len(test_t):,} unseen entities)")
    print(f"  {'ranker':<22}{'recall@1':>10}{'recall@5':>10}")
    print(f"  {'hand-tuned':<22}{base1/n*100:>9.1f}%{base5/n*100:>9.1f}%")
    print(f"  {'learned (logistic)':<22}{hit1/n*100:>9.1f}%{hit5/n*100:>9.1f}%")
    better = hit1 > base1
    print(f"\n  learned ranker is {'BETTER' if better else 'NOT better'} on recall@1"
          f" -> {'ship it' if better else 'do not ship it'}")

    REPORTS.mkdir(exist_ok=True)
    json.dump({"features": FEATURES, "weights": weights,
               "held_out": {"queries": n, "base_r1": base1 / n, "base_r5": base5 / n,
                            "learned_r1": hit1 / n, "learned_r5": hit5 / n},
               "ships": bool(better)},
              open(REPORTS / "search_ltr.json", "w"), indent=1)
    if better:
        json.dump({"features": FEATURES, "weights": weights},
                  open(DATA / "search_ranker.json", "w"), indent=1)
        print(f"  wrote {DATA / 'search_ranker.json'}")
    print(f"  wrote {REPORTS / 'search_ltr.json'}")


if __name__ == "__main__":
    main()
