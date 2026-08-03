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
  3. gives the page a real <title> and description, which the mock had no need of.

    python site/build.py                 # rebuild dist/ (data included)
    python site/build.py --shell-only    # leave dist/data alone

Output is `site/dist/`, which is gitignored and entirely reproducible.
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
DESC = ("Elo ratings for every NPDL parliamentary debater: 12,388 debaters, "
        "399 tournaments, 52,651 rated rounds.")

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
    for name in DATA_FILES:
        before = f'<script src="./{name}"></script>'
        if before not in html:
            sys.exit(f"build: index.dc.html no longer loads {name}")
        html = html.replace(before, f'<script src="./data/{name}"></script>')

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
    tags = "\n".join(f'<script src="{rel}"></script>' for rel, _ in REACT.values())
    head = (f'<title>{TITLE}</title>\n'
            f'<meta name="description" content="{DESC}">\n'
            f'{tags}\n'
            f'<script src="./support.js"></script>')
    if '<script src="./support.js"></script>' not in html:
        sys.exit("build: index.dc.html no longer loads support.js")
    html = html.replace('<script src="./support.js"></script>', head, 1)

    (DIST / "index.html").write_text(html, encoding="utf-8")
    shutil.copy2(SRC / "support.js", DIST / "support.js")


def data(force: bool) -> None:
    """Regenerate dist/data/*.js from data/bundle.json via build_data.js."""
    if not BUNDLE.exists():
        sys.exit(f"build: {BUNDLE} is missing — run `python -m npdl_elo publish` first")
    cmd = ["node", str(HERE / "build_data.js"), str(BUNDLE), str(DIST / "data")]
    if force:
        cmd.append("--force")
    subprocess.run(cmd, check=True)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--shell-only", action="store_true",
                    help="rebuild index.html and support.js, leave dist/data alone")
    ap.add_argument("--force", action="store_true",
                    help="regenerate data even if it is newer than the bundle")
    args = ap.parse_args()

    DIST.mkdir(parents=True, exist_ok=True)
    vendor_react()
    shell()
    if not args.shell_only:
        data(args.force)

    total = sum(f.stat().st_size for f in DIST.rglob("*") if f.is_file())
    print(f"wrote {DIST} ({total / 1e6:.1f} MB)")


if __name__ == "__main__":
    main()
