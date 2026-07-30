"""Does sentence-to-sentence embedding fix what word-to-sentence could not?

The distillation experiment failed and the diagnosis was specific: it compared a single
WORD ("talented") to a slot SENTENCE ("a debater's skill rating, how strong they are").
E5 and MiniLM are trained on query-passage pairs, so a bare word carries too little
context to score well - only 7 of 23 test paraphrases were assigned at all, and one of
those was wrong.

This tests the comparison those models ARE trained for: embed the whole QUESTION and
match it against the slot phrases. If that works, shipping a small encoder to the device
is justified; if it does not, the parser is the whole story and no model should ship.

Two models, because the answer differs by what can reach a browser:
  all-MiniLM-L6-v2   22M params, 384 dim  -> ~23 MB int8 ONNX, CAN ship
  e5-large-v2       335M params, 1024 dim -> 1.3 GB, cannot ship; the quality ceiling

Reported as slot accuracy on the same adversarial paraphrase set the distillation was
measured on, three ways: the parser alone, the embedding alone, and the parser with the
embedding filling only the slots it left at their default. The third is what would
actually ship, because the parser is exact where it fires and the model is a fallback.

Run on a box:
  ssh ubuntu@... '~/embed-venv/bin/python semantic_slots.py --model ...'
"""
from __future__ import annotations

import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

# The same slot phrases the distillation used, so the two experiments differ only in
# what is being embedded on the query side.
from distil_lexicon import SLOT_PHRASES  # noqa: E402

# Defaults the parser falls back to when it finds nothing. A slot sitting at its
# default is the signal that the embedding should be consulted.
DEFAULTS = {"intent": "rank", "subject": "debater", "metric": "elo",
            "direction": "desc"}


def encode(model, tok, texts, batch, prefix):
    import torch
    vecs = []
    with torch.no_grad():
        for i in range(0, len(texts), batch):
            enc = tok([prefix + t for t in texts[i:i + batch]], padding=True,
                      truncation=True, max_length=64, return_tensors="pt")
            out = model(**enc).last_hidden_state
            mask = enc["attention_mask"].unsqueeze(-1).float()
            pooled = (out * mask).sum(1) / mask.sum(1).clamp(min=1e-9)
            vecs.append(torch.nn.functional.normalize(pooled, p=2, dim=1))
    return torch.cat(vecs)


def _main_static(args) -> None:
    """Model2Vec / potion path: a token lookup table, no transformer at inference.

    Kept separate because the whole point of these models is that there is no forward
    pass - encode() is a gather plus a mean, which is why 512 texts take 4 ms. The
    deployable artefact is the embedding MATRIX (vocab x dim), not the HF cache
    directory, which carries several redundant formats.
    """
    import numpy as np
    from model2vec import StaticModel

    from _paths import connect
    from npdl_elo import ask, search
    from paraphrase_eval import CASES, slots_of

    print(f"loading {args.model} (static) ...", flush=True)
    model = StaticModel.from_pretrained(args.model)
    emb = np.asarray(model.embedding)
    print(f"  embedding matrix {emb.shape} -> "
          f"{emb.size * 4 / 1e6:.1f} MB float32, {emb.size / 1e6:.1f} MB int8")

    slots = list(SLOT_PHRASES)

    def enc(texts):
        v = np.asarray(model.encode(list(texts)), dtype=np.float64)
        n = np.linalg.norm(v, axis=1, keepdims=True)
        return v / np.clip(n, 1e-9, None)

    slot_vecs = enc([SLOT_PHRASES[s] for s in slots])
    questions = [q for q, _w in CASES]
    sims = enc(questions) @ slot_vecs.T

    semantic = []
    for qi in range(len(questions)):
        best = {}
        for si, (slot, value) in enumerate(slots):
            score = float(sims[qi, si])
            if score < args.floor:
                continue
            if slot not in best or score > best[slot][0]:
                best[slot] = (score, value)
        semantic.append({k: v for k, (_s, v) in best.items()})

    conn = connect()
    index = search.build(conn)
    asker = ask.Asker(conn, index)
    p_hit = s_hit = h_hit = tot = 0
    gains, losses = [], []
    for qi, (question, want) in enumerate(CASES):
        parsed = slots_of(asker.parse(question))
        sem = semantic[qi]
        hybrid = dict(parsed)
        for slot, default in DEFAULTS.items():
            if parsed.get(slot) == default and slot in sem:
                hybrid[slot] = sem[slot]
        for slot, value in want.items():
            tot += 1
            p_ok, h_ok = parsed.get(slot) == value, hybrid.get(slot) == value
            p_hit += p_ok
            s_hit += sem.get(slot) == value
            h_hit += h_ok
            if h_ok and not p_ok:
                gains.append((slot, question, parsed.get(slot), hybrid.get(slot)))
            if p_ok and not h_ok:
                losses.append((slot, question, parsed.get(slot), hybrid.get(slot)))

    print(f"\nSLOT ACCURACY over {tot} slots in {len(CASES)} paraphrases")
    print(f"  {'parser alone':<28}{p_hit}/{tot}  {p_hit/tot*100:.1f}%")
    print(f"  {'static embedding alone':<28}{s_hit}/{tot}  {s_hit/tot*100:.1f}%")
    print(f"  {'parser + static fallback':<28}{h_hit}/{tot}  {h_hit/tot*100:.1f}%")
    print(f"\n  hybrid change vs parser: {h_hit - p_hit:+d} slots")
    for label, rows in (("fixed", gains), ("BROKEN", losses)):
        if rows:
            print(f"\n  {label} ({len(rows)}):")
            for slot, q, was, now in rows[:10]:
                print(f"    [{slot}] {q[:50]:<52}{was} -> {now}")

    with open(args.out, "w") as fh:
        json.dump({"model": args.model, "static": True,
                   "matrix": list(emb.shape),
                   "mb_int8": round(emb.size / 1e6, 1),
                   "slots": tot, "parser": p_hit, "semantic": s_hit,
                   "hybrid": h_hit}, fh, indent=1)
    print(f"\nwrote {args.out}")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default="sentence-transformers/all-MiniLM-L6-v2")
    ap.add_argument("--batch", type=int, default=64)
    ap.add_argument("--floor", type=float, default=0.0,
                    help="minimum cosine before a slot is filled at all")
    ap.add_argument("--out", default="semantic_slots.json")
    ap.add_argument("--static", action="store_true",
                    help="load via model2vec StaticModel (potion / model2vec models)")
    args = ap.parse_args()

    if args.static:
        return _main_static(args)

    import torch
    from transformers import AutoModel, AutoTokenizer
    torch.set_num_threads(os.cpu_count() or 8)

    from _paths import connect
    from npdl_elo import ask, search
    from paraphrase_eval import CASES, slots_of

    print(f"loading {args.model} ...", flush=True)
    tok = AutoTokenizer.from_pretrained(args.model)
    mdl = AutoModel.from_pretrained(args.model)
    mdl.eval()
    params = sum(p.numel() for p in mdl.parameters())
    print(f"  {params/1e6:.0f}M params, dim {mdl.config.hidden_size}")
    is_e5 = "e5" in args.model.lower()

    slots = list(SLOT_PHRASES)
    slot_vecs = encode(mdl, tok, [SLOT_PHRASES[s] for s in slots], args.batch,
                       "passage: " if is_e5 else "")

    questions = [q for q, _w in CASES]
    q_vecs = encode(mdl, tok, questions, args.batch, "query: " if is_e5 else "")
    sims = q_vecs @ slot_vecs.T

    # Best slot value per slot NAME per question, so a question can fill metric and
    # subject independently rather than only its single closest phrase.
    semantic: list[dict] = []
    for qi in range(len(questions)):
        best: dict[str, tuple[float, str]] = {}
        for si, (slot, value) in enumerate(slots):
            score = float(sims[qi, si])
            if score < args.floor:
                continue
            cur = best.get(slot)
            if cur is None or score > cur[0]:
                best[slot] = (score, value)
        semantic.append({k: v for k, (_s, v) in best.items()})

    conn = connect()
    index = search.build(conn)
    asker = ask.Asker(conn, index)

    p_hit = s_hit = h_hit = tot = 0
    rows = []
    for qi, (question, want) in enumerate(CASES):
        plan = asker.parse(question)
        parsed = slots_of(plan)
        sem = semantic[qi]
        # Hybrid: keep the parser's answer unless it is sitting at the default.
        hybrid = dict(parsed)
        for slot, default in DEFAULTS.items():
            if parsed.get(slot) == default and slot in sem:
                hybrid[slot] = sem[slot]
        for slot, value in want.items():
            tot += 1
            p_ok = parsed.get(slot) == value
            s_ok = sem.get(slot) == value
            h_ok = hybrid.get(slot) == value
            p_hit += p_ok
            s_hit += s_ok
            h_hit += h_ok
            if not p_ok or not h_ok:
                rows.append({"question": question, "slot": slot, "want": value,
                             "parser": parsed.get(slot), "semantic": sem.get(slot),
                             "hybrid": hybrid.get(slot)})

    print(f"\nSLOT ACCURACY over {tot} slots in {len(CASES)} adversarial paraphrases")
    print(f"  {'parser alone':<28}{p_hit}/{tot}  {p_hit/tot*100:.1f}%")
    print(f"  {'embedding alone':<28}{s_hit}/{tot}  {s_hit/tot*100:.1f}%")
    print(f"  {'parser + embedding fallback':<28}{h_hit}/{tot}  {h_hit/tot*100:.1f}%")
    print(f"\n  hybrid change vs parser: {h_hit - p_hit:+d} slots")

    gains = [r for r in rows if r["hybrid"] == r["want"] and r["parser"] != r["want"]]
    losses = [r for r in rows if r["parser"] == r["want"] and r["hybrid"] != r["want"]]
    if gains:
        print(f"\n  fixed by the embedding ({len(gains)}):")
        for r in gains[:12]:
            print(f"    [{r['slot']}] {r['question'][:52]:<54}"
                  f"{r['parser']} -> {r['hybrid']}")
    if losses:
        print(f"\n  BROKEN by the embedding ({len(losses)}):")
        for r in losses[:12]:
            print(f"    [{r['slot']}] {r['question'][:52]:<54}"
                  f"{r['parser']} -> {r['hybrid']}")

    with open(args.out, "w") as fh:
        json.dump({"model": args.model, "params_m": round(params / 1e6, 1),
                   "dim": mdl.config.hidden_size, "floor": args.floor,
                   "slots": tot, "parser": p_hit, "semantic": s_hit,
                   "hybrid": h_hit, "detail": rows}, fh, indent=1)
    print(f"\nwrote {args.out}")


if __name__ == "__main__":
    main()
