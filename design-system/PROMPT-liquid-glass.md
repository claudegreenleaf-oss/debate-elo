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

This is an ambitious build. Five architecture decisions are already made. They
are not up for debate, but if one is wrong on contact with the code, say so in a
sentence and proceed with your fix.

## 0. The stack: a build, React at the edges, one file out

A build step is now allowed. **A single self-contained offline HTML file is still
required** — these are separate things, and a bundler with a single-file inlining
plugin (e.g. `vite-plugin-singlefile`) gives you both. Do not trade the deploy
story for the toolchain; the page must still work opened from disk with no
server.

React is allowed, and the right amount of it is **islands for the new chrome
only**:

- **React:** the command palette, the side panel, the column picker, the glass
  primitives. These are genuinely stateful — fuzzy search over 12,400 entities
  with keyboard navigation is miserable as string concatenation, which is what
  the page does today.
- **Not React:** the thirteen existing table and chart builders, `PAGE-API.md`'s
  documented globals, the store, the router. They work. Rewriting them buys no
  visible improvement and costs weeks of risk.

Virtualise the table with a **framework-agnostic** virtualiser (e.g.
`@tanstack/virtual-core`) so the vanilla tables get the row cap without being
rewritten. The seam between React chrome and vanilla content is deliberate — keep
it explicit and thin, one mount point per island, and do not let React creep into
the table code under this pass.

If you conclude mid-build that the seam is worse than committing either way, stop
and tell me rather than migrating the tables quietly. A full React migration is a
separate project with its own justification, not something to smuggle in under a
visual polish pass.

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

## 5. The animation is the material

This is the part I most want you to think hard about. Static glass is
glassmorphism — a 2020 blur with a border. What makes it *Liquid* Glass is that
it behaves like a physical lens under interaction. Four behaviours, in the order
they matter here:

**Morphing between shapes.** The single most distinguishing behaviour, and the
one everyone skips. The pill should *become* the palette — one continuous
surface changing shape — not fade out while a dialog fades in. Likewise a row
becoming the side panel. Use the **View Transitions API** with
`view-transition-name` on the shared surface; it went cross-browser mid-2025, so
it is available to you now. This is where most of the perceived quality lives.

**Lensing under interaction.** Refraction and the specular rim intensify on
hover and press, so the surface reads as flexing rather than as a state change.
Ties into the spec's `scale(.95)` press: the press and the lens are one gesture.

**A specular highlight that tracks motion.** On iOS this follows device
orientation; on the web it follows the pointer. One `pointermove` listener
writing two CSS custom properties, consumed by a radial-gradient — throttle to
`requestAnimationFrame`, and do not attach it per surface.

**Adaptive translucency.** The material responds to what is behind it as you
scroll: the pill contracts and its tint densifies as content moves under it. Do
this with **CSS scroll-driven animations** (`scroll-timeline` / `view-timeline`)
— Chrome/Edge 115+, Firefox 132+, Safari 18+, ~84% global support, and it runs
on the compositor with zero main-thread JavaScript. On a page that also has to
scroll a virtualised table at 60fps, that is not a stylistic preference.

For the rim itself, the technique that separates a real lens from a blur is
**chromatic aberration**: three `feDisplacementMap` passes at staggered scales,
each isolated to one channel with `feColorMatrix`, recombined with
`feBlend mode="screen"`. Pair with `feSpecularLighting` at tier 3. Isolate paint
bounds with `contain: strict` — this is specifically what protects INP when
rasterisation gets heavy.

Hard rules on motion:

- **Never animate a blur radius.** Animate opacity or transform, or cross-fade
  two pre-blurred layers. Animating `backdrop-filter` re-rasterises every frame.
- Anything that can run during scroll uses compositor-only properties.
- Every motion has a still state that is already correct. `prefers-reduced-motion`
  removes motion, never information.
- Motion must not push past the four-surface compositing budget. If a transition
  needs a fifth glass layer for 300ms, that is fine; a fifth permanent one is not.

## Prior art — read this before you invent any of it

I searched GitHub, read the technique writeups, and read the source of the best
one. **Adapt, don't reinvent.**

### Start here: port `rdev/liquid-glass-react` (5,739★)

The nicest-looking implementation on the web, and — this is the point — **the
effect contains no React**. Its `src/shader-utils.ts` is 134 lines of plain
class, canvas and maths with zero framework in it, and line 1 credits
`shuding/liquid-glass` as its source. React is the wrapper, not the effect.

The technique, confirmed from its source:

1. A signed-distance function for a rounded rect (`roundedRectSDF`), smoothstepped
   by distance to the edge, gives a per-pixel displacement field.
2. That field is written into canvas `ImageData` — **R = x displacement,
   G and B = y displacement** — and exported with `toDataURL()`.
3. The data URL is loaded by `feImage` and consumed by **three
   `feDisplacementMap` passes at staggered scales**, each isolated to one channel
   with `feColorMatrix`, then recombined with two `feBlend mode="screen"` steps.
   That channel split *is* the chromatic aberration at the rim.
4. `feComponentTransfer` builds an edge mask; `feGaussianBlur` softens the
   recombination; the element itself carries
   `backdrop-filter: blur() saturate()`, a `mix-blend-mode: screen` specular
   layer, and a `box-shadow` for depth.

Two things to carry across with it:

- **Firefox has to be handled.** The repo simply nulls the filter out
  (`filter: isFirefox ? null : url(#id)`). Firefox is a tier-1 fallback case
  here, not an afterthought — it gets frost, not lensing.
- **The displacement map is an O(w×h) JS loop producing a data URL.**
  Precompute one per surface *size* and cache it. Regenerating it on pointermove
  will destroy the frame budget. The pointer moves the specular highlight and the
  filter's `scale`, never the map.

**Also directly adaptable — vanilla CSS/SVG/JS:**

| Stars | Repo | Why |
|---|---|---|
| 1,088 | `shuding/liquid-glass` | Copy-paste Liquid Glass shader with SVG. Vanilla, no deps. Start here. |
| 814 | `lucasromerodb/liquid-glass-effect-macos` | Pure HTML/CSS macOS-style demo |
| 786 | `naughtyduk/liquidGL` | Ultra-light glassmorphism, deliberately small |
| 730 | `archisvaze/liquid-glass` | Interactive iOS 26-style demo for the web |
| 621 | `dashersw/liquid-glass-js` | Glass effects library, vanilla |
| 224 | `deepika-builds/liquid-glass` | Real refraction via SVG displacement, one file, zero dependencies |
| 80 | `nikdelvin/liquid-glass` | Aims at pixel-perfect iOS 26 using only CSS and SVG filters |
| 0 | `dpawlikowski/liquid-glass` | Pure CSS+SVG with chromatic aberration, no WebGL or canvas. Unvetted — read it, don't trust it. |

Since React is now on the table, `liquid-glass-react` can be used **as a
dependency** for the chrome islands rather than ported by hand — read its source
either way, because you need to understand the filter chain to tune it, and
because its Firefox path and its displacement-map caching are decisions you now
own.

**Reference only — wrong platform, right ideas:**

| Stars | Repo | Why |
|---|---|---|
| 2,409 | `AndrewPrifer/liquid-dom` | Refracts the live DOM |
| 546 | `iyinchao/liquid-glass-studio` | WebGL2/WebGPU, the highest-fidelity recreation. Use it to calibrate what the material *should* look like, then get as close as CSS+SVG allows. |
| 462 | `samasante/liquid-glass` | Headless lens refracting live DOM in Safari |

**Technique writeups** — the first is the deep one:

- `kube.io/blog/liquid-glass-css-svg/` — refraction with CSS and SVG, properly explained
- `blog.logrocket.com/how-create-liquid-glass-effects-css-and-svg/`
- `medium.com/ekino-france/liquid-glass-in-css-and-svg-839985fcb88d`
- `glass.outpacestudios.com` — live reference to compare against

**Visual inspiration**, for the simplification half of the job as much as the
glass: [dribbble.com](https://dribbble.com) (search "liquid glass dashboard",
"data table UI"), [webdesignerwall.com](https://webdesignerwall.com),
[cssnippets.shefali.dev](https://cssnippets.shefali.dev),
[freefrontend.com/css-liquid-glass/](https://freefrontend.com/css-liquid-glass/),
[codefronts.com/design-styles/css-liquid-glass/](https://codefronts.com/design-styles/css-liquid-glass/).
Look at these for the *feel* of a calm, uncluttered analytical surface — then
throw away anything that costs a fact. Most Dribbble data-table concepts show
nine rows of fake data and would collapse under twelve thousand real ones.

State what you took from where. If you pull a displacement-map recipe or a
filter chain from one of these, say so in a comment next to it.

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
- `make_page.py` and `manifest.json` stay the assembly layer. If a bundler now
  produces the JS, the manifest still declares what goes in and the Python still
  emits the final file — do not scatter the build across two systems that both
  think they own the output.
- No CDN and no webfont at runtime. Dependencies are bundled, not fetched. The
  output opens from disk with no network.

## Verify by rendering

The build succeeding proves nothing. Playwright and Chromium are installed.
Build with `python3 tools/make_page.py data/bundle.json <out>.html`, then
screenshot, capture console errors, and read computed styles.

Minimum coverage:

- Debaters light and dark, at the top and scrolled
- The side panel open over a scrolling table
- The command palette open, and mid-query
- The column picker open
- **The pill→palette morph mid-transition**, and the row→panel morph
  mid-transition. Capture these as short traces or stepped frames — a still of
  the end state proves nothing about the animation, which is the part I care
  most about.
- Frame time during the morphs, and during a pointer sweep across a glass
  surface with the specular highlight tracking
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
   flat, the row cap you landed on, the seven columns you chose, and which prior
   art you adapted.
4. Updated preview cards in `design-system/`, plus new ones for the palette,
   pill, side panel and column picker. Tell me if the Claude Design project
   needs a redeploy.

Show me screenshots before committing. Where a call is genuinely mine — how far
the pill floats, how strong the backdrop is — make it, ship it, flag it. Don't
stop to ask.
