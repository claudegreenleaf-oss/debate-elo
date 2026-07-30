"""Settle the ship/no-ship question for a static embedding, on held-out evidence.

Four models on the old 30-slot set all produced +0, and all of them fixed the SAME two
slots and broke the SAME two. That pattern - identical across a 40x parameter range -
said the fault was the combination rule, not the model: the hybrid overrode the parser
whenever a slot sat at its default, with no test of whether the embedding was actually
confident.

This tunes that rule properly. For each slot the embedding produces a MARGIN (the top
slot value's cosine minus the runner-up's), and the override only fires above a
threshold. The threshold is fitted on the TRAIN split and reported on TEST, where the
templates were never seen during fitting - so a threshold that merely memorises "who is
the best X" cannot pass.

Decision rule, fixed before running: the embedding ships only if it improves the TEST
split. A gain confined to train is overfitting, and a wash is a reason not to add 7.6 MB
to the bundle.

Run on a box with model2vec:
    ssh ubuntu@... '~/embed-venv/bin/python hybrid_tune.py'
"""
from __future__ import annotations

import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _paths import DATA, REPORTS, connect  # noqa: E402

from distil_lexicon import SLOT_PHRASES  # noqa: E402

# A slot sitting at its default is the parser saying "I found nothing".
DEFAULTS = {"intent": "rank", "subject": "debater", "metric": "elo",
            "direction": "desc"}
THRESHOLDS = [0.0, 0.005, 0.01, 0.02, 0.03, 0.04, 0.05, 0.07, 0.10, 0.15, 0.25]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default="minishlab/potion-base-8M")
    ap.add_argument("--suite", default=str(DATA / "question_suite.json"))
    ap.add_argument("--out", default=str(REPORTS / "hybrid_tune.json"))
    args = ap.parse_args()

    import numpy as np
    from model2vec import StaticModel

    from npdl_elo import ask, search
    from paraphrase_eval import slots_of

    suite = json.load(open(args.suite))
    cases = suite["cases"]
    print(f"{len(cases):,} questions, "
          f"{sum(len(c['want']) for c in cases):,} slots", flush=True)

    print(f"loading {args.model} ...", flush=True)
    model = StaticModel.from_pretrained(args.model)
    emb = np.asarray(model.embedding)
    print(f"  matrix {emb.shape}, {emb.size/1e6:.1f} MB int8", flush=True)

    slots = list(SLOT_PHRASES)

    def enc(texts):
        v = np.asarray(model.encode(list(texts)), dtype=np.float32)
        return v / np.clip(np.linalg.norm(v, axis=1, keepdims=True), 1e-9, None)

    slot_vecs = enc([SLOT_PHRASES[s] for s in slots])
    questions = [c["question"] for c in cases]
    sims = enc(questions) @ slot_vecs.T
    print("  embedded", flush=True)

    # Per question, per slot NAME: the best value and its margin over the runner-up
    # WITHIN that slot name. A margin against a different slot's phrase would be
    # meaningless - "metric" competing with "subject" says nothing about confidence.
    by_slot_name: dict[str, list[int]] = {}
    for si, (name, _value) in enumerate(slots):
        by_slot_name.setdefault(name, []).append(si)

    semantic: list[dict[str, tuple[str, float]]] = []
    for qi in range(len(questions)):
        best: dict[str, tuple[str, float]] = {}
        for name, idxs in by_slot_name.items():
            scored = sorted(((float(sims[qi, si]), slots[si][1]) for si in idxs),
                            reverse=True)
            if len(scored) == 1:
                best[name] = (scored[0][1], 1.0)
            else:
                best[name] = (scored[0][1], scored[0][0] - scored[1][0])
        semantic.append(best)

    conn = connect()
    asker = ask.Asker(conn, search.build(conn))
    parsed = [slots_of(asker.parse(q)) for q in questions]
    print("  parsed", flush=True)

    def evaluate(threshold: float, split: str | None) -> tuple[int, int]:
        hit = tot = 0
        for i, case in enumerate(cases):
            if split and case["split"] != split:
                continue
            got = dict(parsed[i])
            for name, default in DEFAULTS.items():
                if got.get(name) != default:
                    continue
                value, margin = semantic[i].get(name, (None, 0.0))
                if value is not None and margin >= threshold:
                    got[name] = value
            for slot, want in case["want"].items():
                tot += 1
                hit += got.get(slot) == want
        return hit, tot

    print(f"\n  {'threshold':>10}{'train':>16}{'test':>16}")
    rows = []
    for th in THRESHOLDS:
        trh, trt = evaluate(th, "train")
        teh, tet = evaluate(th, "test")
        rows.append({"threshold": th, "train": trh / trt, "test": teh / tet,
                     "train_n": trt, "test_n": tet})
        print(f"  {th:>10.3f}{trh/trt*100:>15.2f}%{teh/tet*100:>15.2f}%")

    # Baseline: the parser alone is threshold = infinity (never override).
    base_tr = evaluate(1e9, "train")
    base_te = evaluate(1e9, "test")
    print(f"  {'parser':>10}{base_tr[0]/base_tr[1]*100:>15.2f}%"
          f"{base_te[0]/base_te[1]*100:>15.2f}%")

    best_row = max(rows, key=lambda r: r["train"])
    gain_test = best_row["test"] - base_te[0] / base_te[1]
    print(f"\n  threshold chosen on TRAIN: {best_row['threshold']:.3f}"
          f" (train {best_row['train']*100:.2f}%)")
    print(f"  its TEST accuracy: {best_row['test']*100:.2f}% vs parser "
          f"{base_te[0]/base_te[1]*100:.2f}%  ->  {gain_test*100:+.2f} points")
    ships = gain_test > 0.002          # half a point of test accuracy, minimum
    print(f"\n  VERDICT: {'SHIP' if ships else 'DO NOT SHIP'} the embedding")

    # Which slots the embedding actually helps, at the chosen threshold.
    th = best_row["threshold"]
    per_slot: dict[str, list[int]] = {}
    for i, case in enumerate(cases):
        if case["split"] != "test":
            continue
        got = dict(parsed[i])
        for name, default in DEFAULTS.items():
            if got.get(name) != default:
                continue
            value, margin = semantic[i].get(name, (None, 0.0))
            if value is not None and margin >= th:
                got[name] = value
        for slot, want in case["want"].items():
            b = per_slot.setdefault(slot, [0, 0, 0])
            b[1] += 1
            b[0] += got.get(slot) == want
            b[2] += parsed[i].get(slot) == want
    print(f"\n  TEST slots at threshold {th:.3f}")
    print(f"  {'slot':<14}{'parser':>9}{'hybrid':>9}{'n':>7}{'delta':>8}")
    for slot in sorted(per_slot, key=lambda s: -per_slot[s][1]):
        hy, n, pa = per_slot[slot]
        print(f"  {slot:<14}{pa:>9}{hy:>9}{n:>7}{hy - pa:>+8}")

    json.dump({"model": args.model, "matrix": list(emb.shape),
               "mb_int8": round(emb.size / 1e6, 1), "rows": rows,
               "parser_train": base_tr[0] / base_tr[1],
               "parser_test": base_te[0] / base_te[1],
               "chosen_threshold": th, "test_gain": gain_test,
               "ships": bool(ships),
               "per_slot_test": {k: {"parser": v[2], "hybrid": v[0], "n": v[1]}
                                 for k, v in per_slot.items()}},
              open(args.out, "w"), indent=1)
    print(f"\nwrote {args.out}")


if __name__ == "__main__":
    main()
