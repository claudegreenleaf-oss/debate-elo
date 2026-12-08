"""Emit tools/search_eval.py's query set, so the JS port can be scored on it.

The harness in tools/search_eval.py is Python end to end: it generates queries
with `random.Random(SEED + target_index)` and scores them with its own Python
scorer. A JS port cannot reproduce the Mersenne Twister, and re-rolling the
queries would break the pairing that makes a 0.6-point difference readable at
all. So the queries are generated HERE, by importing that harness, and written
out for `tools/search_eval_js.js` to score.

Two departures from search_eval.py, both forced and both stated in the output:

  * TARGETS ARE SAMPLED FROM THE FOUR KINDS THE SITE HAS. find()'s contract is
    Debater / School / Tournament / Judge (index.dc.html:2324-2327) and the
    palette renders anything else as a judge row, so teams and rounds are not
    in the page's index and cannot be targets in a comparison of what ships.
  * `flat` in search_eval.py:195 has no "round" key, so that harness raises
    KeyError on today's index. Rounds are excluded here rather than given a
    zero, which is the same choice made about not indexing them at all.

Absolute recall is therefore NOT comparable to reports/search_eval.json, which
ran on the scoped 12,388-debater corpus with teams included. Only same-run
deltas mean anything.

    python3 tools/search_eval_queries.py > /tmp/eval_queries.json
"""
from __future__ import annotations

import json
import random
import sys

sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parent))

from _paths import connect                                   # noqa: E402

from npdl_elo import search                                  # noqa: E402
from search_eval import SEED, SAMPLE, make_queries           # noqa: E402

KINDS = ("debater", "school", "tournament", "judge")


def main() -> None:
    conn = connect()
    index = search.build(conn)
    F = {n: i for i, n in enumerate(index["fields"])}
    rows = index["rows"]

    rng = random.Random(SEED)
    by_kind: dict[str, list[int]] = {}
    for i, r in enumerate(rows):
        by_kind.setdefault(r[F["kind"]], []).append(i)

    out = []
    resolved = 0
    for kind in by_kind:
        idxs = by_kind[kind]
        rng.shuffle(idxs)                    # same call order as search_eval.py
        if kind not in KINDS:
            continue
        for t in idxs[:SAMPLE]:
            label = rows[t][F["label"]]
            is_res = len(search.fold(search.short(label)).split()) > 1
            resolved += is_res
            for shape, q in make_queries(label, random.Random(SEED + t)).items():
                if len(q) < 2:
                    continue
                out.append({"kind": kind, "ref": rows[t][F["ref"]], "label": label,
                            "shape": shape, "q": q, "resolved": is_res})

    counts: dict[str, int] = {}
    for r in out:
        counts[r["shape"]] = counts.get(r["shape"], 0) + 1
    json.dump({"seed": SEED, "sample_per_kind": SAMPLE, "kinds": list(KINDS),
               "by_kind": {k: len(v) for k, v in by_kind.items()},
               "by_shape": counts, "queries": out}, sys.stdout)


if __name__ == "__main__":
    main()
