# Prompt — Liquid Glass pass on the Debate Elo explorer

Paste the block below into a fresh Claude Code session at the repo root
(`~/Code/THOMAS/Debate Elo`). It assumes commits `63976c1f` and `9017f599` are
in place.

---

Read `design-system/readme.md` first, in full. It is the design system for this
page and it already specifies the glass layer — the tiers, the tokens, the
contrast floor, the places glass may and may not go, the compositing budget and
the required fallbacks. Treat that section as the brief. Do not redesign it;
implement it, and push back in one sentence if something in it is wrong.

## What I want

Build the glass layer, and in the same pass simplify the visual landscape. The
page currently reads as a stack of bordered boxes — box inside box inside box.
I want it to read as a few calm surfaces floating over content, with the
information density completely intact. Fewer visible containers, not less
information.

Concretely, "simplify" means:

- **Kill the box-in-box nesting.** A `.scroll` inside a panel inside `.wrap`,
  each with its own hairline, is three borders describing one thing. Let one
  surface own the edge and let whitespace and type hierarchy do the rest.
- **Reduce the eyebrow density.** Mono-uppercase micro-labels appear at four
  sizes in a dozen places. There should be one eyebrow treatment, used less.
- **Fewer default columns.** The Debaters table ships eighteen and scrolls
  sideways. Pick the six or seven that carry the story, put the rest behind a
  column picker, and remember the choice. This is the single biggest legibility
  win available and it is a real design decision — make it and justify it.
- **One border weight, one hairline colour.** Audit what actually varies.

Non-negotiable: **information accessibility is preserved.** Every figure keeps
its uncertainty band, its rank band and its round count. Nothing gets rounded,
truncated, hidden behind a hover, or encoded by colour alone. Density stays.
If simplifying costs a fact, don't do it — tell me instead.

## Performance

You may cap and virtualise the table body aggressively — that is sanctioned, and
it is what buys the compositing budget for glass. Optimise excessively:
virtualise or page the rows, `contain: paint` the glass surfaces, hold to the
four-surface budget, never animate a blur radius, and keep glass off anything
that repeats.

Measure it. I want before/after numbers on at least: time to interactive on the
Debaters tab, frame time while scrolling it, and layer count. If glass costs
more than it earns on a given surface, leave that surface flat and say so.

## How to work

The structure is already modular — use it rather than working around it:

- `foundations/tokens.css` is the only place a value is defined. Add the
  `--glass-*` tokens there.
- Glass belongs in `chrome/` and in the specific components that float
  (`dialog`, `controls` popover, `tooltip`, `chart` readout). It does not belong
  in `tables`, `stat-grid`, or any `features/*` content surface.
- `manifest.json` drives the build. If glass is worth toggling, make it a
  manifest-level switch rather than commenting CSS out.
- Keep the flat definitions intact underneath. Every glass rule sits on top of a
  working opaque one, so the fallbacks are real and not an afterthought.

## Verify by rendering, not by building

The build succeeding proves nothing here. There is a working harness in this
session's pattern: `python3 tools/make_page.py data/bundle.json <out>.html`,
then Playwright + Chromium (both installed) to screenshot, capture console
errors, and read computed styles. Use it.

Check at minimum:

- Debaters tab, light and dark, at the top and scrolled
- The dialog open over a table
- The filter popover open
- Methodology, for the prose surface
- A narrow viewport (620px and below)
- `prefers-reduced-transparency`, `prefers-contrast: more`, and
  `prefers-reduced-motion` all forced on — glass must collapse to opaque with no
  layout shift
- Contrast of text over glass against a black and a white backdrop, computed,
  not eyeballed

Two traps are documented in `readme.md` under *Known-sharp edges* and both will
bite this work specifically. Re-read them before you touch `th` or the font
stack.

## Deliverable

Working code on a branch, plus:

1. Before/after screenshots of the surfaces above.
2. The performance numbers.
3. A short note in `design-system/readme.md` recording what shipped at which
   tier, what stayed flat and why, and what the row cap ended up being.
4. Updated preview cards in `design-system/` for anything whose appearance
   changed, and tell me if the Claude Design project needs a redeploy.

Show me the screenshots before committing. If a judgement call is genuinely
mine — how many default columns, how far the glass goes on the masthead — make
the call, ship it, and flag it rather than stopping to ask.
