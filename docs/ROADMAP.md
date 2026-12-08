# Roadmap

Status of everything agreed on 2026-09-17. One line per item; the status column
is the source of truth and is updated in the commit that changes it.

Statuses: `todo`, `in progress`, `done <commit>`, `dropped <reason>`.

## Wave 1: reviewer fixes (2026-09-17), deployed 2026-09-17 evening as Worker version ffd97731

| # | Item | Status |
|---|------|--------|
| 1.1 | Season refresh tool with manifest invalidation (Harvard, Yale) | done 770732db |
| 1.2 | Weakly attached tournaments rule (fictional league) | done 770732db, refined in E1 |
| 1.3 | College tournaments out of the pool (35 dropped) | done E1 |
| 1.4 | Duplicate tournaments (Brown copy), World Schools, solo-entry events, wsdc parli | done E1 |
| 1.5 | Camps and junk names missed (SNFI, workshops, zstest) | done E1 |
| 1.6 | Peak without the final-rating lift; career peak >= season peaks | done E2 |
| 1.7 | All-time rank gate (30 rounds), floor unnumbered, competition ties | done E2 |
| 1.8 | Elo error bar on the population scale | done E2 |
| 1.9 | Notes and labels made truthful; jargon defined | done E2 |
| 1.10 | Bundle: updated date, no_roster, partial, lazy per-tournament results | done E2 |
| 1.11 | v_debater_rounds filtered like the engine | done E2 |
| 1.12 | NPDL sheet keys 2018/2019 swapped; phantom teams | done E2 |
| 1.13 | Docs describe the shipped engine | done E2 |
| 1.14 | Roster initials only in-season; name_certain sees through decoration | done E3 |
| 1.15 | Common-name merges blocked across 2-year gaps | done E3 |
| 1.16 | Stable synthetic ids | done E3 |
| 1.17 | School from surviving entries; forename, joke, truncated, state-split labels | done E3 |
| 1.18 | Junk names (asterisks, glued years, apostrophes) | done E3 |
| 1.19 | Phone layout: head to head, tables, palette, nav pill, tooltips | done e55c2648 |
| 1.20 | Safari glass, contrast, accessibility structure, theme persistence | done e55c2648 |
| 1.21 | Loading skeleton, async data, error state, 401 page | done e55c2648 |
| 1.22 | Deep links, back button, copy link | done e6cd41d8 |
| 1.23 | Peak/Elo labels, season ranks, provisional and tie display | done e6cd41d8 |
| 1.24 | Tournament results panel, newest first, developer notes removed | done e6cd41d8 |
| 1.25 | School roster, breadcrumbs, fuzzy filter, empty states, hidden empty sections | done e6cd41d8 |
| 1.26 | Landing page is Partnerships | done e6cd41d8 |
| 1.27 | Middle-school tournaments to their own list | todo (wave 2) |

## Wave 2: expansion (agreed 2026-09-17)

| # | Item | Status |
|---|------|--------|
| 2.1 | Weekly automated refresh, rebuild, verify, deploy (Monday 06:00 Pacific on a6000-box) | todo |
| 2.2 | "Last weekend" recap per tournament: upsets, movers, breakout novices, school results | todo |
| 2.3 | Round-by-round scouting: opponent lookup with win probability, records, side bias, history | todo |
| 2.4 | Judge profiles: speaks generosity, side lean, panel splits, schools seen | todo |
| 2.5 | Development curves: percentile at the same round count, on the trajectory chart | todo |
| 2.6 | Motion archive: search, gov win rate by category, who debated it | todo |
| 2.7 | Tournament simulator: field in, break probabilities and expected seeds out | todo |
| 2.8 | Rivalries and Circuits generated from the live bundle and wired in | todo |
| 2.9 | School view: program strength over time, novice-to-varsity retention | todo |
| 2.10 | Playstyles: style matchups from the multidimensional Elo | todo |
| 2.11 | NPDL points projection from Tabroom data, verified against past sheets | todo |
| 2.12 | Schedule planner: expected points and field per upcoming tournament | todo |
| 2.13 | Partner optimizer from the synergy model | todo |
| 2.14 | Rising-team tracker: rating velocity this season | todo |
| 2.15 | Share-ready links: path routes with worker-rendered preview cards | todo |
| 2.16 | Installable, offline-capable (service worker caching the data files) | todo |
| 2.17 | Judge-adjusted speaks | todo |
| 2.18 | Removal path: opt-out request honoured by a pipeline blocklist | todo |
