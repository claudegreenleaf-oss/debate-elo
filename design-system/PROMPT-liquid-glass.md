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

I searched GitHub and the CSS-technique writeups so you don't have to. **Adapt,
don't reinvent** — but mind the constraint that rules most of it out: this page
is a single self-contained offline file with no build step, no modules and no
libraries. React and WebGL implementations are *reference only*.

**Directly adaptable — vanilla CSS/SVG/JS:**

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

**Reference only — wrong platform, right ideas:**

| Stars | Repo | Why |
|---|---|---|
| 5,739 | `rdev/liquid-glass-react` | The most-starred web implementation; the technique is worth reading |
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
