"""Two things the first search evaluation could not measure.

**Typos.** `search_eval.py` reported 0% recall on the ``typo`` shape for both the old
and the new inputs, and that number said nothing: a substituted character defeats both
substring and subsequence matching by construction, and the harness never modelled the
page's phonetic tier. So typo tolerance was simply unmeasured. This measures it, with
and without a SymSpell deletion index.

SymSpell (Garbe) precomputes the deletions of every dictionary term. A substitution,
transposition or insertion in the QUERY is a deletion in the TERM, so an index of
deletes alone catches all four edit types - about 1,870x faster than a BK-tree at
distance 3. It is language-agnostic, which matters here: Beider-Morse is the better
phonetic matcher in general but its rules are Russian, Polish, German, Hebrew, French
and Spanish, and this corpus is heavily South and East Asian (Javangula, Sukumar,
Zheng, Kankanala, Mahalingam). Phonetic codes built on European pronunciation would be
guessing at most of these names; edit distance is not.

**Attribute queries.** The richer context field means things like "gm nueva",
"oregon 2023" or "berkeley judges" can match at all. This reports how many entities
each attribute reaches, which is the ceiling on those queries being useful.

Run: WORKERS=110 python3 tools/search_smart.py
"""
from __future__ import annotations

import json
import os
import random
import sys
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _paths import REPORTS, connect  # noqa: E402

from npdl_elo import search  # noqa: E402
import search_eval as SE  # noqa: E402

SEED = 20260730
LIMIT = 5
SAMPLE = int(os.environ.get("SAMPLE", "500"))
WORKERS = int(os.environ.get("WORKERS", "8"))
MAX_EDITS = 1

_NAMES: list = []
_DEL: dict = {}
_PROM: list = []


def build_delete_index(folds: list[str]) -> dict[str, list[int]]:
    """deletion -> entity ids. Built over whole folded names and their tokens.

    Tokens as well as whole names, because a typo in a surname should be findable
    without retyping the forename correctly.
    """
    idx: dict[str, list[int]] = defaultdict(list)
    for i, f in enumerate(folds):
        if not f:
            continue
        terms = {f} | set(f.split())
        for term in terms:
            if len(term) < 3:
                continue
            for d in search.deletions(term, MAX_EDITS):
                idx[d].append(i)
    return idx


def _dist_le(a: str, b: str, k: int) -> bool:
    """Is the DAMERAU-Levenshtein distance between a and b at most k?

    Damerau, not plain Levenshtein, and the difference is the whole point for a name
    search: a transposition ("chatwni" for "chatwin") is ONE Damerau edit and TWO
    plain ones. With plain Levenshtein the verification step rejected every
    transposed query the deletion index had correctly surfaced, and transpose recall
    measured 3.4% with the index against 3.4% without it - the index looked useless
    when it was the checker throwing the answers away.

    Optimal string alignment: enough for adjacent swaps, which is what a typing
    error is.
    """
    if abs(len(a) - len(b)) > k:
        return False
    prev2: list[int] = []
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i] + [0] * len(b)
        best = cur[0]
        for j, cb in enumerate(b, 1):
            cur[j] = min(prev[j] + 1, cur[j - 1] + 1,
                         prev[j - 1] + (ca != cb))
            if (i > 1 and j > 1 and ca == b[j - 2] and a[i - 2] == cb):
                cur[j] = min(cur[j], prev2[j - 2] + 1)
            best = min(best, cur[j])
        if best > k:
            return False
        prev2, prev = prev, cur
    return prev[len(b)] <= k


def symspell_candidates(q: str) -> list[int]:
    """Entities whose name or a token of it is within MAX_EDITS of the query."""
    seen: set[int] = set()
    for d in search.deletions(q, MAX_EDITS):
        for i in _DEL.get(d, ()):  # noqa: B007
            seen.add(i)
    out = []
    for i in seen:
        f = _NAMES[i]
        if _dist_le(q, f, MAX_EDITS) or any(
                _dist_le(q, t, MAX_EDITS) for t in f.split()):
            out.append(i)
    return out


def _run(jobs):
    shapes = ["typo", "drop", "transpose"]
    out = {v: {s: [0, 0, 0] for s in shapes} for v in ("without", "with")}
    for target, label, seed in jobs:
        rng = random.Random(seed)
        base = search.fold(search.short(label))
        parts = [p for p in base.split() if p]
        if not parts:
            continue
        tok = max(parts, key=len)
        if len(tok) < 4:
            continue
        i = rng.randrange(1, len(tok) - 1)
        sub = "abcdefghijklmnopqrstuvwxyz"[(ord(tok[i]) - 97 + 7) % 26]
        variants = {
            "typo": base.replace(tok, tok[:i] + sub + tok[i + 1:], 1),
            "drop": base.replace(tok, tok[:i] + tok[i + 1:], 1),
            "transpose": base.replace(
                tok, tok[:i] + tok[i + 1] + tok[i] + tok[i + 2:], 1),
        }
        for shape, q in variants.items():
            if len(q) < 3:
                continue
            # WITHOUT: substring/subsequence only, as the harness scored before.
            scored = [(SE.score_entity(q, _NAMES[i2], "", "", _PROM[i2]), i2)
                      for i2 in range(len(_NAMES))]
            scored = [x for x in scored if x[0] > 0]
            scored.sort(key=lambda x: -x[0])
            top = [i2 for _, i2 in scored[:LIMIT]]
            cell = out["without"][shape]
            cell[2] += 1
            if top and top[0] == target:
                cell[0] += 1
            if target in top:
                cell[1] += 1
            # WITH: the deletion index supplies candidates, then prominence orders.
            cands = symspell_candidates(q)
            cands.sort(key=lambda i2: -(_PROM[i2] - abs(len(_NAMES[i2]) - len(q))))
            top2 = cands[:LIMIT]
            cell = out["with"][shape]
            cell[2] += 1
            if top2 and top2[0] == target:
                cell[0] += 1
            if target in top2:
                cell[1] += 1
    return out


def main() -> None:
    conn = connect()
    index = search.build(conn)
    F = {n: i for i, n in enumerate(index["fields"])}
    rows = index["rows"]

    global _NAMES, _DEL, _PROM
    _NAMES = [r[F["fold"]] for r in rows]
    _PROM = [r[F["prom"]] for r in rows]
    _DEL = build_delete_index(_NAMES)
    print(f"{len(rows):,} entities | deletion index {len(_DEL):,} keys "
          f"(edit distance {MAX_EDITS})")
    raw = sum(len(v) for v in _DEL.values())
    print(f"  {raw:,} postings - which is why it is built in the page at load "
          f"rather than shipped\n")

    rng = random.Random(SEED)
    by_kind: dict[str, list[int]] = {}
    for i, r in enumerate(rows):
        by_kind.setdefault(r[F["kind"]], []).append(i)
    targets: list[int] = []
    for _kind, idxs in by_kind.items():
        rng.shuffle(idxs)
        targets += idxs[:SAMPLE]
    # Only entities with a real multi-token name: a bare surname cannot be told
    # apart from the dozens of others sharing it, typo or no typo.
    targets = [t for t in targets
               if len(search.fold(search.short(rows[t][F["label"]])).split()) > 1]

    jobs = [(t, rows[t][F["label"]], SEED + t) for t in targets]
    chunks = [jobs[i::WORKERS] for i in range(WORKERS)]
    shapes = ["typo", "drop", "transpose"]
    tally = {v: {s: [0, 0, 0] for s in shapes} for v in ("without", "with")}
    with ProcessPoolExecutor(max_workers=WORKERS) as ex:
        for part in ex.map(_run, chunks):
            for v in ("without", "with"):
                for s in shapes:
                    for k in range(3):
                        tally[v][s][k] += part[v][s][k]

    print(f"TYPO TOLERANCE  ({len(targets):,} resolved-name targets)")
    print(f"{'edit':<12}{'n':>7}{'recall@1 without':>18}{'with':>8}"
          f"{'recall@5 without':>18}{'with':>8}")
    print("-" * 71)
    summary = {}
    for s in shapes:
        w0, w1 = tally["without"][s], tally["with"][s]
        if not w1[2]:
            continue
        summary[s] = {"n": w1[2], "r1_without": w0[0] / w0[2], "r1_with": w1[0] / w1[2],
                      "r5_without": w0[1] / w0[2], "r5_with": w1[1] / w1[2]}
        print(f"{s:<12}{w1[2]:>7,}{w0[0]/w0[2]*100:>17.1f}%{w1[0]/w1[2]*100:>7.1f}%"
              f"{w0[1]/w0[2]*100:>17.1f}%{w1[1]/w1[2]*100:>7.1f}%")

    # --- attribute reach ----------------------------------------------------
    print(f"\nATTRIBUTE QUERIES now possible via the context field")
    probes = {
        "gm": "title code", "grandmaster": "title label", "octos": "break depth",
        "novice": "division", "CA1": "region", "OR": "region", "NY": "region",
        "2023": "season", "nueva": "school", "berkeley": "school or tournament",
    }
    print(f"  {'probe':<14}{'meaning':<22}{'entities reached':>18}")
    reach = {}
    for probe, meaning in probes.items():
        q = search.fold(probe)
        n = sum(1 for r in rows if q and q in r[F["ctx"]])
        reach[probe] = n
        print(f"  {probe:<14}{meaning:<22}{n:>18,}")

    REPORTS.mkdir(exist_ok=True)
    dest = REPORTS / "search_smart.json"
    json.dump({"max_edits": MAX_EDITS, "delete_index_keys": len(_DEL),
               "delete_index_postings": raw, "typo": summary,
               "attribute_reach": reach}, open(dest, "w"), indent=1)
    print(f"\nwrote {dest}")


if __name__ == "__main__":
    main()
