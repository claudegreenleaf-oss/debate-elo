# Debate Elo — Design System

This is the design system for the **NPDL Parliamentary Debate Elo explorer**: a
single self-contained HTML page (no build step, no framework, no network) that
publishes Elo and Glicko-2 ratings for US high-school parliamentary debate,
built from every NPDL-sanctioned tournament on Tabroom.

It is derived from the Apple web design specification at
`getdesign.md/design-md/apple/DESIGN.md`, adapted for a dense analytical tool
rather than a photography-first marketing site.

---

## What the product actually is

Thirteen tabs over ~12,400 debaters, ~700 schools, ~400 tournaments and ~8,300
judges. The dominant surface is **the sortable table** — up to eighteen columns,
thousands of rows, every figure carrying an uncertainty band and a rank. After
that come charts (rating trajectories, small multiples, a diverging
school-vs-school matrix, a force-directed partnership graph), a head-to-head
predictor, and one genuinely prose tab explaining the model.

There are no product photographs. There is no marketing copy. This matters,
because it is the reason three of the source spec's rules could not be taken
literally — see *Deviations* below.

---

## The three rules that govern everything

**1. One blue means "interactive", and nothing else does.**
`--accent` (`#0066cc` light, `#2997ff` dark) is the only colour a control may
use to say it is a control — links, sort marks, the selected tab, focus rings,
the primary button. Nothing else on the page is permitted to use it for that.

**2. Data ink is a separate, scoped palette.**
Eight categorical hues (`--d0`…`--d7` plus `--dx` for the long tail), the
semantic pair `--good`/`--bad`, and `--accent2` for annotation. These encode a
*result* — a win, a region, a peak — and may never signal interactivity. This is
the split that lets the system honour "never introduce a second accent colour"
while still colouring a chart, and it is what Apple itself does in Health and
Screen Time.

**3. Nothing sets a literal value.**
No component file contains a hex code, a raw radius, a bare duration, or an
ad-hoc font size. Everything routes through `styles.css`. Re-skinning the
product is editing one file.

---

## Structure

The live implementation lives in `tools/page/` in the repo and is assembled by
`tools/make_page.py` from `tools/page/manifest.json`:

```
foundations/   tokens, data-ink, base, type, responsive
chrome/        masthead, frosted tab bar, panels
components/    tables, stat-grid, controls, chart, chips, status, tooltip, dialog
features/      search, h2h, tournaments, network, circuits, rivalries,
               eras, methodology, feedback, keyboard
panels/        the markup for the two tabs that have static markup
```

Load order is **foundations → components → features → overrides**, so a feature
may override a component and the responsive layer wins over everything.

`manifest.json` is the single source of truth for the tab bar, the panel
sections, the stylesheet order and the script order. Setting a feature's
`"enabled": false` removes its tab, its panel and its stylesheet together — no
other file has to be touched.

---

## Deviations from the source spec

Each of these is deliberate, and each is marked in the CSS where it occurs.

| Spec rule | What this system does instead | Why |
|---|---|---|
| Body is 17px/1.47, never below | UI baseline is 15px; 17px/1.47/-0.374px is applied through `.prose` where there is genuinely prose | 17px on a twelve-thousand-row table is unreadable. The rest of the ramp is followed exactly. |
| No hover state documented | Row hover, header hover, crosshair hover are all specified | Hover is how you track one line across eighteen columns. On a marketing page it is decoration; here it is the interaction. |
| Exactly one shadow, on product renders only | One shadow token, spent on floating layers (the filter popover, the autocomplete, the methodology tooltip) | There are no product renders. Depth otherwise comes from surface alternation and `backdrop-filter`, as the spec prefers. |
| Never a second accent colour | One interactive blue; a separate scoped data palette | A chart with one hue cannot encode a category. See rule 2 above. |
| Breakpoints at 419/640/735/833/1023/1068/1440 | 620 and 380 | No hero art to re-crop. The real constraint is the width at which a table stops fitting. |

---

## Known-sharp edges

- **`backdrop-filter` must not go on `<th>`.** It applies per *cell*, so a
  sixteen-column header becomes sixteen backdrop layers over a table thousands
  of rows long, and Chromium drops the entire tbody trying to composite it. The
  frost belongs to `nav`, which is one element.
- **Ask for SF Pro via `-apple-system`, not by name.** Naming `"SF Pro Display"`
  first binds to the static OTFs if the user installed them from Apple's
  developer downloads, which loses optical sizing and renders textless in some
  engines. `-apple-system` *is* SF Pro on Apple platforms and switches Text →
  Display at 20px on its own, which is exactly the threshold the spec asks for.
- **Table headers stick inside `.scroll`, not to the viewport**, because
  `.scroll` has `overflow-x`. Their `top` is `0`, not an offset below the tab
  bar.
- **`overflow-wrap: anywhere` collapses column min-content width.** It is what
  let a fixed-layout table squeeze "Shannon Bonet" into "Shann / on Bonet". Use
  `break-word`.

---

## Where to take it next

Things the live page does not yet have a designed answer for, in rough priority:

1. **Per-column width intent.** The shared table builder now emits a
   `<colgroup>`, defaulting to 76px numeric / 150px text. Real per-column widths
   (region wants ~80px, best-break ~90px, name ~200px) would cut the horizontal
   scroll substantially.
2. **Form validation states.** The source spec lists these as a known gap and
   the feedback form invented its own. Worth designing properly.
3. **Empty and loading states** beyond the two that exist (`tr.empty`,
   `.working`).
4. **A dark-mode pass on the eight categorical data hues.** They were checked
   against both surfaces individually but never as a set.
5. **The 44×44px touch-target rule** — the spec's minimum. Several icon buttons
   in the masthead are currently smaller.
