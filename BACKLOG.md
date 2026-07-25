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
