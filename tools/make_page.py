"""Assemble the standalone page: one HTML file, data embedded, no server.

Everything the page is made of is declared in tools/page/manifest.json — the
tab bar, the panel sections, the stylesheet order and the script order. This
script reads that manifest and concatenates; it decides nothing itself.

    python tools/make_page.py data/bundle.json reports/debate-elo.html

To take a feature off the site, set "enabled": false in the manifest. Its tab,
its panel and its stylesheet all disappear together.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent / "page"
MANIFEST = json.loads((HERE / "manifest.json").read_text())
BUNDLE = Path(sys.argv[1])
OUT = Path(sys.argv[2])


def read(rel: str) -> str:
    """Read a file named by the manifest, and say which one if it is missing."""
    p = HERE / rel
    if not p.exists():
        sys.exit(f"make_page: manifest names {rel}, which does not exist")
    return p.read_text()


features = [f for f in MANIFEST["features"] if f.get("enabled", True)]

# ---- stylesheet ---------------------------------------------------------
# foundations -> components -> features -> overrides. A feature may override a
# component because it loads after one; overrides win over everything.
sheets = (list(MANIFEST["foundations"])
          + list(MANIFEST["components"])
          + [c for f in features for c in f.get("css", [])]
          + list(MANIFEST.get("chrome_css", []))
          + list(MANIFEST["overrides"]))
css = "\n".join(f"/* @source {s} */\n{read(s)}" for s in sheets)

# ---- scripts ------------------------------------------------------------
# The tab list and the set of tabs that need a "working" state are properties
# of the manifest, so they are generated here rather than restated in app2.js.
# This goes first: function declarations hoist across the bundle, but a
# top-level const does not exist until its own file has run.
tabs = [[f["key"], f["label"]] for f in features]
heavy = [f["key"] for f in features if f.get("heavy")]
preamble = (f"/* generated from manifest.json */\n"
            f"const TABS = {json.dumps(tabs)};\n"
            f"const HEAVY = new Set({json.dumps(heavy)});\n")
js = preamble + "\n".join(read(s) for s in MANIFEST["scripts"])

# ---- panels -------------------------------------------------------------
# A feature with a "panel" gets that markup; every other one gets an empty
# section its build function fills in on first view.
def panel(f: dict) -> str:
    inner = read(f["panel"]) if f.get("panel") else ""
    on = " on" if f is features[0] else ""
    return (f'<section class="panel{on}" id="p-{f["key"]}">\n{inner}</section>'
            if inner else f'<section class="panel{on}" id="p-{f["key"]}"></section>')


panels = "\n".join(panel(f) for f in features)

# The hosted copy gets a <head> from the publisher, but a file opened directly
# or served by http.server declares nothing — and Chrome then falls back to
# windows-1252, turning every en-dash, ± and · in the page into mojibake.
BODY = """<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>__TITLE__</title>
<style>__CSS__</style>
<div class="wrap">
<header class="top">
  <h1>NPDL <b>Parli</b></h1>
  <div class="tools">
    <label class="sel-lab" for="season">season</label>
    <select id="season" aria-label="season"
      title="changes what every table on the site means"></select>
    <button class="icon" id="shuffle" title="new colour scheme">&#9673; colours</button>
    <button class="icon" id="theme" title="light or dark">&#9681;</button>
    <button class="icon" id="help" title="keyboard shortcuts" aria-label="keyboard shortcuts">?</button>
  </div>
</header>
<nav id="tabs" role="tablist"></nav>

__PANELS__
</div>

<dialog id="dl">
  <div class="dl-head">
    <div><h3 id="dl-title"></h3><div class="counts" id="dl-sub"></div></div>
    <button class="close" onclick="document.getElementById('dl').close()"
      aria-label="close">&times;</button>
  </div>
  <div class="dl-body" id="dl-body"></div>
</dialog>

<script id="bundle" type="application/json">__BUNDLE__</script>
<script>__JS__</script>
"""

data = json.loads(BUNDLE.read_text())
html = (BODY.replace("__TITLE__", MANIFEST["title"])
            .replace("__CSS__", css)
            .replace("__PANELS__", panels)
            .replace("__BUNDLE__", json.dumps(data, separators=(",", ":")))
            .replace("__JS__", js))
OUT.write_text(html, encoding="utf-8")
print(f"wrote {OUT} ({OUT.stat().st_size / 1e6:.1f} MB) — "
      f"{len(features)} features, {len(sheets)} stylesheets")
