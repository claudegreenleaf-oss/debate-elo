"""What the FIRST keystroke after load costs, which no existing bench measures.

search.js builds its index lazily: find() arms a requestIdleCallback(timeout
3000) on the first render's find(''), and if a keystroke arrives before that
callback has run, find() calls ensureIndex() SYNCHRONOUSLY inside the input
handler. reports/search_latency_after.json never sees this because its harness
inherits Site.boot(), which sleeps 2500 ms before typing.

Three arms, because the build is CPU-bound and the box is not a reader's laptop:
unthrottled, 4x and 6x CPU throttling (Chrome DevTools' own mid-tier / low-end
mobile settings).

    ~/pw-venv/bin/python tools/refute_search_cold.py http://localhost:8799/index.html
"""
import json
import statistics
import sys

sys.path.insert(0, "/tmp/debate-elo-verify/tools")
from verify_site import LAUNCH_ARGS, PAL, DLG                 # noqa: E402
from playwright.sync_api import sync_playwright               # noqa: E402

OBS = """
window.__LT = []; window.__EV = [];
try { new PerformanceObserver(l => { for (const e of l.getEntries())
        window.__LT.push([e.startTime, e.duration]); }).observe({entryTypes: ['longtask']}); } catch (e) {}
try { new PerformanceObserver(l => { for (const e of l.getEntries())
        window.__EV.push([e.name, e.startTime, e.processingEnd - e.processingStart, e.duration]); })
      .observe({type: 'event', durationThreshold: 16}); } catch (e) {}
"""

TYPE = """
([q]) => {
  const inp = document.querySelector('[role="dialog"][aria-label="Command palette"] input[role="combobox"]');
  const setter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value').set;
  const built0 = !!(window.NPDLSearch && window.NPDLSearch.stats() && window.NPDLSearch.stats().entities);
  const t0 = performance.now();
  setter.call(inp, q);
  inp.dispatchEvent(new Event('input', {bubbles: true}));
  const sync = performance.now() - t0;
  const st = window.NPDLSearch ? window.NPDLSearch.stats() : null;
  return [built0, sync, st, document.querySelectorAll('#palette-list [role="option"]').length];
}
"""

REPS = 5
QUERIES = ["kowalski", "hernandez", "bellarmine", "okamoto", "sandoval"]


def arm(b, url, rate):
    ctx = b.new_context(viewport={"width": 1512, "height": 1100})
    ctx.add_init_script(OBS)
    rows = []
    for i in range(REPS):
        pg = ctx.new_page()
        if rate:
            cdp = ctx.new_cdp_session(pg)
            cdp.send("Emulation.setCPUThrottlingRate", {"rate": rate})
        pg.goto(url, wait_until="commit", timeout=180000)
        pg.wait_for_selector('tbody tr[tabindex="0"]', timeout=180000)
        # A reader who knows the site opens the palette the moment it paints.
        pg.click(PAL)
        pg.wait_for_selector(DLG, timeout=20000)
        built0, sync, st, n = pg.evaluate(TYPE, [QUERIES[i]])
        lt = pg.evaluate("() => window.__LT.map(x => x[1])")
        ev = pg.evaluate("() => window.__EV")
        # let the idle build finish so its own cost is on the record
        pg.wait_for_timeout(6000)
        st_final = pg.evaluate("() => window.NPDLSearch ? window.NPDLSearch.stats() : null")
        lt_all = pg.evaluate("() => window.__LT.map(x => Math.round(x[1]))")
        rows.append({"query": QUERIES[i], "index_built_before_keystroke": built0,
                     "first_keystroke_sync_ms": round(sync, 1), "options": n,
                     "index_total_ms": round((st_final or {}).get("total_ms", 0), 1),
                     "longest_task_before_ms": round(max(lt, default=0), 1),
                     "longest_task_overall_ms": max(lt_all, default=0),
                     "event_timing": ev})
        pg.close()
    ctx.close()
    return rows


out = {}
with sync_playwright() as p:
    b = p.chromium.launch(args=LAUNCH_ARGS)
    for name, rate in (("unthrottled", None), ("cpu_4x", 4), ("cpu_6x", 6)):
        rows = arm(b, sys.argv[1], rate)
        out[name] = {
            "rows": rows,
            "first_keystroke_sync_median_ms":
                round(statistics.median([r["first_keystroke_sync_ms"] for r in rows]), 1),
            "first_keystroke_sync_max_ms":
                max(r["first_keystroke_sync_ms"] for r in rows),
            "index_total_median_ms":
                round(statistics.median([r["index_total_ms"] for r in rows]), 1),
            "longest_task_overall_max_ms":
                max(r["longest_task_overall_ms"] for r in rows),
            "paid_build_on_keystroke":
                sum(0 if r["index_built_before_keystroke"] else 1 for r in rows),
        }
    b.close()
print(json.dumps(out, indent=1))
