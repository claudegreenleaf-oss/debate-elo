"""Does the new search index actually find things the old one missed?

The experiment holds the ALGORITHM fixed and varies only the DATA, because that is
the claim being tested: the page's matcher is fine and its inputs were not. One
scorer, faithful to the page's (substring, then subsequence, plus a prominence
bonus), is run twice - once over the old inputs (raw lowercased name, flat per-kind
bonus, school as the only context) and once over the new ones (folded name, alias
forms, richer context, measured prominence).

Queries are generated from the corpus itself, in the shapes people actually type:

  full        the name as recorded
  surname     surname alone - by far the commonest real query
  reversed    "surname forename"
  typo        one character substituted
  drop        one character deleted
  plain       diacritics and punctuation stripped, as an ASCII keyboard produces
  nickname    a short form swapped in ("alexander" -> "alex")
  initial     "a georgatos"

Reported as recall@1 and recall@5 - did the intended entity come back first, and did
it come back at all in the top five - plus mean reciprocal rank.

Run: python3 tools/search_eval.py
"""
from __future__ import annotations

import json
import os
import random
import unicodedata
from concurrent.futures import ProcessPoolExecutor

from _paths import REPORTS, connect

from npdl_elo import search

SEED = 20260730
LIMIT = 5
SAMPLE = int(os.environ.get('SAMPLE', '400'))   # entities per kind
WORKERS = int(os.environ.get('WORKERS', '8'))


# --- the scorer, kept deliberately close to the page's ----------------------

def hit_score(pos: int, length: int) -> float:
    """Contiguous substring hit: earlier and in a shorter string is better."""
    return 100.0 - pos * 4.0 - length * 0.15


def seq_score(q: str, s: str) -> float:
    """Subsequence match: every query character present in order, gaps penalised."""
    i = 0
    gaps = 0
    last = -1
    for ch in q:
        j = s.find(ch, i)
        if j < 0:
            return 0.0
        if last >= 0 and j > last + 1:
            gaps += 1
        last = j
        i = j + 1
    return max(1.0, 40.0 - gaps * 3.0 - len(s) * 0.1)


def score_entity(q: str, name: str, aka: str, ctx: str, prom: float) -> float:
    """Best of: the whole name, each name part, the alias forms, then context."""
    best = 0.0
    pos = name.find(q)
    best = hit_score(pos, len(name)) if pos >= 0 else seq_score(q, name)
    for part in name.split():
        p = part.find(q)
        v = (hit_score(p, len(part)) if p >= 0 else seq_score(q, part)) - 4.0
        best = max(best, v)
    if aka:
        for form in aka.split("|"):
            if not form:
                continue
            p = form.find(q)
            v = (hit_score(p, len(form)) if p >= 0 else seq_score(q, form)) - 6.0
            best = max(best, v)
    if best > 0:
        return best + prom
    if ctx and q in ctx:
        # Context ("Palo Alto" as a debater's school, a partner's name, a season)
        # is a refinement, not a way to be the answer. It deliberately does NOT
        # collect the kind bonus: with it, debaters whose school is Palo Alto scored
        # 322 on the query "palo alto" while the SCHOOL scored 186, because the
        # debater kind bonus is 300 and the school's is 80. A high-bonus kind must
        # not be able to hijack a query aimed at a low-bonus one.
        return 12.0
    return 0.0


# --- query generation -------------------------------------------------------

def strip_plain(s: str) -> str:
    """Normalise a query exactly as the index normalises a name.

    This MUST be the index's own folder. A hand-rolled near-copy here stripped "&"
    without collapsing the whitespace it left behind, so every team query arrived as
    "adeena ahmadzai  srinidhi sukumar" with a double space and matched nothing -
    scoring the harness's own bug as an index regression.
    """
    return search.fold(search.short(s))


def make_queries(label: str, rng: random.Random) -> dict[str, str]:
    """The query shapes a person would actually type for this entity."""
    base = strip_plain(label.split(" (")[0])
    parts = [p for p in base.split() if p]
    out: dict[str, str] = {}
    if not parts:
        return out
    out["full"] = base
    if len(parts) > 1:
        out["surname"] = parts[-1]
        out["reversed"] = f"{parts[-1]} {parts[0]}"
        out["initial"] = f"{parts[0][0]} {parts[-1]}"
        nick = search.NICKNAMES.get(parts[0])
        if nick:
            out["nickname"] = " ".join([nick[0]] + parts[1:])
        elif parts[0] in search._REVERSE:
            out["nickname"] = " ".join(
                [sorted(search._REVERSE[parts[0]])[0]] + parts[1:])
    # A typo and a dropped character, on the longest token.
    tok = max(parts, key=len)
    if len(tok) >= 4:
        i = rng.randrange(1, len(tok) - 1)
        sub = "abcdefghijklmnopqrstuvwxyz"[(ord(tok[i]) - 97 + 7) % 26]
        out["typo"] = base.replace(tok, tok[:i] + sub + tok[i + 1:], 1)
        out["drop"] = base.replace(tok, tok[:i] + tok[i + 1:], 1)
    # The raw label as typed on an ASCII keyboard, only interesting when the
    # recorded form is not already ASCII.
    raw = label.split(" (")[0]
    if any(ord(c) > 126 for c in raw):
        out["plain"] = base
    return out


_OLD: list = []
_NEW: list = []


_RESOLVED: set = set()


def _run_chunk(jobs):
    """Score one slice of the targets against both input variants."""
    shapes = ["full", "surname", "reversed", "initial", "nickname", "typo",
              "drop", "plain"]
    out = {v: {s: [0, 0, 0.0, 0] for s in shapes} for v in ("old", "new")}
    out_r = {v: {s: [0, 0, 0.0, 0] for s in shapes} for v in ("old", "new")}
    for target, label, seed in jobs:
        rng = random.Random(seed)
        for shape, q in make_queries(label, rng).items():
            if len(q) < 2:
                continue
            for variant, data in (("old", _OLD), ("new", _NEW)):
                scored = []
                for i, (name, aka, ctx, prom) in enumerate(data):
                    sc = score_entity(q, name, aka, ctx, prom)
                    if sc > 0:
                        scored.append((sc, i))
                scored.sort(key=lambda x: -x[0])
                top = [i for _, i in scored[:LIMIT]]
                buckets = [out[variant][shape]]
                if target in _RESOLVED:
                    buckets.append(out_r[variant][shape])
                for cell in buckets:
                    cell[3] += 1
                    if top and top[0] == target:
                        cell[0] += 1
                    if target in top:
                        cell[1] += 1
                        cell[2] += 1.0 / (top.index(target) + 1)
    return out, out_r


def main() -> None:
    conn = connect()
    index = search.build(conn)
    st = search.stats(index)
    print(f"index: {st['entities']:,} entities {st['by_kind']}")
    print(f"       {st['with_aliases']:,} carry alias forms\n")

    rows = index["rows"]
    F = {n: i for i, n in enumerate(index["fields"])}

    # NEW inputs: folded name, aliases, context, measured prominence.
    new = [(r[F["fold"]], r[F["aka"]], r[F["ctx"]], r[F["prom"]]) for r in rows]
    # OLD inputs: the page's previous behaviour - lowercase only (NO folding), no
    # aliases, school-only context for debaters, flat per-kind bonus.
    flat = {"debater": 300, "team": 120, "school": 80, "tournament": 40, "judge": 0}
    # The page adds its bonus DIRECTLY to the string score, so both variants must
    # too - scaling it here would measure a ranking neither side ships.
    old = [(r[F["label"]].split(" (")[0].lower(), "", "", flat[r[F["kind"]]])
           for r in rows]

    rng = random.Random(SEED)
    # Sample per kind so judges (the biggest class) do not swamp the result.
    by_kind: dict[str, list[int]] = {}
    for i, r in enumerate(rows):
        by_kind.setdefault(r[F["kind"]], []).append(i)
    targets: list[int] = []
    for kind, idxs in by_kind.items():
        rng.shuffle(idxs)
        targets += idxs[:SAMPLE]

    shapes = ["full", "surname", "reversed", "initial", "nickname", "typo",
              "drop", "plain"]
    tally = {v: {s: [0, 0, 0.0, 0] for s in shapes} for v in ("old", "new")}
    tally_r = {v: {s: [0, 0, 0.0, 0] for s in shapes} for v in ("old", "new")}

    # Brute force over 34,116 entities per query is ~3e9 comparisons in total, so
    # the targets are split across processes. The index is rebuilt per worker rather
    # than pickled, which is cheaper than shipping it.
    global _OLD, _NEW
    _OLD, _NEW = old, new
    global _RESOLVED
    jobs = [(t, rows[t][F["label"]], SEED + t) for t in targets]
    # Unresolved debaters ("Feldman", "Jain") are a surname and nothing else, so
    # their "full name" query is a surname shared with dozens of people and
    # recall@1 against one specific such row is close to a coin flip for ANY
    # engine. They are reported separately rather than allowed to dominate.
    resolved = {t for t in targets
                if len(search.fold(search.short(rows[t][F["label"]])).split()) > 1}
    print(f"targets: {len(targets):,}  of which resolved (>1 name token): "
          f"{len(resolved):,}\n")
    # Set before the pool forks, so every worker inherits it.
    globals()["_RESOLVED"] = resolved
    chunks = [jobs[i::WORKERS] for i in range(WORKERS)]
    with ProcessPoolExecutor(max_workers=WORKERS) as ex:
        for part, part_r in ex.map(_run_chunk, chunks):
            for variant in ("old", "new"):
                for shape, cell in part[variant].items():
                    for k in range(4):
                        tally[variant][shape][k] += cell[k]
                for shape, cell in part_r[variant].items():
                    for k in range(4):
                        tally_r[variant][shape][k] += cell[k]

    print(f"{'query shape':<12}{'n':>7}"
          f"{'recall@1 old':>14}{'new':>8}{'recall@5 old':>14}{'new':>8}"
          f"{'MRR old':>10}{'new':>8}")
    print("-" * 89)
    summary = {}
    for shape in shapes:
        o, n = tally["old"][shape], tally["new"][shape]
        if not n[3]:
            continue
        r1o, r1n = o[0] / o[3], n[0] / n[3]
        r5o, r5n = o[1] / o[3], n[1] / n[3]
        mo, mn = o[2] / o[3], n[2] / n[3]
        summary[shape] = {"n": n[3], "r1_old": r1o, "r1_new": r1n,
                          "r5_old": r5o, "r5_new": r5n, "mrr_old": mo, "mrr_new": mn}
        arrow = "  <-- worse" if r1n < r1o - 1e-9 else ""
        print(f"{shape:<12}{n[3]:>7,}{r1o*100:>13.1f}%{r1n*100:>7.1f}%"
              f"{r5o*100:>13.1f}%{r5n*100:>7.1f}%{mo:>10.3f}{mn:>8.3f}{arrow}")

    tot = {v: [sum(tally[v][s][k] for s in shapes) for k in range(4)]
           for v in ("old", "new")}
    print("-" * 89)
    print(f"{'ALL':<12}{tot['new'][3]:>7,}"
          f"{tot['old'][0]/tot['old'][3]*100:>13.1f}%{tot['new'][0]/tot['new'][3]*100:>7.1f}%"
          f"{tot['old'][1]/tot['old'][3]*100:>13.1f}%{tot['new'][1]/tot['new'][3]*100:>7.1f}%"
          f"{tot['old'][2]/tot['old'][3]:>10.3f}{tot['new'][2]/tot['new'][3]:>8.3f}")

    print(f"\nRESOLVED NAMES ONLY (both a forename and a surname recorded)")
    print(f"{'query shape':<12}{'n':>7}"
          f"{'recall@1 old':>14}{'new':>8}{'recall@5 old':>14}{'new':>8}")
    print("-" * 63)
    summary_r = {}
    for shape in shapes:
        o, n = tally_r["old"][shape], tally_r["new"][shape]
        if not n[3]:
            continue
        summary_r[shape] = {"n": n[3], "r1_old": o[0] / o[3], "r1_new": n[0] / n[3],
                            "r5_old": o[1] / o[3], "r5_new": n[1] / n[3]}
        arrow = "  <-- worse" if n[0] / n[3] < o[0] / o[3] - 1e-9 else ""
        print(f"{shape:<12}{n[3]:>7,}{o[0]/o[3]*100:>13.1f}%{n[0]/n[3]*100:>7.1f}%"
              f"{o[1]/o[3]*100:>13.1f}%{n[1]/n[3]*100:>7.1f}%{arrow}")
    tr = {v: [sum(tally_r[v][s][k] for s in shapes) for k in range(4)]
          for v in ("old", "new")}
    print("-" * 63)
    print(f"{'ALL':<12}{tr['new'][3]:>7,}"
          f"{tr['old'][0]/tr['old'][3]*100:>13.1f}%{tr['new'][0]/tr['new'][3]*100:>7.1f}%"
          f"{tr['old'][1]/tr['old'][3]*100:>13.1f}%{tr['new'][1]/tr['new'][3]*100:>7.1f}%")

    REPORTS.mkdir(exist_ok=True)
    dest = REPORTS / "search_eval.json"
    json.dump({"seed": SEED, "sample_per_kind": SAMPLE, "limit": LIMIT,
               "index_stats": st, "by_shape": summary, "by_shape_resolved": summary_r,
               "overall": {"r1_old": tot["old"][0] / tot["old"][3],
                           "r1_new": tot["new"][0] / tot["new"][3],
                           "r5_old": tot["old"][1] / tot["old"][3],
                           "r5_new": tot["new"][1] / tot["new"][3]}},
              open(dest, "w"), indent=1)
    print(f"\nwrote {dest}")


if __name__ == "__main__":
    main()
