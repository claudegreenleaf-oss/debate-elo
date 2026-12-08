"""Adversarial re-measurement of the palette search latency claim.

The claim under test: the rewired palette is "fast" at median 179.4 ms / worst
275.5 ms end-to-end (reports/search_latency_after.json), produced by a harness
that (a) sets the whole query string in one shot, (b) types the same query five
times in a row, and (c) boots with a 2500 ms settle before the first keystroke.

Each of those is a way to look fast and feel slow, so this measures:

  decomp   how much of the ~179 ms is the synchronous handler and how much is
           the two-rAF paint wait the harness adds
  novel    the same end-to-end protocol with every query used EXACTLY ONCE
  memo     the same query five times, per-rep, to price the MEMO cache
  typed    real keystrokes through the keyboard, one character at a time, with
           Event Timing (the INP definition: keydown -> next paint) and Long
           Tasks observed
  wide     do wide queries still fill the list
  old      the same novel set with window.NPDLSearch removed, i.e. the scan the
           claim replaced

Run on the box:
    ~/pw-venv/bin/python tools/refute_search_perf.py http://localhost:8799/index.html
"""
import json
import statistics
import sys

sys.path.insert(0, "/tmp/debate-elo-verify/tools")
from verify_site import Site, LAUNCH_ARGS, PAL, DLG          # noqa: E402
from playwright.sync_api import sync_playwright              # noqa: E402

SECTIONS = set(sys.argv[2].split(",")) if len(sys.argv) > 2 else {
    "decomp", "novel", "memo", "typed", "wide", "old"}

# ---------------------------------------------------------------- observers

INSTALL = """
() => {
  window.__LT = []; window.__EV = []; window.__ERR = [];
  try {
    new PerformanceObserver(l => { for (const e of l.getEntries())
      window.__LT.push([e.startTime, e.duration]); }).observe({entryTypes: ['longtask']});
  } catch (e) { window.__ERR.push('longtask: ' + e); }
  try {
    new PerformanceObserver(l => { for (const e of l.getEntries())
      window.__EV.push([e.name, e.startTime, e.processingStart - e.startTime,
                        e.processingEnd - e.processingStart, e.duration]); })
      .observe({type: 'event', durationThreshold: 16});
  } catch (e) { window.__ERR.push('event: ' + e); }
  return window.__ERR;
}
"""

RESET_OBS = "() => { window.__LT = []; window.__EV = []; }"
READ_OBS = "() => [window.__LT, window.__EV, window.__ERR]"

# Set the value and dispatch, exactly as the claimed harness does, but time the
# SYNCHRONOUS return separately from the two-rAF wait.
DECOMP = """
([q]) => {
  const inp = document.querySelector('[role="dialog"][aria-label="Command palette"] input[role="combobox"]');
  const setter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value').set;
  const t0 = performance.now();
  setter.call(inp, q);
  inp.dispatchEvent(new Event('input', {bubbles: true}));
  const tSync = performance.now() - t0;
  return new Promise(res => requestAnimationFrame(() => {
    const t1 = performance.now() - t0;
    requestAnimationFrame(() => {
      const n = document.querySelectorAll('#palette-list [role="option"]').length;
      res([tSync, t1, performance.now() - t0, n]);
    });
  }));
}
"""

# Queries sampled from the live index, so they are real and none of them has
# ever been typed into this page before.
SAMPLE = """
([n, seed]) => {
  const E = window.NPDLSearch.entries;
  let s = seed, out = [];
  const rnd = () => (s = (s * 1103515245 + 12345) & 0x7fffffff) / 0x7fffffff;
  const kinds = {Debater: [], School: [], Tournament: [], Judge: []};
  for (let i = 0; i < E.length; i++) kinds[E[i].k].push(i);
  for (const k of Object.keys(kinds)) {
    const a = kinds[k];
    for (let j = 0; j < n; j++) {
      const e = E[a[Math.floor(rnd() * a.length)]];
      const parts = e.f.split(' ').filter(x => x.length > 2);
      if (!parts.length) { j--; continue; }
      const shape = Math.floor(rnd() * 4);
      let q;
      if (shape === 0) q = parts[parts.length - 1];
      else if (shape === 1) q = parts.slice(0, 2).join(' ');
      else if (shape === 2) q = parts.slice().reverse().slice(0, 2).join(' ');
      else q = e.f.slice(0, 5);
      q = q.trim();
      if (q.length < 2 || out.indexOf(q) >= 0) { j--; continue; }
      out.push(q);
    }
  }
  return out;
}
"""

ADVERSARIAL = ["aeiou", "eratsn", "aaaa", "zqxjkv", "jonh smtih", "katherin",
               "sanfrancisco university high school", "mmmm", "e a", "o'c",
               "berkeley berkeley berkeley", "aeiousnrtl"]

WIDE = ["a", "e", "s", "an", "li", "ma", "be", "jo", "ch", "sa", "el", "ar"]


def q(page, script, arg=None):
    return page.evaluate(script, arg) if arg is not None else page.evaluate(script)


def stat(xs):
    xs = sorted(xs)
    if not xs:
        return {}
    return {"n": len(xs), "median": round(statistics.median(xs), 1),
            "p90": round(xs[min(len(xs) - 1, int(0.9 * len(xs)))], 1),
            "max": round(xs[-1], 1)}


out = {}
with sync_playwright() as p:
    b = p.chromium.launch(args=LAUNCH_ARGS)
    pg = b.new_page(viewport={"width": 1512, "height": 1100})
    site = Site(pg)
    site.boot(sys.argv[1])
    # Optional CPU throttle, applied AFTER boot so only the queries pay it: a
    # reader's laptop is not a 128-core box, and DevTools' own presets are 4x
    # (mid-tier) and 6x (low-end).
    if len(sys.argv) > 3 and sys.argv[3] != "0":
        pg.context.new_cdp_session(pg).send(
            "Emulation.setCPUThrottlingRate", {"rate": float(sys.argv[3])})
        out["cpu_throttle"] = float(sys.argv[3])
    pg.evaluate(INSTALL)
    pg.click(PAL)
    pg.wait_for_selector(DLG, timeout=8000)
    pg.wait_for_timeout(500)

    novel = pg.evaluate(SAMPLE, [10, 20260803]) + ADVERSARIAL
    out["novel_queries"] = novel

    # ---- decomposition: where the 179 ms lives -------------------------------
    if "decomp" in SECTIONS:
        rows = []
        for qq in novel[:24]:
            pg.evaluate(DECOMP, [""])
            pg.wait_for_timeout(100)
            rows.append([qq] + pg.evaluate(DECOMP, [qq]))
            pg.wait_for_timeout(100)
        out["decomp"] = {
            "rows": [[r[0], round(r[1], 1), round(r[2], 1), round(r[3], 1), r[4]]
                     for r in rows],
            "sync_ms": stat([r[1] for r in rows]),
            "first_raf_ms": stat([r[2] for r in rows]),
            "two_raf_ms": stat([r[3] for r in rows]),
        }
        # The pure-overhead control: a one-character query returns from find()
        # before any matching, so whatever it costs is not the search.
        ctl = []
        for _ in range(9):
            pg.evaluate(DECOMP, [""])
            pg.wait_for_timeout(100)
            ctl.append(pg.evaluate(DECOMP, ["z"]))
            pg.wait_for_timeout(100)
        out["decomp"]["one_char_control"] = {
            "sync_ms": stat([c[0] for c in ctl]),
            "two_raf_ms": stat([c[2] for c in ctl]),
            "options": ctl[-1][3]}

    # ---- novel: the claimed protocol, every query used exactly once ----------
    if "novel" in SECTIONS:
        rows = []
        for qq in novel:
            pg.evaluate(DECOMP, [""])
            pg.wait_for_timeout(120)
            r = pg.evaluate(DECOMP, [qq])
            rows.append([qq, r[0], r[2], r[3]])
            pg.wait_for_timeout(120)
        out["novel"] = {"end_to_end_ms": stat([r[2] for r in rows]),
                        "sync_ms": stat([r[1] for r in rows]),
                        "zero_result_queries": [r[0] for r in rows if r[3] == 0],
                        "rows": [[r[0], round(r[1], 1), round(r[2], 1), r[3]] for r in rows]}

    # ---- memo: what the five-reps-per-query protocol actually measures -------
    if "memo" in SECTIONS:
        per_rep = {}
        for qq in novel[:8]:
            reps = []
            for _ in range(5):
                pg.evaluate(DECOMP, [""])
                pg.wait_for_timeout(120)
                reps.append(pg.evaluate(DECOMP, [qq]))
                pg.wait_for_timeout(120)
            per_rep[qq] = [[round(r[0], 2), round(r[2], 1)] for r in reps]
        # and the same thing measured on find() itself, memo hot vs flushed
        MEMOJS = """
        ([qs]) => {
          const S = window.NPDLSearch, get = () => null, out = {};
          for (const q of qs) {
            S.flush();
            let a = performance.now(); S.find(q, 28, get); const cold = performance.now() - a;
            a = performance.now(); S.find(q, 28, get); const warm = performance.now() - a;
            out[q] = [cold, warm];
          }
          return out;
        }"""
        hits = pg.evaluate(MEMOJS, [novel[:16]])
        out["memo"] = {
            "end_to_end_per_rep": per_rep,
            "find_cold_vs_warm_ms": {k: [round(v[0], 3), round(v[1], 3)]
                                     for k, v in hits.items()},
            "cold_median": round(statistics.median([v[0] for v in hits.values()]), 3),
            "warm_median": round(statistics.median([v[1] for v in hits.values()]), 3)}

    # ---- typed: real keystrokes, Event Timing, Long Tasks -------------------
    if "typed" in SECTIONS:
        typed = {}
        for qq in ["berkeley", "katie doran", "alexander georgatos", "menlo-atherton",
                   "sharon", "jonh smtih"]:
            pg.evaluate(DECOMP, [""])
            pg.wait_for_timeout(400)
            pg.evaluate(RESET_OBS)
            pg.click(f'{DLG} input[role="combobox"]')
            pg.keyboard.type(qq, delay=140)
            pg.wait_for_timeout(700)
            lt, ev, err = pg.evaluate(READ_OBS)
            typed[qq] = {
                "keystrokes": len(qq),
                "event_entries": [[e[0], round(e[2], 1), round(e[3], 1), round(e[4], 1)]
                                  for e in ev],
                "worst_event_ms": round(max([e[4] for e in ev], default=0), 1),
                "long_tasks_ms": sorted([round(x[1], 1) for x in lt], reverse=True)[:6],
            }
            # per-prefix synchronous cost: what a person's intermediate queries cost
            pre = []
            for i in range(2, len(qq) + 1):
                pg.evaluate(DECOMP, [""])
                pg.wait_for_timeout(80)
                r = pg.evaluate(DECOMP, [qq[:i]])
                pre.append([qq[:i], round(r[0], 1), round(r[2], 1), r[3]])
                pg.wait_for_timeout(80)
            typed[qq]["prefixes"] = pre
            typed[qq]["prefix_sync_ms"] = stat([x[1] for x in pre])
            typed[qq]["prefix_e2e_ms"] = stat([x[2] for x in pre])
        out["typed"] = typed

    # ---- wide: did it get fast by returning less ----------------------------
    if "wide" in SECTIONS:
        rows = []
        for qq in WIDE:
            pg.evaluate(DECOMP, [""])
            pg.wait_for_timeout(120)
            r = pg.evaluate(DECOMP, [qq])
            rows.append([qq, round(r[0], 1), round(r[2], 1), r[3]])
            pg.wait_for_timeout(120)
        out["wide_new"] = rows

    # ---- old: the scan this replaced, same queries, same page --------------
    if "old" in SECTIONS:
        pg.evaluate("() => { window.__S = window.NPDLSearch; window.NPDLSearch = null; }")
        rows = []
        for qq in novel:
            pg.evaluate(DECOMP, [""])
            pg.wait_for_timeout(120)
            r = pg.evaluate(DECOMP, [qq])
            rows.append([qq, r[0], r[2], r[3]])
            pg.wait_for_timeout(120)
        out["old_scan_novel"] = {"end_to_end_ms": stat([r[2] for r in rows]),
                                 "sync_ms": stat([r[1] for r in rows]),
                                 "rows": [[r[0], round(r[1], 1), round(r[2], 1), r[3]]
                                          for r in rows]}
        wide = []
        for qq in WIDE:
            pg.evaluate(DECOMP, [""])
            pg.wait_for_timeout(120)
            r = pg.evaluate(DECOMP, [qq])
            wide.append([qq, round(r[0], 1), round(r[2], 1), r[3]])
            pg.wait_for_timeout(120)
        out["wide_old"] = wide
        pg.evaluate("() => { window.NPDLSearch = window.__S; }")

    out["console_errors"] = site.errors[:10]
    b.close()

print(json.dumps(out, indent=1))
