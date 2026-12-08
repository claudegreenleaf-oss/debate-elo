"""Recall of the palette's search, measured inside the booted page.

Everything else that scores this engine scores a copy of it: `search_eval.py`
scores the Python original, `search_eval_js.js` scores `site/search.js` under
node with the bundle `require`d. This runs the query set through the matcher the
browser actually loaded, over the tables the app itself handed it, with the
index the page built on its own idle callback — so what is measured is what a
reader gets.

The query set is `tools/search_eval_queries.py`'s, which is `search_eval.py`'s
own generator (seed 20260730, 400 entities per kind, the eight shapes) narrowed
to the four kinds `find()` has a contract for. Targets the shipped bundle has no
row for are dropped and counted, because neither the page nor the control can
return them.

Three arms:

  shipped    TIER_SUB=2000 / TIER_CTX=1000 — what the site serves.
  flat       tiers off, which is the configuration `reports/search_eval.json`
             measured. This is the arm to compare against the report and
             against `tools/search_eval_ref.py`; the tiers are new (HANDOFF §3)
             and would otherwise be scored as if they were the port.
  dom        a subsample typed into the real command palette, one keystroke
             event at a time, to check the rendered order is find()'s order.
             The palette prepends its own Section rows and caps at 30, so the
             comparison is over the entity rows only.

    ~/pw-venv/bin/python tools/search_eval_live.py http://localhost:8799/index.html \
        /tmp/eval_queries.json /tmp/present_refs.json > /tmp/search_eval_live.json
"""
import json
import re
import sys

sys.path.insert(0, "/tmp/debate-elo-verify/tools")
from verify_site import Site, LAUNCH_ARGS, PAL, DLG, real_errors   # noqa: E402
from playwright.sync_api import sync_playwright                   # noqa: E402

LIMIT = 5
BATCH = 400
SHAPES = ["full", "surname", "reversed", "initial", "nickname", "typo",
          "drop", "plain"]

# The index is built on requestIdleCallback, armed by the first render's own
# find(''), so it exists shortly after boot and never on the boot path.
STATS = """
() => new Promise(res => {
  const S = window.NPDLSearch;
  if (!S) return res(null);
  let tries = 0;
  const poll = () => {
    if (S.stats()) return res(S.stats());
    if (++tries > 200) return res(null);
    setTimeout(poll, 50);
  };
  poll();
})
"""

# `get` is never reached: the idle build already stored the page's own tables,
# and calling find() with a getter that returns null proves it.
RUN = """
([qs]) => {
  const S = window.NPDLSearch;
  const REF = { Debater: o => o.person_id, School: o => o.school,
                Tournament: o => o.tourn_id, Judge: o => o.judge_id };
  const out = [];
  for (let n = 0; n < qs.length; n++) {
    const q = qs[n][0], kind = qs[n][1], ref = qs[n][2];
    const got = S.find(q, 5, () => null);
    let at = -1;
    for (let i = 0; i < got.length && i < 5; i++) {
      if (got[i][1] === kind && REF[kind](got[i][2]) === ref) { at = i; break; }
    }
    out.push([at, got.length ? got[0][0] : '', got.length ? got[0][1] : '']);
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

# find()'s own answer for the same query, in the palette's own terms: the kind
# string and the raw name; the label the row prints is short(name), and that
# has to be index.dc.html:2218's short() and not NPDLSearch's — the two differ
# on a name with an embedded parenthetical ("Dhruv (Nachiket) Kerai (Menlo)"),
# which otherwise reads as a reordering when it is a labelling difference.
FIND_ROWS = """
([q]) => window.NPDLSearch.find(q, 28, () => null).map(h => {
  const o = h[2], k = h[1];
  return [k, k === 'School' ? o.school : o.name];
})
"""
SUFFIX = re.compile(r"\s*\((?:[^()]|\([^()]*\))*\)\s*$")   # index.dc.html:2218


def tally(rows, ats):
    t = {s: [0, 0, 0.0, 0] for s in SHAPES}
    tr = {s: [0, 0, 0.0, 0] for s in SHAPES}
    for r, at in zip(rows, ats):
        for cell in [t[r["shape"]]] + ([tr[r["shape"]]] if r["resolved"] else []):
            cell[3] += 1
            if at == 0:
                cell[0] += 1
            if at >= 0:
                cell[1] += 1
                cell[2] += 1.0 / (at + 1)
    by = {s: {"n": c[3], "r1": c[0] / c[3], "r5": c[1] / c[3], "mrr": c[2] / c[3]}
          for s, c in t.items() if c[3]}
    byr = {s: {"n": c[3], "r1": c[0] / c[3], "r5": c[1] / c[3]}
           for s, c in tr.items() if c[3]}
    tot = [sum(t[s][k] for s in SHAPES) for k in range(4)]
    return {"by_shape": by, "by_shape_resolved": byr,
            "overall": {"n": tot[3], "r1": tot[0] / tot[3], "r5": tot[1] / tot[3],
                        "mrr": tot[2] / tot[3]}}


def main() -> None:
    url = sys.argv[1]
    data = json.load(open(sys.argv[2]))
    present = {k: set(v) for k, v in json.load(open(sys.argv[3])).items()}
    rows = [r for r in data["queries"] if r["ref"] in present.get(r["kind"], ())]
    KIND = {"debater": "Debater", "school": "School",
            "tournament": "Tournament", "judge": "Judge"}
    jobs = [[r["q"], KIND[r["kind"]], r["ref"]] for r in rows]

    out = {"url": url, "seed": data["seed"],
           "sample_per_kind": data["sample_per_kind"], "limit": LIMIT,
           "queries": len(rows), "dropped": len(data["queries"]) - len(rows)}

    with sync_playwright() as p:
        b = p.chromium.launch(args=LAUNCH_ARGS)
        pg = b.new_page(viewport={"width": 1512, "height": 1100})
        site = Site(pg)
        site.boot(url)
        st = pg.evaluate(STATS)
        if not st:
            raise SystemExit("NPDLSearch never built its index")
        out["index"] = st

        arms = {}
        top1 = {}
        for name, tiers in (("shipped", (2000, 1000)), ("flat", (0, 0))):
            pg.evaluate("([a,b]) => window.NPDLSearch.tiers(a,b)", list(tiers))
            got = []
            for i in range(0, len(jobs), BATCH):
                got += pg.evaluate(RUN, [jobs[i:i + BATCH]])
                print(f"{name} {i + BATCH}/{len(jobs)}", file=sys.stderr)
            arms[name] = tally(rows, [g[0] for g in got])
            top1[name] = [g[1] for g in got]
        pg.evaluate("() => window.NPDLSearch.tiers(2000, 1000)")
        out["arms"] = arms

        # --- HANDOFF §3: an exact full name must not lose to a prominent partial.
        # For a `full` query the query string IS the target's folded short name,
        # so rank 1 has to be an entity whose folded name is exactly that.
        fold_of = pg.evaluate(
            "([ls]) => ls.map(l => window.NPDLSearch.fold(window.NPDLSearch.short(l)))",
            [[r["label"].split(" (")[0] for r in rows]])
        exact = {"n": 0, "violations": 0, "examples": []}
        for r, f, t1 in zip(rows, fold_of, top1["shipped"]):
            if r["shape"] != "full" or f != r["q"]:
                continue
            exact["n"] += 1
            if t1 != r["q"]:
                exact["violations"] += 1
                if len(exact["examples"]) < 12:
                    exact["examples"].append({"q": r["q"], "rank1_fold": t1})
        out["exact_name_rank1"] = exact

        # --- the palette itself: rendered order must be find()'s order.
        pg.click(PAL)
        pg.wait_for_selector(DLG, timeout=8000)
        inp = f'{DLG} input[role="combobox"]'
        step = max(1, len(rows) // 120)
        sample = rows[::step][:120]
        dom = {"n": 0, "same_order": 0, "mismatches": [], "sections_seen": 0}
        for r in sample:
            pg.evaluate(TYPE, [inp, r["q"]])
            pg.wait_for_timeout(260)
            rendered = pg.evaluate(ROWS)
            dom["sections_seen"] += sum(1 for k, _ in rendered if k == "Section")
            ents = [x for x in rendered if x[0] != "Section"]
            want = [[k, lbl if k == "School" else SUFFIX.sub("", lbl)]
                    for k, lbl in pg.evaluate(FIND_ROWS, [r["q"]])][:len(ents)]
            dom["n"] += 1
            if ents == want:
                dom["same_order"] += 1
            elif len(dom["mismatches"]) < 6:
                dom["mismatches"].append({"q": r["q"], "dom": ents[:6],
                                          "find": want[:6]})
        out["dom_agreement"] = dom

        # --- the three regressions the constants exist to prevent, in the DOM.
        checks = {}
        pg.evaluate(TYPE, [inp, "palo alto"])
        pg.wait_for_timeout(320)
        rendered = [x for x in pg.evaluate(ROWS) if x[0] != "Section"]
        sch = next((i for i, x in enumerate(rendered) if x[0] == "School"), -1)
        deb = next((i for i, x in enumerate(rendered) if x[0] == "Debater"), -1)
        checks["palo_alto"] = {"top6": rendered[:6], "school_at": sch,
                               "first_debater_at": deb,
                               "school_first": sch >= 0 and (deb < 0 or sch < deb),
                               "school_label": rendered[sch][1] if sch >= 0 else None}

        for q, want in (("nathan o'connor", "Nathan O´Connor"),
                        ("o'connor", "Nathan O´Connor"),
                        ("nathan oconnor", "Nathan O´Connor")):
            pg.evaluate(TYPE, [inp, q])
            pg.wait_for_timeout(320)
            rendered = [x for x in pg.evaluate(ROWS) if x[0] != "Section"]
            at = next((i for i, x in enumerate(rendered) if x[1] == want), -1)
            checks["acute_apostrophe:" + q] = {"rank": at, "top4": rendered[:4]}

        for q, want in (("katie doran", "Katie Doran"), ("doran katie", "Katie Doran"),
                        ("menlo", "Menlo"),
                        ("mlk", "James Logan Martin Luther King Jr Invitational")):
            pg.evaluate(TYPE, [inp, q])
            pg.wait_for_timeout(320)
            rendered = [x for x in pg.evaluate(ROWS) if x[0] != "Section"]
            checks["named:" + q] = {"top4": rendered[:4],
                                    "rank": next((i for i, x in enumerate(rendered)
                                                  if x[1] == want), -1)}
        out["checks"] = checks
        out["console"] = real_errors(list(getattr(site, "errors", [])))
        b.close()

    json.dump(out, sys.stdout, indent=1)


if __name__ == "__main__":
    main()
