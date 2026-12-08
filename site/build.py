"""Assemble the liquid-glass site into a static, self-contained directory.

The design ships as a Claude Design document: `src/index.dc.html` carries the
template and the app in one file, and `src/support.js` is the dc-runtime that
parses and mounts it. Neither is edited here — the design is the design. This
script only does the three things that turn a design document into a hostable
site:

  1. pins React to a vendored copy instead of unpkg, through the runtime's own
     `window.__resources` override, so the page has no third-party origin;
  2. points the data scripts at `data/`, which `build_data.js` regenerates from
     `data/bundle.json`;
  3. gives the page a real <title> and description, which the mock had no need of;
  4. loads `search.js`, the matcher the design's find() delegates to;
  5. paints a skeleton before the data arrives, and loads the data async from
     <head> rather than as parser-blocking scripts in the helmet (see BOOT_HTML).

    python site/build.py                 # rebuild dist/ (data included)
    python site/build.py --shell-only    # leave dist/data alone
    python site/build.py --bundle data/ld/bundle.json --dist site/dist-ld

Output is `site/dist/` by default, which is gitignored and entirely
reproducible. `--bundle` and `--dist` are how a non-parli format gets built
without touching parli's own dist directory - see npdl_elo/cli.py `cmd_site`.
"""
from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
SRC = HERE / "src"
DIST = HERE / "dist"
REPO = HERE.parent
BUNDLE = REPO / "data" / "bundle.json"

TITLE = "NPDL Parli — Debate Elo"
# Derived from the bundle rather than written down. The literal it replaces said
# "12,388 debaters, 399 tournaments, 52,651 rated rounds" - the scoped vintage
# the design was drawn against - and was never re-derived, so the sentence a
# search result or a link preview showed described an archive the site had not
# served for months.
def describe(bundle: dict) -> str:
    n = len(bundle["debaters"]["rows"])
    t = len(bundle["tournaments"]["rows"])
    m = (bundle.get("counts") or {}).get("matches") or 0
    return (f"Elo ratings for every NPDL parliamentary debater: {n:,} debaters, "
            f"{t:,} tournaments, {m:,} rated rounds.")

# The two CDN URLs support.js pins, mapped to the vendored copies. Both files
# are verified against the runtime's own SRI hashes by `vendor_react`, so the
# swap is byte-identical to what the CDN would have served.
REACT = {
    "https://unpkg.com/react@18.3.1/umd/react.production.min.js":
        ("./vendor/react.production.min.js",
         "sha384-DGyLxAyjq0f9SPpVevD6IgztCFlnMF6oW/XQGmfe+IsZ8TqEiDrcHkMLKI6fiB/Z"),
    "https://unpkg.com/react-dom@18.3.1/umd/react-dom.production.min.js":
        ("./vendor/react-dom.production.min.js",
         "sha384-gTGxhz21lVGYNMcdJOyq01Edg0jhn/c22nsx0kyqP0TxaV5WVdsSH1fSDUf5YJj1"),
}

DATA_FILES = ["bundle-core.js", "bundle-history.js", "bundle-agg.js",
              "bundle-riv.js", "bundle-circ.js"]
# Built alongside the rest but NOT wired into index.html: fetched on demand by
# the section that needs them (tournament panel, judges, speaker awards,
# motion archive, middle-school list, NPDL points, schedule planner). They
# only have to exist in dist/data.
LAZY_DATA_FILES = [
    "bundle-results.js",
    "bundle-judges.js",
    "bundle-speaks-awards.js",
    "bundle-motions.js",
    "bundle-ms.js",
    "bundle-points.js",
    "bundle-planner.js",
    "bundle-topics.js",
]

# What paints before any data arrives. The design's own not-ready state is a
# line reading "reading the bundle", but the design cannot render until React,
# the runtime and the template have all parsed, and the data used to be parser
# blocking scripts ahead of all of that: a phone on slow 4G looked at a white
# page for twenty seconds. This is plain HTML and CSS at the top of <body>, so it
# is the first paint. The app removes it through window.__boot once it is ready
# (see componentDidMount in index.dc.html); a data file that fails to load turns
# it into the error state, with the one recovery a static site can offer.
# Colours are the design's own tokens, resolved by the theme the inline script
# picks, so the skeleton does not flash the wrong theme before the app boots.
BOOT_HTML = """<div id="boot" role="status" aria-live="polite">
<style>
#boot{position:fixed;inset:0;z-index:1000;display:flex;align-items:center;justify-content:center;
  background:#000;color:#f5f5f7;font-family:-apple-system,BlinkMacSystemFont,"SF Pro Text","Inter",system-ui,sans-serif;
  transition:opacity .28s ease}
html[data-boot-theme="light"] #boot{background:#f5f5f7;color:#1d1d1f}
#boot[data-gone]{opacity:0;pointer-events:none}
#boot .b-card{width:min(320px,80vw);text-align:center}
#boot .b-mark{font:600 24px/1.15 -apple-system,BlinkMacSystemFont,"SF Pro Display","Inter",system-ui,sans-serif;letter-spacing:-.02em}
#boot .b-mark b{color:#2997ff;font-weight:600}
html[data-boot-theme="light"] #boot .b-mark b{color:#0066cc}
#boot .b-bar{display:flex;gap:4px;margin:22px auto 12px;height:4px;width:200px}
#boot .b-bar i{flex:1;border-radius:2px;background:rgba(127,127,127,.25);position:relative;overflow:hidden}
#boot .b-bar i::after{content:"";position:absolute;inset:0;background:#2997ff;transform:translateX(-100%);
  animation:boot-sweep 1.4s ease-in-out infinite}
html[data-boot-theme="light"] #boot .b-bar i::after{background:#0066cc}
#boot .b-bar i[data-done]::after{transform:none;animation:none}
#boot .b-bar i[data-done]~i::after{animation-delay:.2s}
@keyframes boot-sweep{0%{transform:translateX(-100%)}60%{transform:translateX(100%)}100%{transform:translateX(100%)}}
#boot .b-msg{margin:0;font-size:13px;color:#86868b}
#boot .b-err{margin-top:10px}
#boot .b-err button{margin-top:10px;font:500 14px/1 inherit;padding:11px 18px;border-radius:9999px;border:1px solid #2997ff;
  background:#2997ff;color:#fff;cursor:pointer}
@media (prefers-reduced-motion:reduce){#boot .b-bar i::after{animation:none;transform:translateX(-100%)}}
</style>
<div class="b-card">
  <div class="b-mark">NPDL <b>Parli</b></div>
  <div class="b-bar" aria-hidden="true"><i data-f="core"></i><i data-f="history"></i><i data-f="agg"></i></div>
  <p class="b-msg" id="boot-msg">Loading the ratings</p>
  <div class="b-err" id="boot-err" hidden><p class="b-msg" id="boot-err-msg">The ratings did not load.</p>
    <button type="button" onclick="location.reload()">Retry</button></div>
</div>
</div>
"""

# The boot script runs before the overlay paints. It picks the theme the app will
# start in (the visitor's saved choice, else the system's), so the skeleton and
# the first React frame agree, and it owns the overlay's state machine. It is
# inline and dependency free on purpose: it has to work when nothing else did.
BOOT_JS = """<script>
(function(){
  var t=null;
  try{t=localStorage.getItem('npdl-theme');}catch(e){}
  if(t!=='light'&&t!=='dark')t=(window.matchMedia&&matchMedia('(prefers-color-scheme:light)').matches)?'light':'dark';
  document.documentElement.setAttribute('data-boot-theme',t);
  window.__bootTheme=t;
  var got={},failed=null,readyAt=0;
  function el(id){return document.getElementById(id);}
  var later={};
  var B=window.__boot={
    done:function(f){got[f]=1;var i=document.querySelector('#boot .b-bar i[data-f="'+f+'"]');if(i)i.setAttribute('data-done','1');
      var q=later[f];if(q){delete later[f];q.forEach(function(x){B.load(x[0],x[1]);});}},
    load:function(f,src){var s=document.createElement('script');s.src=src;s.async=true;
      s.onload=function(){B.done(f);};s.onerror=function(){B.fail(f);};document.head.appendChild(s);},
    after:function(dep,f,src){if(got[dep])B.load(f,src);else (later[dep]=later[dep]||[]).push([f,src]);},
    fail:function(f){failed=f;var e=el('boot-err'),m=el('boot-msg'),b=el('boot');
      if(!b||b.hasAttribute('data-gone'))return;
      if(m)m.hidden=true;if(e){e.hidden=false;el('boot-err-msg').textContent='The ratings did not load ('+f+'). Check the connection and try again.';}
      var bar=document.querySelector('#boot .b-bar');if(bar)bar.hidden=true;},
    ready:function(){var b=el('boot');if(!b)return;readyAt=1;b.setAttribute('data-gone','1');
      setTimeout(function(){if(b.parentNode)b.parentNode.removeChild(b);},320);},
    failed:function(){return failed;}};
  setTimeout(function(){var m=el('boot-msg');if(m&&!readyAt&&!failed)m.textContent='Still loading. The ratings are a few megabytes the first time, and cached after that.';},9000);
})();
</script>
"""


def vendor_react() -> None:
    """Fetch React once, and refuse to ship a copy that is not the pinned one."""
    import base64
    import hashlib
    import urllib.request

    out = DIST / "vendor"
    out.mkdir(parents=True, exist_ok=True)
    for url, (rel, sri) in REACT.items():
        dest = DIST / rel.lstrip("./")
        if not dest.exists():
            print(f"  fetching {url}")
            with urllib.request.urlopen(url) as r:
                dest.write_bytes(r.read())
        got = "sha384-" + base64.b64encode(
            hashlib.sha384(dest.read_bytes()).digest()).decode()
        if got != sri:
            sys.exit(f"build: {dest.name} does not match the SRI support.js pins\n"
                     f"  expected {sri}\n  got      {got}")


def shell() -> None:
    """Write dist/index.html — the design document, repointed and titled."""
    html = (SRC / "index.dc.html").read_text()
    import json as _json
    desc = describe(_json.loads(BUNDLE.read_text()))

    # The data scripts move into data/ so the generated files and the design
    # sources never sit in the same directory.
    #
    # Two transfer-layer tricks were tried here and both measured flat, so
    # neither is in the build. Written down so they are not retried:
    #
    #   <link rel=preload>   The data <script>s sit in the raw HTML inside
    #                        <helmet>, so Chrome's preload scanner already
    #                        starts all five at ~60ms. A preload declaration on
    #                        top of that changed nothing at 20 Mbps and was
    #                        slightly worse at 5, having pushed React behind
    #                        them.
    #   fetchpriority=low    On the data <script>s, to let the three files the
    #                        first paint waits on beat the two it does not.
    #                        bundle-core still finished at 4.67s against 4.65s.
    #
    # The page is download-bound on data it genuinely needs, not on scheduling.
    # See README for the part that would actually move: 31% of the transfer is
    # not needed to paint, and freeing it needs an app-side guard.
    # A data file build_data.js declined to write (because it was built for a
    # different dataset) has its <script> dropped rather than left pointing at a
    # 404. The app reads those globals defensively, so the section renders empty.
    #
    # The data scripts leave the <helmet> and go into <head>, for two reasons.
    # The runtime's helmet manager re-appends every helmet <script> to the head
    # when the document mounts, so each data file used to be parsed and run
    # TWICE: measured by appending a counter to bundle-agg.js, which reported 2.
    # That was fourteen megabytes of JavaScript evaluated a second time on every
    # visit, and a good part of the 225 MB heap at boot. And in the head they
    # can carry `async`, which is what lets the skeleton above paint at once and
    # the design mount and show its own header while the data is still on the
    # wire; the app polls for the globals (componentDidMount), so arrival order
    # does not matter. onload/onerror report to the boot overlay.
    # bundle-history.js is not requested until bundle-core.js has landed. Fetched
    # side by side they share the pipe, and the table (which needs only core and
    # agg) appeared no sooner than before; one after the other, the first screen
    # is up while history is still downloading. Nothing on the first screen
    # reads it (componentDidMount explains the guard).
    data_tags = []
    for name in DATA_FILES:
        before = f'<script src="./{name}"></script>'
        if before not in html:
            sys.exit(f"build: index.dc.html no longer loads {name}")
        if (DIST / "data" / name).exists():
            key = name[len("bundle-"):-len(".js")]
            if key == "history":
                data_tags.append(f'<script>__boot.after("core","{key}","./data/{name}")</script>')
            else:
                data_tags.append(
                    f'<script src="./data/{name}" async'
                    f' onload="__boot.done(\'{key}\')" onerror="__boot.fail(\'{key}\')"></script>')
            after = f'<!-- {name} loads from <head> -->'
        else:
            after = f'<!-- {name} not built for this dataset -->'
        html = html.replace(before, after)

    html = html.replace("<html>", '<html lang="en">', 1)
    if "<body>" not in html:
        sys.exit("build: index.dc.html has no <body>")
    html = html.replace("<body>", "<body>\n" + BOOT_HTML, 1)

    # React is vendored by loading it *before* support.js, so `loadReactUmd`
    # finds window.React already set and never reaches unpkg.
    #
    # The obvious alternative — `window.__resources`, the runtime's own URL
    # override map — is wrong here, and silently so. Setting it also suppresses
    # this, in boot():
    #
    #     if (!window.__resources) fetch(location.href) ... updateHtml(template)
    #
    # That re-fetch is not a preview nicety. `parseDcDocument` reads the
    # template out of the *parsed* DOM, and the HTML parser hoists unknown
    # elements out of <table>: the runtime's `<x-for c in cells>` inside a <tr>
    # does not survive it. Re-parsing the raw response text restores the
    # author's markup. Suppress it and every table on the site renders its rows
    # with empty cells — the page still boots, so it fails looking fine.
    # search.js rides in beside React, and for the same reason: the design's
    # find() delegates to window.NPDLSearch, so the object has to exist before
    # the first render calls it. It is loaded, not inlined, so a 404 leaves
    # find() falling back to its original body rather than emptying the palette.
    # It lives outside src/ because src/ is the design export — build.py copies
    # only index.dc.html and support.js out of it, and a re-export must not be
    # able to clobber the matcher.
    # React, the matcher and the runtime are `defer`: evaluated in this order,
    # before DOMContentLoaded (which is what support.js boots on), but no longer
    # parser blocking, so the skeleton in <body> paints while they download. The
    # data scripts stay async; the boot script has to be inline and first.
    tags = "\n".join(f'<script defer src="{rel}"></script>' for rel, _ in REACT.values())
    head = (f'<title>{TITLE}</title>\n'
            f'<meta name="description" content="{desc}">\n'
            f'{BOOT_JS}'
            f'{tags}\n'
            f'<script defer src="./search.js"></script>\n'
            f'<script defer src="./support.js"></script>\n'
            + "\n".join(data_tags))
    if '<script src="./support.js"></script>' not in html:
        sys.exit("build: index.dc.html no longer loads support.js")
    html = html.replace('<script src="./support.js"></script>', head, 1)

    (DIST / "index.html").write_text(html, encoding="utf-8")
    shutil.copy2(SRC / "support.js", DIST / "support.js")
    shutil.copy2(HERE / "search.js", DIST / "search.js")


def data(force: bool) -> None:
    """Regenerate dist/data/*.js from data/bundle.json via build_data.js."""
    if not BUNDLE.exists():
        sys.exit(f"build: {BUNDLE} is missing — run `python -m npdl_elo publish` first")
    cmd = ["node", str(HERE / "build_data.js"), str(BUNDLE), str(DIST / "data")]
    if force:
        cmd.append("--force")
    subprocess.run(cmd, check=True)


def build_argparser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser()
    ap.add_argument("--shell-only", action="store_true",
                    help="rebuild index.html and support.js, leave dist/data alone")
    ap.add_argument("--force", action="store_true",
                    help="regenerate data even if it is newer than the bundle")
    # Both default to the parli paths, so a bare `python site/build.py` behaves
    # exactly as it always has. cmd_site passes the active format's bundle and
    # a sibling dist directory for everything but parli - see npdl_elo/cli.py
    # `_site_dist`.
    ap.add_argument("--bundle", type=Path, default=BUNDLE,
                    help=f"bundle.json to build from (default: {BUNDLE})")
    ap.add_argument("--dist", type=Path, default=DIST,
                    help=f"output directory (default: {DIST})")
    return ap


def main(argv: list[str] | None = None) -> None:
    args = build_argparser().parse_args(argv)

    # Reassigned as globals, not threaded through every function's signature,
    # because vendor_react/data/shell already read DIST and BUNDLE as module
    # state - this is the one place that state is allowed to move.
    global DIST, BUNDLE
    DIST, BUNDLE = args.dist, args.bundle

    DIST.mkdir(parents=True, exist_ok=True)
    vendor_react()
    # Data first: the shell only references the files that actually got written.
    if not args.shell_only:
        data(args.force)
    shell()

    total = sum(f.stat().st_size for f in DIST.rglob("*") if f.is_file())
    print(f"wrote {DIST} ({total / 1e6:.1f} MB)")


if __name__ == "__main__":
    main()
