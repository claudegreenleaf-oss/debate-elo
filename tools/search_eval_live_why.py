"""The three things the headline live numbers do not explain, measured in-page.

  1. `typo` and part of `reversed` are the phonetic fallback, not the measured
     engine. `site/search.js` runs `misspelt()` only when the measured scorer
     returned nothing at all, so the two are separable exactly: a rank-1 row
     whose own `bestScore` is 0 was not matched by the measured scorer, and a
     flat 12.0 on top of that is the context tier rather than the phonetic one.
     (A score threshold does NOT separate them: misspelt() adds `PROM * 0.001`,
     which reaches 1.21 on a debater.)
  2. The 67 `full`-shape queries whose rank 1 is not the exact name. HANDOFF §3
     ties two different constants to this: the kind prior in `BASE` (288 across
     kinds) and the `SPAN = 12` prominence tiebreaker. A cross-kind loss is the
     first; a same-kind loss where the winner's STRING score is lower is the
     second, and only the second is evidence about SPAN.
  3. The palette's rendered order against find()'s order, with the label
     comparison fixed — the site's own short() strips a nested parenthetical
     ("Sai Balaji (St. Mary's (CA))") and NPDLSearch.short()'s regex does not,
     which is a labelling difference in the harness and not a reordering.

    ~/pw-venv/bin/python tools/search_eval_live_why.py http://localhost:8799/index.html \
        /tmp/eval_queries.json /tmp/present_refs.json > /tmp/live_why.json
"""
import json
import re
import sys

sys.path.insert(0, "/tmp/debate-elo-verify/tools")
from verify_site import Site, LAUNCH_ARGS, PAL, DLG               # noqa: E402
from playwright.sync_api import sync_playwright                   # noqa: E402

BATCH = 400

READY = """
() => new Promise(res => {
  const S = window.NPDLSearch;
  let n = 0;
  const poll = () => S.stats() ? res(S.stats()) : (++n > 200 ? res(null) : setTimeout(poll, 50));
  poll();
})
"""

# One pass over the entries to locate every target by (kind, ref), so a query's
# intended entity can be scored even when it never reaches the top five.
MAPS = """
() => {
  const S = window.NPDLSearch, E = S.entries, m = {};
  const REF = { Debater: o => o.person_id, School: o => o.school,
                Tournament: o => o.tourn_id, Judge: o => o.judge_id };
  for (let i = 0; i < E.length; i++) m[E[i].k + '\\u0000' + REF[E[i].k](E[i].o)] = i;
  return m;
}
"""

# raw() is searchAll: the ranked (index, score) list before the per-kind
# reservation and before the [f, k, o] shim, which is what a score question
# wants.
WHY = """
([qs, want]) => {
  const S = window.NPDLSearch, E = S.entries, out = [];
  for (let n = 0; n < qs.length; n++) {
    const q = qs[n], r = S.raw(q, 48);
    const t = want[n];
    const top = r.length ? r[0] : null;
    out.push({
      q: q,
      top_s: top ? top.s : 0,
      top_k: top ? E[top.i].k : '',
      top_f: top ? E[top.i].f : '',
      top_str: top ? S.scoreOf(top.i, q) : 0,
      at: r.findIndex(x => x.i === t),
      tgt_k: t >= 0 ? E[t].k : '',
      tgt_f: t >= 0 ? E[t].f : '',
      tgt_str: t >= 0 ? S.scoreOf(t, q) : 0
    });
  }
  return out;
}
"""

TYPE = """
([sel, q]) => {
  const inp = document.querySelector(sel);
  const setter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value').set;
  setter.call(inp, q);
  inp.dispatchEvent(new Event('input', {bubbles: true}));
  return true;
}
"""
ROWS = """
() => Array.from(document.querySelectorAll('#palette-list [role="option"]')).map(
  e => [((e.querySelector(':scope > span') || {}).textContent || '').trim(),
        ((e.querySelector('b') || {}).textContent || '').trim()])
"""
FIND_ROWS = """
([q]) => window.NPDLSearch.find(q, 28, () => null).map(h => {
  const o = h[2], k = h[1];
  return [k, k === 'School' ? o.school : o.name];
})
"""

# index.dc.html:2218 verbatim. A greedy `\(.*\)$` is NOT the same function: it
# eats an embedded parenthetical too ("Dhruv (Nachiket) Kerai (Menlo)" ->
# "Dhruv"), which shows up as a rendering mismatch that is entirely the
# harness's.
SUFFIX = re.compile(r"\s*\((?:[^()]|\([^()]*\))*\)\s*$")


def main() -> None:
    url = sys.argv[1]
    data = json.load(open(sys.argv[2]))
    present = {k: set(v) for k, v in json.load(open(sys.argv[3])).items()}
    rows = [r for r in data["queries"] if r["ref"] in present.get(r["kind"], ())]
    KIND = {"debater": "Debater", "school": "School",
            "tournament": "Tournament", "judge": "Judge"}
    out = {}

    with sync_playwright() as p:
        b = p.chromium.launch(args=LAUNCH_ARGS)
        pg = b.new_page(viewport={"width": 1512, "height": 1100})
        site = Site(pg)
        site.boot(url)
        if not pg.evaluate(READY):
            raise SystemExit("index never built")
        where = pg.evaluate(MAPS)
        pg.evaluate("() => window.NPDLSearch.tiers(0, 0)")   # scores, unshifted

        def probe(sel):
            got = []
            for i in range(0, len(sel), BATCH):
                part = sel[i:i + BATCH]
                got += pg.evaluate(WHY, [[r["q"] for r in part],
                                         [where.get(KIND[r["kind"]] + "\0" + str(r["ref"]),
                                                    where.get(KIND[r["kind"]] + "\0" + str(r["ref"]), -1))
                                          for r in part]])
            return got

        # --- 1. how much of each shape is the phonetic fallback -------------
        phon = {}
        for shape in ("reversed", "typo", "full", "surname", "initial", "drop",
                      "nickname"):
            sel = [r for r in rows if r["shape"] == shape]
            got = probe(sel)
            # At rank 1 the top row IS the target, so top_str is the target's
            # own string score: > 0 means the measured scorer matched it.
            top = [g for g in got if g["at"] == 0]
            ph = sum(1 for g in top if g["top_str"] <= 0 and g["top_s"] != 12.0)
            cx = sum(1 for g in top if g["top_str"] <= 0 and g["top_s"] == 12.0)
            # misspelt() runs only when the measured scorer returned NOTHING, so
            # a query whose whole list is phonetic is one the control scores
            # zero on, at rank 1 and at rank 5 alike.
            only = [g for g in got if g["top_str"] <= 0 and g["top_s"] != 12.0
                    and g["top_s"] != 0]
            n5 = sum(1 for g in got if 0 <= g["at"] < 5)
            ph5 = sum(1 for g in only if 0 <= g["at"] < 5)
            phon[shape] = {"n": len(sel), "r1_flat": len(top) / len(sel),
                           "r1_from_phonetic": ph / len(sel),
                           "r1_from_context": cx / len(sel),
                           "r1_measured_only": (len(top) - ph - cx) / len(sel),
                           "phonetic_only_queries": len(only) / len(sel),
                           "r5_raw": n5 / len(sel),
                           "r5_from_phonetic": ph5 / len(sel),
                           "r5_measured_only": (n5 - ph5) / len(sel)}

        out["phonetic_share"] = phon

        # --- 2. the full-name queries whose rank 1 is not the exact name ----
        sel = [r for r in rows if r["shape"] == "full"]
        folds = pg.evaluate(
            "([ls]) => ls.map(l => window.NPDLSearch.fold(window.NPDLSearch.short(l)))",
            [[r["label"].split(" (")[0] for r in sel]])
        pg.evaluate("() => window.NPDLSearch.tiers(2000, 1000)")   # as shipped
        got = probe(sel)
        cross, same_prom, same_str, ex = 0, 0, 0, []
        flips = []
        n = 0
        for r, f, g in zip(sel, folds, got):
            if f != r["q"] or g["top_f"] == r["q"]:
                continue
            n += 1
            kind = KIND[r["kind"]]
            if g["top_k"] != kind:
                cross += 1
                bucket = "cross-kind"
            elif g["top_str"] < g["tgt_str"] - 1e-9:
                same_prom += 1
                bucket = "same-kind, worse string score"
                flips.append({"q": r["q"], "rank1": g["top_f"],
                              "string_deficit": round(g["tgt_str"] - g["top_str"], 2),
                              "target_rank": g["at"]})
            else:
                same_str += 1
                bucket = "same-kind, better-or-equal string score"
            if len(ex) < 14:
                ex.append({"q": r["q"], "target_kind": kind, "why": bucket,
                           "rank1": [g["top_k"], g["top_f"], round(g["top_str"], 2),
                                     round(g["top_s"], 2)],
                           "target": [round(g["tgt_str"], 2), g["at"]]})
        out["exact_name_rank1"] = {
            "full_queries_with_exact_fold": sum(1 for r, f in zip(sel, folds)
                                                if f == r["q"]),
            "rank1_not_the_exact_name": n,
            "cross_kind_BASE": cross,
            "same_kind_prominence_flip": same_prom,
            "same_kind_string_score_won": same_str,
            "prominence_flips": flips,
            "worst_string_deficit_flipped": max([f["string_deficit"] for f in flips],
                                                default=0.0), "examples": ex}

        # --- 3. the palette's own order, labels compared the site's way -----
        pg.click(PAL)
        pg.wait_for_selector(DLG, timeout=8000)
        inp = f'{DLG} input[role="combobox"]'
        step = max(1, len(rows) // 120)
        dom = {"n": 0, "same_order": 0, "mismatches": []}
        for r in rows[::step][:120]:
            pg.evaluate(TYPE, [inp, r["q"]])
            pg.wait_for_timeout(260)
            rendered = [x for x in pg.evaluate(ROWS) if x[0] != "Section"]
            want = [[k, SUFFIX.sub("", lbl) if k != "School" else lbl]
                    for k, lbl in pg.evaluate(FIND_ROWS, [r["q"]])][:len(rendered)]
            dom["n"] += 1
            if rendered == want:
                dom["same_order"] += 1
            elif len(dom["mismatches"]) < 6:
                first = next((i for i in range(max(len(rendered), len(want)))
                              if rendered[i:i + 1] != want[i:i + 1]), -1)
                dom["mismatches"].append(
                    {"q": r["q"], "n_dom": len(rendered), "n_find": len(want),
                     "first_diff_at": first,
                     "dom": rendered[max(0, first - 1):first + 2],
                     "find": want[max(0, first - 1):first + 2]})
        out["dom_agreement"] = dom
        b.close()

    json.dump(out, sys.stdout, indent=1)


if __name__ == "__main__":
    main()
