# Prompt — the Liquid Glass build

Paste everything below the rule into a fresh Claude Code session at the repo
root (`~/Code/THOMAS/Debate Elo`). Assumes `58442bc2` is in place.

---

Read `design-system/readme.md` in full before touching anything. It specifies
the glass layer already — four material layers, three tiers, the tint's contrast
floor, where glass may and may not go, the four-surface budget, the required
fallbacks — and it records two traps that will bite this work specifically.
Treat it as the brief. Implement it; push back in a sentence if something in it
is wrong, then keep going.

This is an ambitious build. Four architecture decisions are already made. They
are not up for debate, but if one is wrong on contact with the code, say so in a
sentence and proceed with your fix.

## 1. Glass is made of the dataset

An ambient backdrop sits fixed behind the entire page: the partnership network,
drawn very faintly and drifting slowly. Glass refracts real data.

- Precompute the layout **once** — reuse the stored network layout if there is
  one — draw it to an offscreen canvas, and drift it with a `transform`. Do not
  run a force simulation behind the page. Ever.
- ~4% opacity on light, a little more on dark. It must be felt, not seen: if a
  reader notices it as a picture rather than as texture, it is too strong.
- It stops entirely under `prefers-reduced-motion`, and disappears under
  `prefers-reduced-transparency`.

Note the interaction with layout, because it decides whether any of this reads:
content surfaces are opaque, so glass overlapping a table refracts *the table*,
which is correct. The network only shows through in the gutters and margins.
**This is why the simplification below matters** — the whitespace you win by
deleting borders is the surface the material lives on. Treat generosity of
margin as a glass requirement, not a taste preference.

## 2. Navigation: a floating glass pill plus ⌘K

Five primary tabs in a floating glass pill. The other eight move into a command
palette on ⌘K / Ctrl-K that searches **tabs and entities together** — typing
"riv" offers the Rivalries tab, and typing a name offers debaters, schools,
tournaments and judges.

- Primary five: Search, Debaters, Head to head, Network, Methodology. Everything
  else is palette-reachable, and the pill gets an overflow affordance.
- The palette is the page's new front door. It subsumes the existing `/` search
  focus and should feel instant against 12,400 debaters — index once, reuse.
- Keep the existing hash routing working: `TABS` still comes from
  `manifest.json`, and a link to any tab must still resolve. Extend the router,
  do not replace it.
- `?` still opens the keyboard sheet, and it needs to document the palette.

## 3. Tables: seven columns, eleven behind a glass picker

Default to rank, debater, school, Elo (with its uncertainty band and round
count), signal, form, last season. The other eleven go behind a glass column
picker, persisted per table through the existing `store` helper.

This is disclosure, not removal — every fact stays reachable, and the seven that
remain keep everything currently stacked beneath them. The shared `table()`
builder in `app2.js` already emits a `<colgroup>`; give the column specs real
per-column width intent while you are there, and the horizontal scroll should
mostly disappear at desktop widths.

## 4. Detail: a glass side panel, not a modal

A row opens a glass sheet sliding in from the right. The table stays visible, so
you can click down a leaderboard and compare without losing your place — that is
the point of the change, so do not let the panel cover the identity columns.

The existing `dialog` and everything `dl-body` renders should move into it. Keep
a real `<dialog>` underneath for the keyboard sheet and anything genuinely modal.
Escape closes, focus is trapped while open, focus returns on close.

## The simplification brief

The page currently reads as a stack of bordered boxes — box inside box inside
box. I want a few calm surfaces floating over content, with density completely
intact. Fewer visible containers, not less information.

- **Kill the box-in-box nesting.** `.scroll` inside a panel inside `.wrap`, each
  with a hairline, is three borders describing one thing. One surface owns the
  edge.
- **One border weight, one hairline colour.** Audit what actually varies and
  delete the rest.
- **Reduce the eyebrow density.** Mono-uppercase micro-labels appear at four
  sizes in a dozen places. One treatment, used less.
- **Spend the recovered space on margin**, per decision 1.

## Non-negotiable

**Information accessibility is preserved.** Every figure keeps its uncertainty
band, rank band and round count. Nothing gets rounded, truncated, hidden behind
a hover, or encoded by colour alone. Figures stay tabular. Density stays. If
simplifying would cost a fact, don't — tell me instead.

Text over glass must clear 4.5:1 body / 3:1 large against a **worst-case**
backdrop, computed both ways, not eyeballed. Blur is not contrast; the tint's
opacity is what carries it.

Everything reachable by keyboard, and the palette and side panel must be
announced properly — this build adds two new interaction surfaces and both are
easy to get wrong for a screen reader.

## Performance

Cap and virtualise the table body aggressively. That is sanctioned, and it is
what buys the compositing budget for the glass. Optimise excessively: virtualise
or page rows, `contain: paint` every glass surface, hold the four-surface
budget, never animate a blur radius, keep glass off anything that repeats.

Measure it. Before/after on: time to interactive on Debaters, frame time while
scrolling it, frame time with the side panel open over a scrolling table, and
composited layer count. **If glass costs more than it earns on a surface, leave
that surface flat and tell me.** I would rather have four surfaces that sing
than nine that stutter.

## How to work

The structure is modular — use it rather than working around it.

- `foundations/tokens.css` is the only place a value is defined. `--glass-*`
  goes there.
- Glass belongs in `chrome/` and in the components that float — dialog/side
  panel, the popovers, tooltip, chart readout. It does not belong in `tables`,
  `stat-grid`, or any `features/*` content surface.
- New surfaces get their own files: `chrome/palette.css`, `chrome/pill.css`,
  `components/side-panel.css`, `components/column-picker.css`,
  `foundations/backdrop.css`.
- `manifest.json` drives the build. Make the glass layer and the ambient
  backdrop manifest-level switches, not commented-out CSS.
- Keep every flat definition intact underneath its glass rule, so the fallbacks
  are real rather than an afterthought.
- The page stays a single self-contained offline file. No CDN, no webfont, no
  build step beyond `make_page.py`.

## Verify by rendering

The build succeeding proves nothing. Playwright and Chromium are installed.
Build with `python3 tools/make_page.py data/bundle.json <out>.html`, then
screenshot, capture console errors, and read computed styles.

Minimum coverage:

- Debaters light and dark, at the top and scrolled
- The side panel open over a scrolling table
- The command palette open, and mid-query
- The column picker open
- Methodology, for the prose surface
- 620px and below
- `prefers-reduced-transparency`, `prefers-contrast: more`,
  `prefers-reduced-motion` each forced — glass collapses to opaque, backdrop
  stops, **no layout shift**
- Computed contrast of text over glass against black and white backdrops

Re-read *Known-sharp edges* before you touch `th` or the font stack. Both traps
in there were found by rendering the page, not by reading it.

## Deliverable

Working code on a branch, plus:

1. Before/after screenshots of everything above.
2. The performance numbers, including anything you left flat and why.
3. A note in `design-system/readme.md`: what shipped at which tier, what stayed
   flat, the row cap you landed on, and the seven columns you chose.
4. Updated preview cards in `design-system/`, plus new ones for the palette,
   pill, side panel and column picker. Tell me if the Claude Design project
   needs a redeploy.

Show me screenshots before committing. Where a call is genuinely mine — how far
the pill floats, how strong the backdrop is — make it, ship it, flag it. Don't
stop to ask.
