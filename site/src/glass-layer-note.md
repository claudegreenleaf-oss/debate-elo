# Patch for `design-system/readme.md` — what shipped in the glass layer

## v3 — the real bundle, virtualised rows, palette-only Network and Methodology

`Debate Elo - liquid glass v3.dc.html` is built on **`data/bundle.json` itself**, not on the CSV
extracts. Every figure is now the figure the live page shows: real `rank` and `percentile` over
the whole 12,388-debater field, real `elo_se` / `elo_rel` / `elo_lcb`, real prelim and elim
splits, `best_break`, `sos`, `perf`, `form`, real NPDL `region`, the chess-style `title` and
longevity `milestone` marks, and the column notes as `B.notes` writes them.

| | v2 | v3 |
|---|---|---|
| Debater rows | 2,400 from CSV, ranks recomputed | **all 12,388, ranks as shipped** |
| Judges | placeholder — no CSV existed | **all 4,685, real gov/dissent/generosity + score histogram** |
| Partnerships | members' mean only | **real `pair_elo`, `pair_peak`, `synergy`** |
| Tournaments | no field strength | **real `field_elo` / `field_top`** |
| Circuits | label propagation guess | **the real `region` field** |
| Rivalries | 49.7% resolved fixtures | **the full round history** |
| Network graph | recovered from surname matching | **the real fixture graph, `D.history[5]`** |
| Detail panel | aggregate stats | **+ rating trajectory over every round, and the last eight rounds with result, delta and rating after** |

**Rows are virtualised, not paged.** Only the rows on screen plus a 12-row cushion are in the
DOM — 34 of 12,388, with spacer rows holding the scroll height, so the document is 787,282px
tall and the table is 35 elements. Sort **1.6ms**, filter **1.0ms**, scroll step **1.1ms**;
the sorted-and-filtered array is memoised on its own key so a sort never runs twice for the
same view. The count line always names the full match count.

**Network and Methodology left the pill** and are palette-only, as asked. The pill is Search,
Debaters, Head to head, Schools, Tournaments; ⌘K reaches all thirteen sections plus every
debater, school, tournament and judge — one index over ~17,900 names, scanned in about a
millisecond. The 3D network settles 1,586 debaters and 53,928 pairings in the worker with the
main thread free.

**Every overlay has a real exit.** The palette scales and fades out through `pal-out` before it
unmounts, the side panel slides back out through `sheet-out`, both popovers reverse their
`pop-in`, the scrim cross-fades, and screens change on a 6px rise — one duration (220ms) and one
curve (`cubic-bezier(.28,.11,.32,1)`) across all of them, with `prefers-reduced-motion` removing
motion and nothing else.

## v2.2 — performance

Measured in the preview, 30+ rounds (1,530 debaters, 33,526 pairings):

| | before | after |
|---|---|---|
| Time to settled layout | ~8.6s | **1.3s** |
| Frame rate while it lays out | ~1fps (thread held) | **~118fps (vsync)** |
| Largest setting, 15+ rounds (3,191 nodes / 55,981 edges) | did not finish usefully | **4.3s** |

None of it touches the model or the output:

- **The solver runs in a worker.** The same four functions are stringified into a Blob worker
  (no separate file, still opens from disk); it posts positions back a few times a second and
  the main thread only draws. That is what buys the frame rate.
- **Flat typed arrays instead of node objects**, and the spatial grid is a counting-sorted flat
  bucket list rebuilt in place instead of a `Map` of pushed arrays per iteration — same
  neighbourhood, same maths, ~6× less work per pass.
- **Seeded near the settled radius** (`30·cbrt(n)` rather than `8·cbrt(n)`): identical layout,
  but the first passes are not testing a thousand candidates per node.
- **One `getComputedStyle` per theme, not per frame** — the draw was doing six forced style
  resolves every frame at 60fps.
- **`applyProps` / `applyLens` guarded by a signature**, so a render no longer rewrites six
  custom properties on the root and three `feImage` attributes; the displacement map is
  regenerated only when the pill's size changes (and the pill and panel no longer share one
  filter, which meant whichever ran last set the map for both).
- **Rows are built only for the visible tab**, and the layout progress line is written to its
  DOM node rather than through `setState` — the solver was forcing full re-renders five times
  a second.
- **Infinite scroll.** The table starts at 250 rows and loads the next 250 when the end comes
  within a screen and a half, so rows are in the DOM before the reader reaches them. The count
  line still reads *“500 of 2,400 rows”* — deferred, never hidden. The extracts were widened to
  match: 2,400 debaters, 475 school programmes, 2,000 partnerships, all 399 tournaments.

Paste this under *The glass layer*, replacing item 0 of *Where to take it next*.

## What shipped, at which tier

| Surface | Tier | Notes |
|---|---|---|
| Floating nav pill | **3 — Refracted** | Backdrop + tint + specular edge + pointer-tracked sheen + `feDisplacementMap` chromatic aberration, behind a runtime capability check. Contracts and densifies on scroll via `animation-timeline: scroll(root)` — compositor only. |
| Command palette (⌘K) | **3 — Refracted** | Shares `view-transition-name: nav-surface` with the pill, so the pill *becomes* the palette. |
| Detail side panel | **3 — Refracted** | Shares `view-transition-name: detail-surface` with the clicked row. |
| Column picker popover | **2 — Lensed** | Small, short-lived; the displacement pass buys nothing at this size. |
| Keyboard sheet (`<dialog>`) | **1 — Frost** | Genuinely modal, so it sits over a scrim rather than over content. |
| Tables, stat grid, charts, scope line | **flat** | Unchanged. Content surfaces stay opaque. |

Four glass surfaces maximum composited at once: pill, palette or panel, picker, sheet — the
palette replaces the pill visually but both exist for the length of one view transition,
which is the sanctioned fifth-for-300ms case.

## What stayed flat, and why

- **The detail panel's figures.** The panel frame is glass; the block of numbers inside it is an
  opaque well (`--glass-well`). *Where glass may never go* forbids a figure on translucency, and
  a rating with a ± is exactly that. Glass frame, opaque content — the two rules do not conflict
  once the panel is read as chrome holding a card.
- **Table header.** No `backdrop-filter` on `<th>`, per the known-sharp edge. The header is
  opaque `--paper`, sticky at `top: 64px` to clear the floating pill — dropping to `top: 0`
  under 820px, where the table wrapper becomes the scroll container.

## Contrast, computed both ways

Not eyeballed — composited the tint over a black backdrop and a white one and ran the WCAG ratio:

| | light tint `.76` over **black** | dark tint `.88` over **white** |
|---|---|---|
| `--ink` | 9.43 | 7.8 |
| `--ink-soft` | 6.8 | 5.3 |
| `--accent` | 3.10 | 3.46 |

**`--muted` cannot be used for text on glass at any tint.** At `#7a7a7a` it tops out at 4.27:1
over *plain white* — it never reaches 4.5:1, glass or not. Every micro-label on a glass surface
therefore uses `--ink-soft`; `--muted` survives only on opaque surfaces, where it is the existing
(and separately arguable) flat-layer behaviour. The dark tint went from `.78` to `.88` because
`--accent` on dark glass measured 2.32:1 at `.78` — under the 3:1 floor for a UI mark.

## The seven default columns

`# (with rank band) · Debater · School · Elo (± and rounds · last season inline) · Signal · Win % · Last season`

Eleven behind the picker: rounds, wins (ballots), peak, Glicko-2, band top, band foot, first
season, seasons, division, speaks z, speaks. `#` and `Debater` cannot be switched off — identity
is not a preference. Selection persists per table.

**Form is not in the seven** as the brief specified, because form needs round history and the
extract this mock is built from does not carry it; Win % holds that slot. In the repo, swap it
back — `form` is a debater field and `d.form` already renders with `.up`/`.dn`.

## Prior art adapted

- **Displacement map**: `shuding/liquid-glass` by way of `rdev/liquid-glass-react`'s
  `src/shader-utils.ts` — rounded-rect SDF, smoothstepped by distance to the edge, written as
  R = x displacement, G/B = y displacement, exported with `toDataURL()`. Cached per surface
  *size*; the pointer moves the sheen and the filter scale, never the map.
- **Chromatic aberration**: three `feDisplacementMap` passes at scale 72/62/52, isolated to one
  channel each with `feColorMatrix`, recombined with two `feBlend mode="screen"` steps, then a
  0.4px `feGaussianBlur`. Same chain, same order.
- **Firefox**: `rdev/liquid-glass-react` nulls the filter out. So does this — a runtime check
  (`CSS.supports('backdrop-filter','url(#lens) blur(1px)')` and a UA test) leaves Firefox at
  tier 1 frost, which is the tier-1 contract doing its job.

## Row cap

The mock renders 80 real rows unvirtualised because 80 rows is not a compositing problem. The
repo build should keep `PAGE_STEP = 250` as the first paint and hand the body to
`@tanstack/react-virtual` — the cap is what buys the four-surface budget, and nothing in the
glass layer above depends on more than that.

---

# v2 — all thirteen sections, and the Apple pass

`Debate Elo — liquid glass v2.dc.html` carries the whole site, not just Debaters. Five sections
in the pill, thirteen in the palette, one shared table.

| Section | Where its content comes from |
|---|---|
| Search | one index over the debater, school and tournament rows below |
| Debaters | `reports/debaters.csv` — top 80, rank bands against the full 12,388 field |
| Head to head | live predictor: `partner_alpha` 0.8, `side_adv` −10, scale 400, from `data/elo_params_v2.json` |
| Partnerships | `reports/partnerships.csv` — members' mean, rounds, ballot share, seasons |
| Schools | `reports/schools.csv`, with top-five mean, best debater and pooled win % recomputed from `debaters.csv` on the same definitions as `app2.js` |
| Tournaments | `reports/tournaments.csv` — 120 largest by rooms debated |
| Judges | **the one gap.** No CSV in `reports/`; the table ships from `bundle.json`, so the panel says so instead of inventing 8,300 judges |
| Network | 700 real partnership edges, laid out once by school cluster, coloured by circuit / one hue / rounds |
| Circuits | label propagation over the school co-play graph built from all 52,651 rows of `matches.csv`: **8 circuits, modularity 32.8%** — the largest is Irvington / Nueva / Menlo-Atherton / Los Altos, the second is Dalton / Stuyvesant / Horace Mann. The repo uses Louvain; this is a cheaper deterministic method and will not agree exactly |
| Rivalries | school-vs-school ballot share from `matches.csv`, pairs with 40+ meetings |
| Eras | `reports/season_rankings.csv` — leader, top-25 mean, field size per season |
| Methodology | the modelling decisions from `README.md`, plus the measured reliability curve and the six fitted parameters |
| Feedback | the existing form, restyled |

## The Apple pass — what changed and why it reads calmer

- **One type ramp, used.** Section title at 40px/-.024em Display, lede at the spec's exact
  17px/1.47/-0.374px, table body at 13px. The lede is the thing the old page never had: it was
  eyebrow → control → table with nothing explaining the surface.
- **One eyebrow treatment, once per section.** Mono 10px/.09em uppercase, at the top of the
  section and nowhere else. The old page had four sizes of it in a dozen places.
- **No box-in-box.** The table has no shell: `.scroll`'s border, the panel's border and the
  wrap's border described one thing. One hairline under the header row, one hairline per row,
  nothing else. Headline figures are hairline-divided columns, not tiles — tiles survive only
  inside the side panel, where they are a real card on an opaque well.
- **Rhythm.** 88px above the first section, 48px under the masthead, 32px under the lede, 24px
  between blocks. The recovered space is what the ambient network reads through.
- **44×44 minimum** on every masthead control — the open item 5 in the readme's next-steps list.

## v2.1 — the 3D network, and the rest of the table furniture

**The Network tab is 3D, ported from `app2.js` rather than reinvented.** Same constants
(`NET_GAP 1`, `NET_REST 14`, `NET_CELL 24`, `NET_REP 12`, `NET_PULL 0.003`, 24-step ramp,
16 fog steps, 256 sort bins), same model: spring/repulsion over a grid-bucketed neighbour
list with the pull divided by √degree, then `netSeparate` until the deepest overlap is nothing
— it reports *no two overlap* the way the live page does. Projection is yaw → pitch →
perspective divide, painted far-to-near through an O(n) counting sort, with the background
ring on every sphere and non-overlapping labels on the nearest ones. Drag orbits, shift-drag
pans, scroll zooms, click opens the debater, spin is on by default, `fit` reframes.

One change I made and would keep: `app2.js` seeds positions at `8·cbrt(n)`, which packs every
sphere inside one grid cell's reach and makes the first force passes cost ~1,000 neighbour
tests each. Seeding at `30·cbrt(n)` — near the settled radius — gives the same layout about
ten times faster (1,530 debaters, 33,526 pairings, settled in ~9s in this preview).

**Where the graph comes from.** Person-level opponents live in `D.history`, which is bundle-only.
So the fixtures are recovered: the `gov_team`/`opp_team` surname labels plus the school in
`matches.csv` are matched against the full-name pairs in `partnerships.csv`, which resolves
**49.7% of the 52,651 matches** into person ids — 3,191 debaters with 15+ rounds, 55,981 pairs
that have met, with meetings and ballots-won-by-the-lower-id per edge. That same index drives
the highlight records and the predictor's *Met before*.

Colour modes are the four the extract can carry honestly — rating, win rate, last season, rounds
played — plus **detected circuit** (label propagation on whatever is on screen, labelled by
commonest school and the quartile span of last seasons, exactly as `netBuckets` labels its
communities) and **school**. Opposition faced, recent form and NPDL region are bundle fields;
they are named as missing rather than faked.

Also added, from the repo's own table furniture: **ⓘ notes on every column** (verbatim where
`app2.js` has a literal, quoted from `PAGE-API.md` where the live page composes `D.notes`, and
saying so where the text only exists in the bundle), the **numeric range-filter popover** with
its count badge and *clear all*, **show 250 more / show all** on the row cap, and **swap sides /
clear both** on the predictor.

