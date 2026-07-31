# NPDL page — full request backlog

## DATA CORRECTNESS
- [x] D1  School names messed up -> canonicalise against NPDL school directory (+regions)
- [x] D2  83 tournaments with debates but 0 debaters -> link entries via school rosters
- [x] D3  Consolidate duplicate profiles (same name) now schools are canonical
- [x] D4  Same full name, DIFFERENT schools: if they never both attend any tournament, same person
- [x] D5  Nobody should be "unranked" — everyone gets an Elo rank

## FORMATTING
- [x] F1  Cells wrap to next line; columns never resize
- [x] F2  No text overflows its box
- [x] F3  Competitive numbers show rank beneath (respecting season toggle)
- [x] F4  Clear visual sort direction indicators
- [x] F5  Consistent decimals — 170 renders as 170.0
- [x] F6  Remove AI-ish filler text
- [x] F7  Customisable palette + randomise
- [x] F8  Visual flourish / click animations
- [x] F9  Titles (ATGM/GM/IM/FM/CM) with icons beside names

## FEATURES
- [x] X1  Front page = universal fuzzy search, per-type fonts, debaters first, Enter -> top hit
- [x] X2  Global season toggle, persisted across everything
- [x] X3  Head-to-head moved to its own tab
- [x] X4  Debater page: ratings, per-round +/- Elo, sort best/worst, breaks, seasons
- [x] X5  Rating-over-time graph per debater per match
- [x] X6  Network view of who played and beat whom
- [x] X7  School page: best debaters, debaters by year, mean rating over time, more metrics
- [x] X8  Judge page: outround dissent %, most-faced teams for/against (>20 rounds),
          speaker-point histogram, tournaments judged, biggest Elo-swing rounds, gov/opp %
          (paradigm NOT possible — login-gated)
- [~] X9  Tournament page: prelim explorer, biggest Elo gains/losses and an
          outround bracket with upsets are DONE. Pre-tournament odds for
          upcoming events are NOT: they need an entry list before results
          exist, and that page is behind Tabroom's login.
- [x] X10 More rating systems than Glicko-2, each with a hover tooltip; Glicko off main screens
- [x] X11 Advanced search/filter with numeric ranges
- [x] X12 Richer stats for schools / judges / tournaments

## ANSWERED
- Q1 Spread ratings wider? Only ~11% is justified (Platt slope 1.109); more would decalibrate.
- Q2 Judge paradigms: login-gated, cannot fetch.

## STILL OPEN
- X9b Odds for tournaments that have not happened yet. Blocked: entry lists for
      future tournaments live on fields.mhtml, which requires a login.
- 119 same-name debaters remain unmerged because they shared a tournament, which
      is the one signal that proves two people are distinct. Left alone on purpose.

## ROUND 2 (overnight fixes)
- [x] Team Elo rated as its own competitor, not the mean of two members;
      a "together" column shows pair minus member-mean (median -6, range -383..+321)
- [x] Tooltips clamped inside the viewport; graph tooltip wraps instead of overflowing
- [x] Search: prebuilt index + debounce, was rescanning 12.5k names per keystroke
- [x] Column widths locked (table-layout: fixed)
- [x] Best/worst rounds ranked by the opponent's rating that day, not raw delta,
      and the opponent's Elo at the time is shown; raw swing kept as its own sort
- [x] Judge histogram: empty bins dropped, counts printed above bars
- [x] Voted-for/against merged into one top-5 table with name, award, Elo and "5-4"
- [x] Lists shortened everywhere with "show all"; judge tournaments sorted by field strength
- [x] Rating graph: season divider lines and a labelled peak rule
- [x] Award marks redrawn (laurel/rosette for titles, bar steps for longevity)
- [x] Network rewritten: every debater, force-directed, area = rounds,
      colour = rating, pan/zoom, labels on zoom
- [x] `npdl_elo serve` runs it on localhost so the local copy carries everything
- [x] Retuned on the corrected dataset (validation 0.63129 -> 0.63091)

## STILL OPEN
- X9b Odds for tournaments that have not happened yet - blocked, entry lists are
      behind Tabroom's login.
- The shareable copy is trimmed to fit 16 MB (full history for debaters with 6+
      rounds). The localhost copy is complete.

## ROUND 3
- [x] Search rebuilt on a bigram inverted index + character bitmask; identical
      scores to the old scan over 476 queries, 10-18 ms -> 0.08-2.4 ms, debounce removed
- [x] seasonRankOf was a linear scan inside a per-debater loop: picking a season
      froze the page for 1.85 s and the h2h picker paid it per keystroke. Now 14 ms
- [x] Table filters use a cached lower-cased haystack and coalesce redraws per frame
- [x] Page declares <meta charset="utf-8"> — served locally it decoded as
      windows-1252 and every en-dash, +/- and middot was mojibake
- [x] Network is three-dimensional: orbit, pan, dolly, perspective, depth fog,
      painter's-algorithm draw order via an O(n) counting sort
- [x] No two spheres intersect. Springs leave overlaps, so a relaxation pass
      separates every pair afterwards; verified by brute force over 5M sampled
      pairs at 12,569 nodes (0 intersections), and the count is shown in the UI
- [x] Layout no longer detonates: spring force is divided by sqrt(degree) and no
      node moves more than one grid cell per step. It was reaching radius 7e10
- [x] Highlighting a debater greys the whole field, keeps their opponents in
      colour, brightens the connecting lines and names them

## MEASURED, NOT A BUG
- The fixture graph has no strong community structure to draw. A sweep over
  spring/repulsion/centring moved mean-edge-length-over-mean-pairwise-distance
  only between 0.374 and 0.497, and same-school pairs sit at ~0.56 of a random
  pair in every setting. It looks like a ball because at mean degree 42 it is
  one. Packing tighter smears even that (edge/all 0.38 -> 0.71), so the layout
  sits at the knee: ~6% of the volume filled.

## ROUND 4
- [x] Network edges weighted by how many times a pair actually met: the spring
      pulls w times as hard and its rest length shrinks by sqrt(w), so repeat
      opponents sit closer. A rematch also draws as a heavier line when someone
      is highlighted.

### What the weighting actually does (measured, and worth knowing)
Raw aggregate distance is NOT monotonic in meeting count — 1x 47.6, 2x 42.7,
3x 44.3, 4+x 48.3. That is Simpson's paradox, not a broken model. Pairs that
met once average 86 opponents each; pairs that met 4+ times average 207. Repeat
opponents are overwhelmingly the busiest debaters, and a debater pulled by 400
ties sits near the centroid of all of them, far from any one.

Within bands of opponent count the effect is clean and large:

    opponents   1x     2x     3x     4+x
    0-20       44.8   33.8   26.8    -
    20-50      45.7   34.0   28.6   24.7
    50-120     49.5   42.0   37.3   31.4
    120+       55.8   51.7   52.9   50.8

The top band is flat: someone with 120+ distinct opponents cannot be dragged
next to any of them without tearing them away from the other 119. That is a
property of the graph, not a tuning failure.

---

# ROUND 5 — engine rework (2026-07)

The brief was "the ratings are fine in aggregate and suspect at the top". The answer
turned out not to be a better model. Full account in `docs/HANDOFF.md`; this is the
index.

## Shipped

- [x] **The displayed rating is now a five-parameter Elo.** Costs 0.0106 nats against
      the elaborate version (~7.6% of all available headroom) and was chosen anyway,
      because the elaborate version's leaderboards were rejected on inspection.
- [x] **The elaborate model survives for head-to-head only** (`elo_params_predict.json`,
      0.6188, calibration 1.14×). Forcing the hybrid onto simple Elo breaches the 1.20×
      ceiling at 1.35×, so the split is load-bearing.
- [x] **`peak_elo` was wrong for everybody** — a running maximum kept every high draw of
      noise, ~80 points above what it claimed to measure, flat across experience.
      `peak_window=8` fixes it; title cutoffs re-derived to preserve populations exactly.
- [x] **Data fixes**: 167 partnership labels in the school field → 0; 189 surname-only
      names wrongly marked certain → 0; 3,031 debaters whose rating exceeded their own
      peak → 0; `inseparable_partners` (1,132) published so permanent ties are
      explainable.
- [x] **Search**: 38,355 entities (elimination rounds and Tabroom entry codes are now
      searchable). Recall@1 34.1% → 41.9%, typo tolerance 0% → 72%. 0.872 MB of bundle.
- [x] **A learned ranker** at 82.8% recall@1 vs 59.0% hand-tuned on unseen entities.
- [x] **Natural-language questions** (`python -m npdl_elo ask`), 95.9% held-out slot
      accuracy over a 782-question suite.

## Built, measured, rejected — kept runnable, do not delete

- [~] Batch time-dynamic Bradley-Terry. Beat the online rating on a fair test
      (0.62913 vs 0.63177); its **lists** were rejected on inspection.
- [~] Conformal peak bound. Honest coverage (93.2–96.9%), ranks worse than a
      miscalibrated Laplace bound.
- [~] Elite-weighted arbiter, cross-era drift bands, chained equating.
- [~] Five embedding models. The best gained +1.47 points against the buggy parser and
      −0.09 against the fixed one — it was compensating for bugs worth ~+7 points.

## Findings that outlived the models

- The elite ordering is **barely reproducible in any model**: split-half rank correlation
  over the top 100 runs +0.02 to +0.25 against a possible 1.0. The original complaint is
  correct and nothing tried here fixes it.
- **Discounting a rating by its uncertainty becomes ranking by attendance** — pushed hard
  enough to make the order reproducible it correlates +0.93 with round count while
  accuracy collapses. This is why the shipped list has no uncertainty term.
- **The prediction engine has always been overconfident** (worst bucket 1.36–1.38×); the
  elaborate rating was masking it in the blend.
- **Regional scale is pinned by region SIZE, not cross-over density** (correlation with
  anchoring: +0.015). The README's old caveat was aimed at the wrong variable.

## Still open

- `direction` slot accuracy 90.1% (n=583) — the weakest, now measurable.
- `elo_se` / `elo_rel` were characterised on the elaborate engine; absolute values are
  provisional. `elo_lcb` has R² = −5.1 and is deliberately not in the bundle.
- Real query logs would let the learned ranker's prominence weight be fitted rather than
  clamped.
- Round- and tournament-level executors in `ask.py` are thin.

## Decided, do not re-litigate

- Ascending person-level queries ("worst debater in 2020") return named rows.
- The simplified rating stays, despite being fourth on its own accuracy table.
- 119 same-name debaters remain unmerged — sharing a tournament is the one signal
  proving two people are distinct.
