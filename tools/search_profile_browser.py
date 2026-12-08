"""Where the palette's 178 ms actually goes, with the new matcher in place.

Three numbers the end-to-end harness cannot separate, all taken inside the
booted page:

  floor       a one-character query returns from find() before it does any
              work at all, so what it costs is the palette's own
              input -> render -> paint plus the harness's two-rAF wait. It is
              the only part of the 178 ms a matcher could ever compete for.
  build       NPDLSearch's one-off index build, which is what the idle
              callback has to fit into.
  per query   find() timed directly, memo flushed between reps, which is the
              part this job actually changed.

    ~/pw-venv/bin/python tools/search_profile_browser.py http://localhost:8799/index.html
"""
import json
import statistics
import sys

sys.path.insert(0, "/tmp/debate-elo-verify/tools")
from verify_site import Site, LAUNCH_ARGS, PAL, DLG          # noqa: E402
from playwright.sync_api import sync_playwright              # noqa: E402

TIMER = """
([q]) => {
  const inp = document.querySelector('[role="dialog"][aria-label="Command palette"] input[role="combobox"]');
  const setter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value').set;
  const t0 = performance.now();
  setter.call(inp, q);
  inp.dispatchEvent(new Event('input', {bubbles: true}));
  return new Promise(res => requestAnimationFrame(() => requestAnimationFrame(() => {
    const n = document.querySelectorAll('#palette-list [role="option"]').length;
    res([performance.now() - t0, n]);
  })));
}
"""

# The index has to be built to be timed, and the page builds it on an idle
# callback, so this asks for the stats it recorded while doing so.
STATS = """
() => new Promise(res => {
  const S = window.NPDLSearch;
  let tries = 0;
  const poll = () => {
    if (S.stats()) return res(S.stats());
    if (++tries > 120) return res(null);        // the idle build never fired
    setTimeout(poll, 50);
  };
  poll();
})
"""

QUERIES = ["sharon", "menlo", "chen", "li", "smith", "an", "cypress",
           "doran katie", "katie doran", "alex", "berkeley", "nueva"]

PERQ = """
([qs]) => {
  const S = window.NPDLSearch, out = {};
  const get = () => window.__T;
  for (const q of qs) {
    const s = [];
    for (let r = 0; r < 9; r++) {
      S.flush();
      const a = performance.now();
      const hits = S.find(q, 48, get);
      s.push(performance.now() - a);
      if (r === 8) out['_n_' + q] = hits.length;
    }
    s.sort((x, y) => x - y);
    out[q] = [s[4], s[8]];
  }
  return out;
}
"""

with sync_playwright() as p:
    b = p.chromium.launch(args=LAUNCH_ARGS)
    pg = b.new_page(viewport={"width": 1512, "height": 1100})
    site = Site(pg)
    site.boot(sys.argv[1])
    pg.click(PAL)
    pg.wait_for_selector(DLG, timeout=8000)

    out = {}
    # The floor: "z" scans nothing and renders nothing.
    for q in ("z", "a"):
        s = []
        for _ in range(5):
            pg.evaluate(TIMER, [""])
            pg.wait_for_timeout(120)
            ms, n = pg.evaluate(TIMER, [q])
            s.append(ms)
            pg.wait_for_timeout(120)
        out["floor_" + q] = {"median_ms": round(statistics.median(s), 1),
                             "max_ms": round(max(s), 1), "options": n}

    # The index is built by the idle callback the first render armed, so by now
    # it exists and the shim is holding the page's own row objects; `get` below
    # is never reached.
    out["index"] = pg.evaluate(STATS)
    per = pg.evaluate(PERQ, [QUERIES])
    rows = {q: {"median_ms": round(per[q][0], 2), "max_ms": round(per[q][1], 2),
                "rows": per["_n_" + q]} for q in QUERIES}
    out["per_query"] = rows
    meds = sorted(r["median_ms"] for r in rows.values())
    out["per_query_summary"] = {
        "median_of_medians_ms": meds[len(meds) // 2],
        "worst_ms": max(r["max_ms"] for r in rows.values())}
    b.close()

print(json.dumps(out, indent=1))
