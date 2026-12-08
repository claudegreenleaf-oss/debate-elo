"""Every caller of find() still works after it was made to delegate.

find() has five call sites and they do not all want the same thing: the palette
branches on the kind string and falls through to Judge, the head-to-head and
six-degrees pickers filter on `h[1]==='Debater'` and then read the row object's
own fields, and the header search maps the kind to a panel. The row object has
to be the very one tbl() handed over, because tbl() decorates debaters with the
rank band the panel prints (index.dc.html:2244-2257) and a re-expanded copy
would lose it silently.

So this drives the real page: type into each surface, open what comes back, and
check the panel is the entity that was asked for.

    ~/pw-venv/bin/python tools/verify_search_wiring.py http://localhost:8799/index.html
"""
import json
import re
import sys

sys.path.insert(0, "/tmp/debate-elo-verify/tools")
from verify_site import (Site, LAUNCH_ARGS, PAL, DLG, PANEL,   # noqa: E402
                         MARKER, real_errors)
from playwright.sync_api import sync_playwright                # noqa: E402

TYPE = """
([sel, q]) => {
  const inp = document.querySelector(sel);
  const setter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value').set;
  setter.call(inp, q);
  inp.dispatchEvent(new Event('input', {bubbles: true}));
  return true;
}
"""

fails = []
out = {}


def check(name, cond, detail=""):
    out[name] = "ok" if cond else f"FAIL {detail}"
    if not cond:
        fails.append(f"{name}: {detail}")


NO_SEARCH = "--no-search" in sys.argv     # 404 search.js: find() must fall back

with sync_playwright() as p:
    b = p.chromium.launch(args=LAUNCH_ARGS)
    pg = b.new_page(viewport={"width": 1512, "height": 1100})
    if NO_SEARCH:
        pg.route("**/search.js", lambda route: route.abort())
    site = Site(pg)
    site.boot(sys.argv[1])
    check("delegate", pg.evaluate("() => !!window.NPDLSearch") != NO_SEARCH,
          "search.js presence does not match the run mode")
    errors = list(getattr(site, "errors", []))

    # ---- the palette (results(), index.dc.html:4953) ----
    pg.click(PAL)
    pg.wait_for_selector(DLG, timeout=8000)
    inp = f'{DLG} input[role="combobox"]'

    # The fallback scan can only do the query it always could — "Katie Doran" —
    # so the four that job 2 is about are asked only of the delegate.
    WANT = (("katie doran", "Katie Doran"),) if NO_SEARCH else (
        ("doran katie", "Katie Doran"), ("kate doran", "Katie Doran"),
        ("acuna", "Kayla Acu"), ("mlk", "Martin Luther King"))
    for q, want in WANT:
        pg.evaluate(TYPE, [inp, q])
        pg.wait_for_timeout(350)
        rows = pg.eval_on_selector_all(
            '#palette-list [role="option"]',
            "els => els.map(e => (e.querySelector('b')||{}).textContent || '')")
        check(f"palette:{q}", any(want in r for r in rows[:6]),
              f"top6={rows[:6]}")

    # Opening a result has to reach the right panel, which proves the row object
    # is the page's own and not a copy.
    pg.evaluate(TYPE, [inp, "katie doran" if NO_SEARCH else "doran katie"])
    pg.wait_for_timeout(350)
    pg.click('#palette-list [role="option"]')
    pg.wait_for_selector(PANEL, timeout=8000)
    aria = pg.get_attribute(PANEL, "aria-label") or ""
    body = pg.inner_text(PANEL)
    check("panel:aria", "Katie Doran" in aria, aria)
    check("panel:kind", bool(re.search(MARKER["debater"], body)), body[:120])
    # The rank band is tbl()'s decoration; the panel prints "#a of b" only if
    # the object it was handed still carries band_top/band_foot.
    check("panel:band", bool(re.search(r"#[\d,]+\s+of\s+[\d,]+", body)), body[:200])
    pg.keyboard.press("Escape")
    pg.wait_for_timeout(400)

    # A school query must answer with the school, which is what the per-kind
    # reservation and the context tier are for.
    pg.click(PAL)
    pg.wait_for_selector(DLG, timeout=8000)
    pg.evaluate(TYPE, [inp, "menlo"])
    pg.wait_for_timeout(350)
    kinds = pg.eval_on_selector_all(
        '#palette-list [role="option"]',
        "els => els.map(e => [(e.querySelector(':scope > span')||{}).textContent||'',"
        "                     (e.querySelector('b')||{}).textContent||''])")
    check("palette:menlo-school",
          any(k[0].strip().lower() == "school" and k[1].strip() == "Menlo"
              for k in kinds[:4]), f"top4={kinds[:4]}")
    out["menlo_top6"] = kinds[:6]
    pg.keyboard.press("Escape")
    pg.wait_for_timeout(400)

    # ---- the head-to-head picker (hits(), index.dc.html:5231) ----
    # Called four to six times per render with two queries, and the arrow keys
    # index into a list obtained by a separate call, so the memo is a
    # correctness requirement here rather than an optimisation.
    site.tab("h2h")
    gov = '[aria-label="add a government debater"]'
    pg.wait_for_selector(gov, timeout=8000)
    pg.evaluate(TYPE, [gov, "katie doran" if NO_SEARCH else "doran katie"])
    pg.wait_for_timeout(450)
    hits = pg.eval_on_selector_all('#gov-hits *', "els => els.map(e => e.textContent)")
    check("h2h:picker", any("Katie Doran" in (h or "") for h in hits),
          str(hits)[:200])
    # Enter commits list[sel] from a SEPARATE find() call; if the two disagreed
    # it would add the wrong person.
    pg.focus(gov)
    pg.keyboard.press("Enter")
    pg.wait_for_timeout(400)
    check("h2h:enter", "Katie Doran" in pg.inner_text("body"), "enter added nobody")

    # ---- the header search (searchResults, index.dc.html:5774) ----
    site.tab("search")
    hdr = 'input[aria-label="search"]'
    if pg.query_selector(hdr):
        pg.evaluate(TYPE, [hdr, "katie doran"])
        pg.wait_for_timeout(450)
        check("header:search", "Katie Doran" in pg.inner_text("body"), "no row")
    else:
        out["header:search"] = "skipped — no search screen"

    errors += list(getattr(site, "errors", []))
    b.close()

# Pre-existing and not ours: the nav's view-transition names collide when a tab
# changes. It reproduces identically under --no-search, with search.js aborted
# and find() on its original body, so it is nothing this job touched.
PRE_EXISTING = "duplicate view-transition-name"
mine = [e for e in real_errors(errors) if PRE_EXISTING not in e]
out["console_pre_existing"] = sum(PRE_EXISTING in e for e in errors)
check("console", not mine, str(mine)[:400])
print(json.dumps(out, indent=1))
print("\nFAILURES:" if fails else "\nall checks passed")
for f in fails:
    print("  " + f)
sys.exit(1 if fails else 0)
