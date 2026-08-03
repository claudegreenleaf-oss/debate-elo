# site — the liquid-glass front end, wired to the engine

The design lives at [claude.ai/design][p] and was exported as a handoff bundle.
`src/` is that export, unmodified. Everything else here turns it into a static
site that reads the engine's own output instead of a snapshot.

[p]: https://claude.ai/design/p/6b3f3582-ddc8-450f-b5fc-6673a87bd5f7

```bash
python site/build.py                  # dist/, data regenerated from data/bundle.json
python site/build.py --shell-only     # leave dist/data alone
node site/build_data.js data/bundle.json site/dist/data --verify
python3 -m http.server 8731 --directory site/dist
./site/deploy.sh                      # publish to GitHub Pages
```

This is a second front end, not a replacement. `tools/page/` and
`tools/make_page.py` still build `reports/debate-elo.html`, and nothing here
touches them.

## How it runs

`src/index.dc.html` is a Claude Design document: one file holding a template and
the app, mounted by `src/support.js`, the design runtime. Neither is edited —
the design is the design. `build.py` only does what a design document needs to
become a site:

- **React is vendored.** `support.js` fetches React 18.3.1 UMD from unpkg with an
  SRI hash. `build.py` loads the same two files from `vendor/` before
  `support.js` runs, so `loadReactUmd` finds `window.React` already set. The
  vendored copies are checked against the runtime's own SRI hashes at build time
  and the build fails if they drift, so the swap is byte-identical.
- **Data moves to `data/`**, which `build_data.js` regenerates.
- **A title and description**, which a mock had no need of.

### The one trap

Do **not** vendor React through `window.__resources`, the runtime's own URL
override map. Setting it also suppresses this, in `boot()`:

```js
if (!window.__resources) fetch(location.href) ... runtime.updateHtml(rootName, raw.template)
```

That re-fetch is not a preview nicety. `parseDcDocument` reads the template out
of the *parsed* DOM, and the HTML parser hoists unknown elements out of
`<table>` — the runtime's `<x-for c in cells>` inside a `<tr>` does not survive
it. Re-parsing the raw response text restores the author's markup. Suppress it
and every table renders its rows with empty cells while the page still boots, so
it fails looking fine. It costs one extra (cached) fetch of `index.html`.

## The data

Five `window.*` files. The design shipped them as a hand-made extract of
`data/bundle.json` — real numbers, but frozen: nothing regenerated them when the
engine reran, so a `python -m npdl_elo publish` would have left the site showing
the August 2026 archive forever. `build_data.js` closes that loop.

| file | contents | regenerated |
|---|---|---|
| `bundle-core.js` | `window.B` — the bundle minus `history` | **yes, byte-exact** |
| `bundle-history.js` | `window.H` — trajectories, last rounds, fixture graph | **yes, byte-exact** |
| `bundle-agg.js` | `window.AGG` — school rivalries, NPDL regions | **yes, byte-exact** |
| `bundle-riv.js` | `window.RIV` — rivalry boards, upsets, giant killers | no — copied from `src/` |
| `bundle-circ.js` | `window.CIRC` — Louvain circuits, six degrees | no — copied from `src/` |

`--verify` rebuilds the first three in memory and diffs them against the shipped
snapshots. All three match exactly, which is the evidence that the rules
recovered below are the rules the design actually used. Keep it passing.

Rules worth not rediscovering, all recovered from the shipped files and the
app's own decoders:

- **A meeting is counted from the lower `person_id` only.** Every round sits in
  both participants' histories; counting both ends doubles every rivalry and
  every edge weight. This is the rule for `netEdges` *and* for `AGG.rivalries`.
- **`labels` is not sorted and is not first-seen over all rounds.** It is
  first-seen while scanning the last 8 rounds of each `netId` in ascending id
  order, which is why it starts `["4","5","1","2","3",...]`.
- **`trajIds` is everyone with ≥ 2 rounds**, not everyone — one round is not a
  line. `netIds` and `lastIds` are everyone with ≥ 15.
- **`AGG.rivalries` sorts on meetings with no tiebreaker**, top 40 of the 469
  pairs with 60+ meetings. Adding a tiebreaker changes the list.
- **Schools with no NPDL region carry `""`** and are shown as `—`. They are the
  second-largest group (435 schools); dropping them loses 2,131 debaters.

### What is not regenerated yet

`bundle-riv.js` and `bundle-circ.js` are copied through from `src/`, and the
build says so on every run. They are **stale against a freshly published
bundle** — the Circuits and Rivalries sections will show August 2026 while every
other section moves.

Both are derivable from `bundle.json` alone; the work is real but bounded. The
encodings are already pinned down by the app's decoders (`_app.js` `circ()` and
the `RIV` reader): VLQ base64, five data bits per character, low group first,
bit 32 continues; `adj` is per-node gaps to higher-numbered neighbours; `meet`
is three characters per forward edge packing `(tourn<<7)|(round<<3)|(elim<<2)|res`.
The browser-side originals to port are `tools/page/app4.js` `buildCircuits()`
and `tools/page/app5.js` `buildRivalries()`.

One caveat when that happens: `CIRC.comm`/`mod`/`groups` come from Louvain,
which is order-dependent, so a reimplementation will produce *valid* communities
rather than the snapshot's exact ones. `mod` should land near 0.6007 with about
12 communities. Byte-exactness is the right bar for the other four files and the
wrong bar for that one.

## Hosting

The site is fully static — no server, no API, no build step at request time.

| | raw | gzip |
|---|---:|---:|
| `index.html` | 468 KB | 118 KB |
| `support.js` + React | 212 KB | 66 KB |
| `bundle-core.js` | 5.09 MB | 1.65 MB |
| `bundle-history.js` | 2.15 MB | 656 KB |
| `bundle-circ.js` | 849 KB | 412 KB |
| `bundle-riv.js` + `bundle-agg.js` | 123 KB | 45 KB |
| **total** | **8.5 MB** | **2.80 MB** |

**GitHub Pages fits comfortably.** The limits are 1 GB published, 100 MB per
file and a soft 100 GB/month of bandwidth; the site is 8.5 MB, the largest file
is 5.09 MB, and 100 GB is about 35,000 full first loads a month. Pages serves
gzip but not brotli (checked against a live Pages response), so 2.80 MB is the
real first-load number — brotli would be 2.11 MB.

`deploy.sh` builds locally and force-pushes to an orphan `gh-pages` branch. The
build cannot run in CI: it reads `data/bundle.json`, which is 16.8 MB, gitignored
and reproducible only by running the engine. The orphan branch keeps exactly one
commit, so republishing does not accumulate 8.5 MB of history in the monorepo,
and nothing generated lands on `main`.

Only the first two tables are needed to paint. If the 1.65 MB core file ever
becomes the complaint, the fix is to split `bundle-core.js` so `judges` (8,314
rows) and `season_ranks` (18,408 rows) load on demand — those two sections are
behind the command palette, not in the nav pill.

Alternatives, if it matters later: **Cloudflare Pages** and **Netlify** are the
same free static hosting with brotli (2.11 MB) and a better CDN. The **VPS**
needs no free domain for this — `claudegreenleaf-oss.github.io` is already free
and HTTPS. Use the VPS only if a custom domain matters; a domain is the cost
either way, and `js.org` is the free-subdomain route if not.
