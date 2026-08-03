# site — the liquid-glass front end, wired to the engine

The design lives at [claude.ai/design][p] and was exported as a handoff bundle.
`src/` is that export, unmodified. Everything else here turns it into a static
site that reads the engine's own output instead of a snapshot.

[p]: https://claude.ai/design/p/6b3f3582-ddc8-450f-b5fc-6673a87bd5f7

```bash
python -m npdl_elo site                # re-export the bundle from the live DB, then build
python site/build.py                   # build from whatever data/bundle.json holds now
python site/build.py --shell-only      # leave dist/data alone
node site/build_data.js data/bundle.json site/dist/data --verify
python3 -m http.server 8731 --directory site/dist
./site/deploy.sh                       # publish to GitHub Pages
```

`npdl_elo site` is the live path: it re-exports `data/bundle.json` from the
current database — the same first step `npdl_elo page` takes — and then builds,
so the site is what the engine holds now rather than a leftover file.

**It will build whatever the database is scoped to, so check the counts it
prints.** A scoped database gives the 12,388-debater NPDL site the design was
drawn against; an unscoped one gives 25,590 debaters, 1,191 tournaments and a
16.9 MB site, because it includes the 723 tournaments the NPDL rankings do not
count. `python -m npdl_elo scope --apply` is what restricts it, and it **drops
those tournaments from the database**, so it is a deliberate step and not part
of this build.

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

**RIV, as far as it was taken.** Solved and checked against the snapshot:

- `sr` is exactly the schools table's `rounds`, aligned to `sn`.
- `pools.rounds` / `.elo` / `.deb` are the top 40 of `sn` by `rounds`,
  `top5_elo` and `debaters` — all three reproduce exactly.
- Field layouts, from the readers: `pairs[i]` is
  `[a_pid, b_pid, wins_by_a, meetings, first_season, last_season, tourn_name,
  meetings_there]`; `sp[i]` is `[i, j, n, w, net, z]`; `mx[i]` is
  `[i, j, n, w, net]`; `killers[i]` is `[pid, rounds, chances, kills]`;
  `ups[i]` is `[date, tourn, round, is_elim, winner_ids, beaten_ids, mine,
  theirs, gap, delta]`.

Not solved: the membership gate. `sn` is 192 schools and `sp` holds 936
unordered pairs, and neither falls out of "school pairs with 20+ meetings"
(1,676 pairs / 255 schools using `school_c`, 1,627 / 280 using `school`).
Counting *rounds* rather than person-pair meetings gets much closer — 862 pairs
/ 169 schools — which says the gate is on rounds, and that the round
reconstruction is the missing piece. `D.history` has no round id, so a round has
to be recovered from `(tourn, label, opponent set)`, and that key loses a pair
who meet twice in the same round slot. Get the round identity right and the rest
of RIV should fall out.

Note also that RIV keys schools by `school_c`, the canonical name, not `school`
— `AGG.rivalries` uses `school`. The raw field has 881 distinct values against
708 canonical ones ("Cleveland" vs "Cleveland (CA)", "Parker" vs "Francis
Parker"), so the two are not interchangeable and each builder wants its own.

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

### Speed, measured

Time to the first painted table row, Chromium, throttled, gzip on, median of 5–7
loads:

| | 20 Mbps | 5 Mbps |
|---|---:|---:|
| as built | 1.69 s | 5.48 s |

**The page is download-bound, not scheduling-bound.** `bundle-core.js` is 1.65 MB
gzipped and lands at 1.23 s / 4.65 s; everything after it — parse, first render —
is about 450 ms. Two transfer-layer changes were tried and both measured flat, so
neither shipped:

- **`<link rel=preload>` on the data files.** Looks obviously right and does
  nothing. The data `<script>`s are literal tags in the raw HTML inside
  `<helmet>`, so Chrome's preload scanner already starts all five at ~60 ms; the
  preload only pushed React behind them and was slightly *worse* at 5 Mbps.
- **`fetchpriority="low"`** on `bundle-riv.js` and `bundle-circ.js`, to let the
  three files the first paint waits on win the bandwidth. `bundle-core` finished
  at 4.67 s against 4.65 s — no effect.

What did ship is emitting the data as `JSON.parse("…")` rather than an object
literal: **110 ms → 79 ms (1.40×)** on `bundle-core.js` in V8, for +14 KB
gzipped, because V8 has a dedicated JSON parser and the JS parser is slower on
the same bytes. Small against a 1.7 s load, and it scales with CPU rather than
bandwidth, so it is worth more on a phone than on this laptop.

**The real lever needs an app change.** 31% of the transfer is not needed to
paint at all:

| not needed for first paint | gzip |
|---|---:|
| `season_ranks` + `judges` + `judge_hist` + `school_series` in `bundle-core.js` | 436 KB |
| `bundle-circ.js` + `bundle-riv.js` | 446 KB |
| **total** | **882 KB of 2.80 MB** |

The app gates its first render on `window.B && window.H && window.AGG`, and the
sections that read the deferred data — Judges, Eras, Circuits, Rivalries — are
all behind the command palette. Splitting them out would cut roughly a third off
first paint. It was **not** done here because it needs a guard on the app side:
`B.judges` and `B.season_ranks` are read without a presence check, so a reader
who opens Eras before the second file lands would hit `undefined` rather than an
empty state. That is an edit to the design's own JS, which everything else here
deliberately avoids.

Alternatives, if it matters later: **Cloudflare Pages** and **Netlify** are the
same free static hosting with brotli (2.11 MB) and a better CDN. The **VPS**
needs no free domain for this — `claudegreenleaf-oss.github.io` is already free
and HTTPS. Use the VPS only if a custom domain matters; a domain is the cost
either way, and `js.org` is the free-subdomain route if not.
