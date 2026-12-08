"""Does the new matcher cost anything before the page is usable?

The index is ~290 ms of work and the whole point of building it on an idle
callback is that a reader never waits for it. Two things to prove rather than
assert: that the first painted table row arrives no later than it did before,
and that at that moment the index genuinely is not built yet.

Measured both ways in one process — search.js served, then aborted — so the
only difference between the arms is the file.

    ~/pw-venv/bin/python tools/search_boot_cost.py http://localhost:8799/index.html
"""
import json
import statistics
import sys

sys.path.insert(0, "/tmp/debate-elo-verify/tools")
from verify_site import LAUNCH_ARGS                           # noqa: E402
from playwright.sync_api import sync_playwright               # noqa: E402

REPS = 5


def boot_ms(pg, url):
    pg.goto("about:blank")
    t = pg.evaluate("() => performance.now()")
    pg.goto(url, wait_until="commit", timeout=180000)
    pg.wait_for_selector('tbody tr[tabindex="0"]', timeout=180000)
    # The index must not exist yet at the first painted row.
    built = pg.evaluate("() => !!(window.NPDLSearch && window.NPDLSearch.stats())")
    return pg.evaluate("() => performance.now()"), built


out = {}
with sync_playwright() as p:
    b = p.chromium.launch(args=LAUNCH_ARGS)
    for arm in ("with search.js", "without search.js"):
        pg = b.new_page(viewport={"width": 1512, "height": 1100})
        if arm.startswith("without"):
            pg.route("**/search.js", lambda route: route.abort())
        s, built = [], []
        for _ in range(REPS):
            ms, was = boot_ms(pg, sys.argv[1])
            s.append(ms); built.append(was)
        out[arm] = {"first_row_ms_median": round(statistics.median(s), 1),
                    "first_row_ms_max": round(max(s), 1),
                    "index_built_at_first_row": any(built)}
        pg.close()
    b.close()
print(json.dumps(out, indent=1))
