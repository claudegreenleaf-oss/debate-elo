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
./site/deploy.sh                       # build here, deploy from the VPS to Cloudflare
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
- **`search.js` is loaded**, beside React and for the same reason: the design's
  `find()` delegates to `window.NPDLSearch`, so it has to exist before the
  first render. It sits outside `src/` — `build.py` copies only
  `index.dc.html` and `support.js` out of the export, and a re-export must not
  be able to clobber the matcher. If the file 404s, `find()`'s original body
  still runs, so the palette degrades rather than empties
  (`tools/verify_search_wiring.py --no-search` is that path).

### How it loads

`build.py` moves the data `<script>`s out of the helmet and into `<head>`, for a
reason that was measured rather than assumed: the runtime's helmet manager
re-appends every helmet script to the head when the document mounts, so each
data file was parsed and evaluated TWICE (a counter appended to bundle-agg.js
reported 2). In the head they carry `async`, React, the matcher and the runtime
carry `defer`, and a plain HTML skeleton at the top of `<body>` paints first
(first paint on an emulated fast 4G went from 27.7 s to 0.3 s on the box, with
no compression on either side). The app polls for `window.B` and `window.AGG`
before it renders, and `bundle-history.js` is requested only once core has
landed: nothing on the first screen reads it, the three decoders answer empty
until it is there, and one more render fills the sparklines, panels and
predictor in. A file that fails to load turns the skeleton into an error state
with a Retry button. `window.__boot` is the whole contract between the two.

The stylesheet ends in a block headed "phones, contrast, reach". It is
additive, so a re-export of the design keeps it, and most of it carries
`!important` because the element it corrects sets the same property inline.
React serialises inline styles with a space after the colon, so attribute
selectors on `style` have to be written that way (`[style*="font-size: 9px"]`).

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
| `bundle-core.js` | `window.B` — the bundle minus `history`, `search.codes` and `search.rounds` | **yes, byte-exact** |
| `bundle-history.js` | `window.H` — trajectories, last rounds, fixture graph | **yes, byte-exact** |
| `bundle-agg.js` | `window.AGG` — school rivalries, NPDL regions | **yes, byte-exact** |
| `bundle-riv.js` | `window.RIV` — rivalry boards, upsets, giant killers | no — `build_riv.js` exists but is not wired; see job 3 |
| `bundle-circ.js` | `window.CIRC` — Louvain circuits, six degrees | no — copied from `src/` |

`--verify` rebuilds the first three in memory and diffs them against the shipped
snapshots. All three matched exactly on the vintage they were written against,
and that is the evidence that the rules recovered below are the rules the design
actually used.

**It cannot run against an unscoped database, and it now says so instead of
failing.** `site/src/*.js` is the scoped **12,388-debater / 399-tournament /
9-season** extract the design was drawn against; `data/npdl.sqlite` today is
unscoped at 19,256 / 1,186 / 14. Diffing those reports every row as different,
which reads as a rules failure and is nothing of the kind — no school or format
edit adds five seasons. The check compares vintages first and exits with a
message naming both. To actually run it, either `python -m npdl_elo scope
--apply` (which **deletes** the tournaments the NPDL rankings do not count, so it
is a deliberate step) and re-export, or re-export the handoff bundle from
claude.ai/design so the snapshot matches what is in the database now.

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

`bundle-circ.js` is copied through from `src/`, and the build says so on every
run. It is **stale against a freshly published bundle** — the Circuits section
shows August 2026 while every other section moves, and the build drops it
entirely rather than ship it once its person ids stop resolving.

`bundle-riv.js` is in the same position, and for a different reason:
`site/build_riv.js` generates it and it works, but it is not wired in yet — see
job 3 for the measured reasons why not.

CIRC is derivable from `bundle.json` alone; the work is real but bounded. The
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

## Next three jobs

In the order they are worth doing. Each has been scoped but not started.

### 1. Schools are dirty, and the site shows it — **done**

Fixed in the engine, as this said it should be. See
`docs/site-audit-findings.md` §§2–5, 7–8 for the working; in summary:

- **Junk labels** — the bare two-letter codes are quarantined
  (`publish._quarantine_school_codes`), and so is the same fault one character
  longer: `entries.school` arrives as the entry code minus its last surname, so
  code `"AK Hoang & Chen"` became a school called `"AK Hoang &"`. **0 remain**
  of either shape, against roughly 600 debaters before.
- **Unmerged variants** — `_collapse_school_variants` now unions punctuation
  folding with the NPDL directory through a union-find, so the two rules compose
  instead of competing. Evergreen Valley, Crystal Springs Uplands and Canyon
  Crest Academy are merged; distinct values went 1,642 → 1,381.
- **`school` values with no schools-table row** — measured and explained rather
  than fixed: 1,381 against 1,190, and the gap is exactly the open-division
  filter `bundle.build` already applies. A school whose every rated career was
  spent in novice or JV has no row because it has no listed debater.

Two pairs deliberately stay apart, and they are the rule rather than the
exception: bare "Cleveland" (98) beside "Cleveland HS (OR)" (45), and bare
"St Mary's" (65) beside "St. Mary's (CA)" (4). The directory holds two of each —
Cleveland (CA)/(OR) and St. Mary's (CA)/(OR) — so a bare spelling names two real
schools and `canonicalise` returns `None` for it. Merging them would file
Oregonians under a Californian school. See finding §4.

While fixing this, the schools table turned out to be keyed on a different
string than the roster the panel renders beneath it: **171 of 1,156 school
panels printed a headcount their own list contradicted**, 13 of them a non-zero
count above an empty body. `bundle._check_school_contract` now fails the build
if the two ever diverge again.

### 2. The advanced search is shipped but not wired — **done**

`site/search.js` is the matcher and `find()` (`src/index.dc.html:2329`) is a
thin delegate to it — the one sanctioned edit to the design export. Measured
paired against the shipped scan on 7,591 generated queries
(`reports/search_eval_js.json`, rebuild the query set with
`tools/search_eval_queries.py`), recall@1:

| shape | n | the scan | now |
|---|---:|---:|---:|
| full | 1,343 | 77.4% | **79.2%** |
| surname | 1,133 | 24.4% | **24.9%** |
| reversed | 1,172 | 0.0% | **48.7%** |
| initial | 1,172 | 2.6% | **43.3%** |
| nickname | 119 | 0.8% | **73.1%** |
| typo | 1,326 | 0.0% | **47.6%** |
| drop | 1,326 | 0.2% | **69.5%** |
| **all** | **7,591** | **17.8%** | **53.5%** |

**It is not a speed change and must not be sold as one.** Keystroke to rendered
options is 179.4 ms against the scan's 178.9 ms — flat — because a
one-character query that returns from `find()` before doing anything already
costs 179 ms. That is the palette's own paint. `find()` itself went 0.8 ms →
1.0 ms median, 3.7 ms → 8.5 ms worst, and the index build (272 ms in Chromium,
36,076 entities, 1.38 M bigram postings, 140,243 alias forms) runs on
`requestIdleCallback`, armed by the first render's own `find('')`, so the first
painted row does not move. `reports/search_latency_after.json`.

Three things worth knowing before touching it:

- **The measured engine is two files, and `site/README`'s earlier advice to
  reuse `tools/page/app.js`'s `searchAll` was wrong on the scoring half.**
  `reports/search_eval.json` measured *data* from `npdl_elo/search.py` under
  the *scorer* in `tools/search_eval.py:46-93` — `100 − 4·pos − 0.15·len`,
  subsequence capped at 40, context a flat 12.0. `app.js` scores on a
  ~300–1000 scale with context at −260 and a `BONUS` that adds the kind base a
  second time. What was copied from `app.js` is the machinery — the packed
  bigram index, the 28-bit character mask, metaphone, the CAP/floor trim — and
  the arithmetic is `search_eval.py`'s.
- **Two rank tiers were added, and they are new.** The measured scale is
  internally inconsistent across kinds: the string score spans ~100 while
  `BASE` spans 288, so a bare subsequence hit collected a debater's 300-point
  kind bonus and beat a real substring hit in another kind — "menlo" answered
  with "Malena Bloom", and "mlk" never reached the tournament whose initialism
  it is. A contiguous substring now outranks a context hit, which outranks
  letters that merely appear in order; *within* a tier the ordering is exactly
  the measured one. Paired, that is better on every shape except `initial`
  recall@1 (43.9% → 43.3%). See `docs/HANDOFF.md` §3.
- **Teams and rounds are not indexed**, because `find()`'s contract has four
  kinds and the palette renders anything else as a judge row. `B.search.codes`
  and `B.search.rounds` — 1.17 MB of the 1.79 MB `B.search` — have nothing to
  land on here, and judges' context (the tournaments they sat at) is the one
  field the bundle cannot rebuild.

Load-bearing constants, all in `docs/HANDOFF.md` §3: `SPAN=12` (prominence is a
tiebreaker — 140–360 cut exact-name recall@1 from 84.3% to 56.2%), alias
separator `|` never a space, fold both sides with the identical function, and
context hits score *without* the kind bonus.

### 3. RIV and CIRC are still not regenerated — but RIV is most of the way

`site/build_riv.js` generates `window.RIV` from `bundle.json` and it works: the
Rivalries board renders real, current pairings. It is **deliberately not wired
into the build**, because a review found it quietly wrong in ways a reader
cannot see, and a section that is 5% off is worse than one that is empty.

The blocker this README used to record — round identity — is solved. `D.history`
stores a round per PERSON, so a partner is not in their own row, but the round's
identity is recoverable: two people on the same side share a tournament, a round
label and an opponent set. Rounds where that key is held by three or more people
are ambiguous and get skipped and counted (6,072 of them) rather than guessed.

What is left, all of it measured rather than suspected:

- **School-pair rounds run ~5% light** — 366 for Los Altos vs Nueva against 386
  from SQL. Two causes: the skipped ambiguous rounds, and school identity being
  known only for open-division debaters, so a mixed entry is dropped rather than
  attributed.
- **The board keeps 400 pairings**, which makes the 3+ and 4+ gate settings
  unreachable and distorts the "most lopsided" view, since those gates need the
  long tail the truncation removed.
- **The conversion board takes the top 120 by absolute kills**, so debaters with
  a high conversion RATE on fewer kills can never appear even though the view
  sorts on rate.
- **An upset is pushed once per qualifying partner**, so a round can appear
  twice on the board.
- `MAX_SCHOOLS = 300` silently truncates the by-top-five-rating pool, and is the
  only thing keeping `i*1024+j` in range.

The aim that was wrong, and worth not repeating: the original goal was to
*reproduce the snapshot* — `sn` at exactly 192 schools, `sp` at 936 pairs. That
is unreachable and pointless, because the snapshot describes a smaller,
differently-scoped archive. What has to carry over is the RULES, and the app
prints them in its own footer: 150-point upsets, a 40-round gate, 12 chances
before a conversion rate is shown.

**CIRC has not been started.** Its Louvain pass is order-dependent, so a
reimplementation gives *valid* communities rather than the snapshot's, and
`mod` near 0.6007 with about twelve communities is the bar rather than
byte-equality.

## Hosting

The site is fully static — no server, no API, no build step at request time.

| | raw | gzip |
|---|---:|---:|
| `index.html` | 468 KB | 118 KB |
| `support.js` + React | 212 KB | 66 KB |
| `search.js` | 32 KB | 12 KB |
| `bundle-core.js` | 5.09 MB | 1.65 MB |
| `bundle-history.js` | 2.15 MB | 656 KB |
| `bundle-circ.js` | 849 KB | 412 KB |
| `bundle-riv.js` + `bundle-agg.js` | 123 KB | 45 KB |
| **total** | **8.5 MB** | **2.81 MB** |

Those are the **scoped** build the design was drawn against; an unscoped one is
about twice the size, and the shape of the table is what matters here rather
than the absolute numbers.

**1.17 MB of that was `search.codes` and `search.rounds`, which nothing on this
site reads** — team codes and the round table, for kinds `find()` has no
contract for and `search.js` never indexes. `build_data.js` now drops them from
`bundle-core.js` (they stay in `data/bundle.json`). Measured on the unscoped
build: raw **11,108 KB → 9,928 KB**, gzip **3,395 KB → 2,999 KB**, i.e. **396 KB
off the first load** of the one file the first paint waits on. That is worth
more than either transfer-layer change tried below, both of which measured flat.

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
