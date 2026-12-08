"""The report's own engine, re-run on TODAY's corpus, as a control for vintage.

`reports/search_eval.json` was computed on the scoped 12,388-debater database
with 9,877 teams in the index (34,116 entities). The shipped bundle is a
different vintage — 19,256 debaters, no teams, no rounds, 36,076 entities — so
its recall numbers are not comparable to that report term for term, and a live
measurement that lands away from the report's column tells you nothing about
the port until the vintage is held fixed.

This holds the ENGINE fixed and moves the corpus. It is `search_eval.py`'s "new"
arm — `npdl_elo/search.py` data under `search_eval.py:46-93`'s scorer — over the
same query set the live run uses (`tools/search_eval_queries.py`, seed 20260730,
400 per kind), restricted to exactly what the page can return:

  * the four kinds `find()`'s contract has (no teams, no rounds);
  * only entities whose ref has a row in the shipped bundle, because the
    open-division filter drops rows the search index still carries and an
    entity the page has never heard of cannot be a distractor for it either.

Two orderings are reported, because the page applies one the report never did:

  plain        rank by score, ties by index — exactly `search_eval.py`
  reservation  the best hit of each kind pulled to the top first, which is the
               site's own rule (index.dc.html:2352-2356) and reorders ranks
               2-4 only. It can push a target out of the top five; it can never
               change rank 1.

  node tools/search_eval_present.js site/dist/data/bundle-core.js > /tmp/present_refs.json
  python3 tools/search_eval_ref.py /tmp/eval_queries.json /tmp/present_refs.json
"""
from __future__ import annotations

import json
import os
import sys
from concurrent.futures import ProcessPoolExecutor

sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parent))

from _paths import connect                                    # noqa: E402

from npdl_elo import search                                   # noqa: E402
from search_eval import LIMIT, hit_score, seq_score, score_entity   # noqa: E402

KINDS = ("debater", "school", "tournament", "judge")
KEEP = 48                       # what the page keeps before it slices to `cap`
WORKERS = int(os.environ.get("WORKERS", "48"))

_E: list = []                   # (fold, [parts], [alias forms], ctx, prom, kind)


def score(q: str, e) -> float:
    """score_entity with the splits hoisted out of the inner loop.

    Arithmetic-identical to tools/search_eval.py:67-93 — asserted against it on
    a sample in main() rather than trusted.
    """
    f, parts, aka, ctx, prom, _k = e
    pos = f.find(q)
    best = hit_score(pos, len(f)) if pos >= 0 else seq_score(q, f)
    for part in parts:
        p = part.find(q)
        v = (hit_score(p, len(part)) if p >= 0 else seq_score(q, part)) - 4.0
        if v > best:
            best = v
    for form in aka:
        p = form.find(q)
        v = (hit_score(p, len(form)) if p >= 0 else seq_score(q, form)) - 6.0
        if v > best:
            best = v
    if best > 0:
        return best + prom
    if ctx and q in ctx:
        return 12.0
    return 0.0


def _chunk(jobs):
    """Rank every candidate for one slice of the queries."""
    out = []
    for qi, q in jobs:
        scored = []
        for i, e in enumerate(_E):
            s = score(q, e)
            if s > 0:
                scored.append((-s, i))
        scored.sort()
        top = [i for _, i in scored[:KEEP]]
        out.append((qi, top))
    return out


def reserve(top: list[int]) -> list[int]:
    """The page's per-kind reservation: best of each kind first, then the rest."""
    out, seen = [], set()
    for i in top:
        k = _E[i][5]
        if k in seen:
            continue
        seen.add(k)
        out.append(i)
    for i in top:
        if len(out) >= KEEP:
            break
        if i not in out:
            out.append(i)
    return out


def main() -> None:
    qfile = sys.argv[1] if len(sys.argv) > 1 else "/tmp/eval_queries.json"
    pfile = sys.argv[2] if len(sys.argv) > 2 else "/tmp/present_refs.json"
    data = json.load(open(qfile))
    present = {k: set(v) for k, v in json.load(open(pfile)).items()}

    conn = connect()
    index = search.build(conn)
    F = {n: i for i, n in enumerate(index["fields"])}
    rows = index["rows"]

    global _E
    _E = []
    where = {}                                  # (kind, ref) -> position in _E
    for r in rows:
        k = r[F["kind"]]
        if k not in KINDS or r[F["ref"]] not in present[k]:
            continue
        f = r[F["fold"]]
        aka = [x for x in r[F["aka"]].split("|") if x] if r[F["aka"]] else []
        where[(k, r[F["ref"]])] = len(_E)
        _E.append((f, f.split(), aka, r[F["ctx"]], r[F["prom"]], k))
    print(f"candidates {len(_E):,}  of {len(rows):,} index rows", file=sys.stderr)

    # The hoisted scorer must be the harness's own arithmetic, not a near-copy.
    for r in rows[:200]:
        if r[F["kind"]] not in KINDS:
            continue
        f = r[F["fold"]]
        aka = [x for x in r[F["aka"]].split("|") if x] if r[F["aka"]] else []
        e = (f, f.split(), aka, r[F["ctx"]], r[F["prom"]], r[F["kind"]])
        for q in ("chen", "katie doran", "doran", "palo alto", "an"):
            assert abs(score(q, e) - score_entity(
                q, f, r[F["aka"]], r[F["ctx"]], r[F["prom"]])) < 1e-9, (q, f)

    qs = [r for r in data["queries"] if r["ref"] in present.get(r["kind"], ())]
    print(f"queries {len(data['queries']):,} -> reachable {len(qs):,}", file=sys.stderr)

    jobs = list(enumerate(r["q"] for r in qs))
    chunks = [jobs[i::WORKERS] for i in range(WORKERS)]
    ranked: dict[int, list[int]] = {}
    with ProcessPoolExecutor(max_workers=WORKERS) as ex:
        for part in ex.map(_chunk, chunks):
            for qi, top in part:
                ranked[qi] = top

    shapes = ["full", "surname", "reversed", "initial", "nickname", "typo",
              "drop", "plain"]
    arms = {}
    for variant in ("plain", "reservation"):
        t = {s: [0, 0, 0.0, 0] for s in shapes}
        tr = {s: [0, 0, 0.0, 0] for s in shapes}
        for qi, r in enumerate(qs):
            top = ranked[qi]
            if variant == "reservation":
                top = reserve(top)
            want = where[(r["kind"], r["ref"])]
            at = top.index(want) if want in top[:LIMIT] else -1
            cells = [t[r["shape"]]] + ([tr[r["shape"]]] if r["resolved"] else [])
            for cell in cells:
                cell[3] += 1
                if at == 0:
                    cell[0] += 1
                if at >= 0:
                    cell[1] += 1
                    cell[2] += 1.0 / (at + 1)
        by = {s: {"n": c[3], "r1": c[0] / c[3], "r5": c[1] / c[3],
                  "mrr": c[2] / c[3]} for s, c in t.items() if c[3]}
        byr = {s: {"n": c[3], "r1": c[0] / c[3], "r5": c[1] / c[3]}
               for s, c in tr.items() if c[3]}
        # Per TARGET KIND as well as per shape. The report pooled five kinds and
        # this pools four: `tools/search_eval_queries.py` cannot sample teams,
        # which were 400 of the report's 2,000 targets and the hardest of them
        # (a team label is two people's names, so its "surname" query is the
        # second person's surname). Any comparison of pooled recall across the
        # two vintages is partly a comparison of that mix.
        k = {}
        for qi, r in enumerate(qs):
            top = ranked[qi]
            if variant == "reservation":
                top = reserve(top)
            want = where[(r["kind"], r["ref"])]
            at = top.index(want) if want in top[:LIMIT] else -1
            cell = k.setdefault(r["kind"], [0, 0, 0])
            cell[2] += 1
            if at == 0:
                cell[0] += 1
            if at >= 0:
                cell[1] += 1
        tot = [sum(t[s][k2] for s in shapes) for k2 in range(4)]
        arms[variant] = {"by_shape": by, "by_shape_resolved": byr,
                         "by_target_kind": {kk: {"n": c[2], "r1": c[0] / c[2],
                                                 "r5": c[1] / c[2]}
                                            for kk, c in k.items()},
                         "overall": {"n": tot[3], "r1": tot[0] / tot[3],
                                     "r5": tot[1] / tot[3], "mrr": tot[2] / tot[3]}}

    json.dump({"what": "search_eval.py's NEW arm on today's corpus, 4 kinds, "
                       "bundle-present refs only",
               "seed": data["seed"], "sample_per_kind": data["sample_per_kind"],
               "limit": LIMIT, "candidates": len(_E),
               "queries": len(qs), "dropped": len(data["queries"]) - len(qs),
               "arms": arms}, sys.stdout, indent=1)


if __name__ == "__main__":
    main()
