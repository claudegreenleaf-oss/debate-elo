"""Capture what every screen of the liquid-glass site actually renders.

Selectors written by reading a 457 KB generated design document are guesswork.
This drives the built site once and writes down what is really there - the tabs,
the tables and their headers, the stat tiles, the drilldown panels - so that
``verify_site.py`` and the oracle behind it can be written against fact.

    python3 tools/site_probe.py --out reports/site_probe.json

It is a probe, not a check: it asserts nothing. Its output is an artefact to
read and to write assertions from.
"""
from __future__ import annotations

import argparse
import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from playwright.sync_api import sync_playwright     # noqa: E402

# Every section, in the order TABS declares them. Five are in the pill; the rest
# are reachable only through the command palette, which is itself a screen.
TABS = ["search", "debaters", "h2h", "teams", "schools", "tournaments",
        "judges", "network", "circuits", "rivalries", "eras", "methodology",
        "feedback"]

PALETTE_BUTTON = '[aria-label^="open the command palette"]'
PALETTE_DIALOG = '[role="dialog"][aria-label="Command palette"]'
PALETTE_INPUT = f'{PALETTE_DIALOG} input[role="combobox"]'
PALETTE_LIST = "#palette-list"
ROW = 'tbody tr[tabindex="0"]'

# The design's own boot re-fetches index.html and replaces the template, and for
# one frame the raw "{{ x }}" placeholders sit in SVG attributes the browser
# tries to parse. Those errors are structural and expected; anything else is not.
BOOT_NOISE = ("{{", "Expected number", "Expected length",
              "Expected moveto path command", "cannot be parsed")

STRUCT = r"""
() => {
  const txt = e => (e.textContent || '').replace(/\s+/g, ' ').trim();
  const out = {};
  const sel = document.querySelector('[data-tab][aria-selected="true"]');
  out.selected_tab = sel ? sel.getAttribute('data-tab') : null;
  out.headings = [...document.querySelectorAll('h1,h2,h3')].map(txt).slice(0, 25);

  out.tables = [...document.querySelectorAll('table')].map(t => ({
    head: [...t.querySelectorAll('thead th')].map(txt),
    nrows: t.querySelectorAll('tbody tr').length,
    clickable: t.querySelectorAll('tbody tr[tabindex="0"]').length,
    sample: [...t.querySelectorAll('tbody tr')].slice(0, 4)
      .map(tr => [...tr.querySelectorAll('td,th')].map(txt)),
  }));

  // Stat tiles: a big number over a label, however the design marks them up.
  out.figures = [];
  for (const el of document.querySelectorAll('div,section,li,dl')) {
    if (el.children.length < 1 || el.children.length > 4) continue;
    const t = txt(el);
    if (t.length > 90 || !/^[−–—+]?[£$]?[\d.,]+\s*[%×x]?\b/.test(t)) continue;
    if ([...el.querySelectorAll('table,tbody')].length) continue;
    out.figures.push(t);
  }
  out.figures = [...new Set(out.figures)].slice(0, 60);

  const body = document.body.innerText;
  out.suspicious = [...new Set(
    (body.match(/\b(NaN|undefined|Infinity|\[object [A-Za-z]+\]|\{\{)/g) || []))];
  out.chars = body.length;
  out.svgs = document.querySelectorAll('svg').length;
  out.canvases = document.querySelectorAll('canvas').length;
  return out;
}
"""


def real_errors(errors: list[str]) -> list[str]:
    return [e for e in errors if not any(n in e for n in BOOT_NOISE)]


class Probe:
    def __init__(self, page):
        self.page = page

    def open_palette(self) -> bool:
        if self.page.query_selector(PALETTE_DIALOG):
            return True
        btn = self.page.query_selector(PALETTE_BUTTON)
        if not btn:
            return False
        btn.click()
        try:
            self.page.wait_for_selector(PALETTE_DIALOG, timeout=5000)
        except Exception:
            return False
        return True

    def close_palette(self) -> None:
        if self.page.query_selector(PALETTE_DIALOG):
            self.page.keyboard.press("Escape")
            self.page.wait_for_timeout(350)

    def goto_tab(self, tab: str) -> str:
        """Return how the tab was reached: 'pill', 'palette' or 'unreachable'."""
        pill = self.page.query_selector(f'[data-tab="{tab}"]')
        if pill:
            pill.click()
            self.page.wait_for_timeout(900)
            return "pill"
        if not self.open_palette():
            return "unreachable"
        self.page.fill(PALETTE_INPUT, tab)
        self.page.wait_for_timeout(600)
        opt = self.page.query_selector(f'{PALETTE_LIST} [role="option"]')
        if not opt:
            self.close_palette()
            return "unreachable"
        opt.click()
        self.page.wait_for_timeout(900)
        self.close_palette()
        return "palette"

    def drilldown(self) -> dict:
        """Open the first clickable row on the current screen and describe it."""
        row = self.page.query_selector(ROW)
        if not row:
            return {"opened": False, "why": "no clickable row"}
        label = row.inner_text().replace("\n", " ")[:90]
        row.click()
        self.page.wait_for_timeout(1400)
        info = self.page.evaluate(STRUCT)
        info["opened"] = True
        info["from_row"] = label
        self.page.keyboard.press("Escape")
        self.page.wait_for_timeout(500)
        return info


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://localhost:8731/index.html")
    ap.add_argument("--out", default="reports/site_probe.json")
    ap.add_argument("--shots", default="", help="directory for screenshots")
    args = ap.parse_args()

    result: dict = {"url": args.url, "tabs": {}}
    shots = pathlib.Path(args.shots) if args.shots else None
    if shots:
        shots.mkdir(parents=True, exist_ok=True)

    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 1512, "height": 1100})
        errors: list[str] = []
        page.on("console",
                lambda m: errors.append(f"{m.type}: {m.text}")
                if m.type == "error" else None)
        page.on("pageerror", lambda e: errors.append(f"pageerror: {e}"))

        page.goto(args.url, wait_until="load", timeout=180000)
        page.wait_for_selector("[data-tab]", timeout=180000)
        page.wait_for_timeout(3000)
        result["boot_errors_all"] = len(errors)
        result["boot_errors_real"] = real_errors(errors)
        result["pill"] = page.eval_on_selector_all(
            "[data-tab]", "e => e.map(x => x.getAttribute('data-tab'))")

        probe = Probe(page)
        for tab in TABS:
            errors.clear()
            how = probe.goto_tab(tab)
            entry = {"reached_by": how}
            if how != "unreachable":
                entry["struct"] = page.evaluate(STRUCT)
                entry["errors"] = real_errors(errors)
                if shots:
                    page.screenshot(path=str(shots / f"{tab}.png"), full_page=False)
                errors.clear()
                entry["drilldown"] = probe.drilldown()
                entry["drilldown_errors"] = real_errors(errors)
                if shots and entry["drilldown"].get("opened"):
                    page.screenshot(path=str(shots / f"{tab}-drilldown.png"))
            result["tabs"][tab] = entry

        browser.close()

    out = pathlib.Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(result, indent=1))
    print(f"wrote {out}")
    for tab, e in result["tabs"].items():
        s = e.get("struct") or {}
        print(f"  {tab:14} {e['reached_by']:11} tables={len(s.get('tables', []))}"
              f" figures={len(s.get('figures', []))}"
              f" errors={len(e.get('errors', []))}"
              f" suspicious={s.get('suspicious')}"
              f" drilldown={'yes' if (e.get('drilldown') or {}).get('opened') else 'NO'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
