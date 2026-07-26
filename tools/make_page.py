"""Assemble the standalone page: one HTML file, data embedded, no server.

Everything lives in tools/page/ as ordinary .css and .js so it can be edited
without picking through a Python string. This script only concatenates them and
inlines the bundle.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent / "page"
BUNDLE = Path(sys.argv[1])
OUT = Path(sys.argv[2])

data = json.loads(BUNDLE.read_text())
css = "\n".join((HERE / f).read_text()
                for f in ("style.css", "page4.css", "page5.css", "page6.css",
                          "page7.css", "page8.css"))
js = "\n".join((HERE / f).read_text()
               for f in ("app.js", "app2.js", "app3.js", "app4.js", "app5.js",
                         "app6.js", "app7.js", "app8.js"))

# The hosted copy gets a <head> from the publisher, but a file opened directly
# or served by http.server declares nothing — and Chrome then falls back to
# windows-1252, turning every en-dash, ± and · in the page into mojibake.
BODY = """<meta charset="utf-8">
<title>NPDL Parliamentary Debate</title>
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

<section class="panel on" id="p-search">
  <div class="hero"><input type="search" id="q" autocomplete="off" spellcheck="false"
    placeholder="search debaters, schools, tournaments, judges&hellip;" aria-label="search"></div>
  <div id="results"></div>
  <div class="legend" id="legend"></div>
</section>

<section class="panel" id="p-debaters"></section>

<section class="panel" id="p-h2h">
  <div class="vs">
    <div class="side gov"><h2>Government</h2><div id="gov-slots"></div></div>
    <div class="vs-mid">versus</div>
    <div class="side opp"><h2>Opposition</h2><div id="opp-slots"></div></div>
  </div>
  <div class="vs-tools" id="vs-tools" hidden>
    <button class="icon" id="vs-swap">&#8646; swap sides</button>
    <button class="icon" id="vs-clear">clear both</button>
  </div>
  <div id="verdict" class="verdict empty"></div>
</section>

<section class="panel" id="p-teams"></section>
<section class="panel" id="p-schools"></section>
<section class="panel" id="p-tournaments"></section>
<section class="panel" id="p-judges"></section>
<section class="panel" id="p-network"></section>
<section class="panel" id="p-circuits"></section>
<section class="panel" id="p-rivalries"></section>
<section class="panel" id="p-eras"></section>
<section class="panel" id="p-methodology"></section>
<section class="panel" id="p-feedback"></section>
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

html = (BODY.replace("__CSS__", css)
            .replace("__BUNDLE__", json.dumps(data, separators=(",", ":")))
            .replace("__JS__", js))
OUT.write_text(html, encoding="utf-8")
print(f"wrote {OUT} ({OUT.stat().st_size / 1e6:.1f} MB)")
