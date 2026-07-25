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
