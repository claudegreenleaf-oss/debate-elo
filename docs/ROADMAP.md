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
| 1.27 | Middle-school tournaments to their own list | partly 1d477120 (engine/data done: `tournaments.level`, separate rating pass into `ms_debater_ratings`/`ms_tournaments`, `bundle-ms.js`; no Middle School tab/nav yet - UI-owned) |

## Wave 2: expansion (agreed 2026-09-17)

| # | Item | Status |
|---|------|--------|
| 2.1 | Weekly automated refresh, rebuild, verify, deploy (Monday 06:00 Pacific on a6000-box) | todo |
| 2.2 | "Last weekend" recap per tournament: upsets, movers, breakout novices, school results | partly f11c7d96 (engine data in results[tid].recap; UI not wired) |
| 2.3 | Round-by-round scouting: opponent lookup with win probability, records, side bias, history | partly f11c7d96 (engine export done: formula + params, gov/opp records, per-partnership rating, history already had opponent ids; UI not wired) |
| 2.4 | Judge profiles: speaks generosity, side lean, panel splits, schools seen | done cd589659 |
| 2.5 | Development curves: percentile at the same round count, on the trajectory chart | partly f11c7d96 (curves + debaters.curve_pct shipped; trajectory-chart UI not wired) |
| 2.6 | Motion archive: search, gov win rate by category, who debated it | partly cd589659 - Tabroom carries no motion text at all (verified); built instead from a one-time capture of the NPDL's public Airtable sheet, but tournament/entry matching only reaches 23 of 447 sheet rows, so rating-expected skew is sparse - see site/README.md |
| 2.7 | Tournament simulator: field in, break probabilities and expected seeds out | done b53d3323 |
| 2.8 | Rivalries and Circuits generated from the live bundle and wired in | done f8119699 (bundle-riv.js 197 KB, under boot budget; bundle-circ.js 1.3 MB, over it - still eager pending a UI-side on-demand fetch, see site/README.md) |
| 2.9 | School view: program strength over time, novice-to-varsity retention | partly f7c347fb (data done: `school_series` extended with rounds, max rating, elim appearances, novice retention/conversion, best team; no School Program UI view yet) |
| 2.10 | Playstyles: style matchups from the multidimensional Elo | dropped: no held-out gain (b53d3323) |
| 2.11 | NPDL points projection from Tabroom data, verified against past sheets | partly 268a7676 - engine, materialised tables and bundle done, and a three-level forensic reconciliation against the league's own workbook. Level 1 (tournament tab, joined by tourn_id): 2025 open field 78.6% to 97.1%, N/JV field 89.7% to 94.9%, AFS 70.0% to 91.4%. Level 2 (new tool, `tools/verify_npdl_rows.py`, per team per tournament): 2025 calc_points 88.8% of joined rows, 2024 76.7%. Level 3 (season totals): 2025 exact agreement 37% to 56.1%. Seven systematic causes fixed with a real tournament as fixture for each: published-results field size, NYPDL's novice bracket inside the open event, CHSSA league routing, XXI.5.C walkover direction and size, prelim byes and forfeits, the TOC break penalty, and two eligibility gates firing on absent data. Short of the 95% bar, so `npdl_rank` ships null and `npdl_points_verified: false` still gates the bundle; the residual is written up cause by cause in docs/npdl/README.md under "Verification status" |
| 2.12 | Schedule planner: expected points and field per upcoming tournament | done 14fda086 |
| 2.13 | Partner optimizer from the synergy model | done b53d3323 (ships on individual ratings; synergy measured as noise) |
| 2.14 | Rising-team tracker: rating velocity this season | partly f11c7d96 (movers bundle key + validated velocity metric shipped; UI not wired) |
| 2.15 | Share-ready links: path routes with worker-rendered preview cards | todo |
| 2.16 | Installable, offline-capable (service worker caching the data files) | todo |
| 2.17 | Judge-adjusted speaks | done cd589659 |
| 2.18 | Removal path: opt-out request honoured by a pipeline blocklist | done 3cae5b7a |
| 2.19 | Prediction model research: protocol, candidates, and a predictor beside the Elo | done 3bdd0ee7, generalisation and causal speaker points added since (ten-feature predictor beats a per-fold re-tuned Elo on all four rolling-origin folds by 0.014 to 0.019 nats, every CI excluding zero; ships as npdl_elo/predictor.py behind a coded ship gate) |
| 2.20 | LD, PF and policy to parli's hygiene; `--format` site build to `site/dist-<f>/`; per-format counts and top 25 | done 19868a30 |
| 2.21 | opencaselist rounds into `data/caselist.sqlite`, and a matcher onto Tabroom matches | done f9a81b94 |
| 2.22 | Topic calendar, date attribution and side skew per topic; `bundle-topics.js` | done a048ec56 |
| 2.23 | Independent re-derivation of the per-topic counts, and a diff | done, `tools/verify_topics.py`, 75 checks green |
| 2.25 | Retune `data/ld/elo_params.json`: the shipped `side_adv` of -10 is about 15 Elo points stale, so every LD win probability is biased | todo, found by 2.22 |

Rows 2.20 to 2.23 are planned in `docs/FORMATS.md`.

## Resume here (written 2026-09-17, end of session)

Live site = wave 1 (Worker version ffd97731, branch `debate-elo` at 8bb0d19d).
Branch `elo-wave2` holds every finished wave-2 engine package merged and green
(1,039 tests) but NOT deployed: its build fails 6 of the site verifier's
methodology-screen checks (milestone counts 420/1035/2078 vs the oracle's
414/1012/2000, the se-fit formula text, the reliability points and the signal
ceiling 0.65 vs 0.61). Diagnose before deploying: the counts smell like the
middle-school split (the bundle's milestone counts include people the main
pool no longer rates) and the ceiling like the predictor's numbers reaching
the methodology text. Everything else in that build verifies.

Still open on their own worktree branches (not merged):
- S0 section plugin architecture (`site/sections/`): DONE on branch
  worktree-agent-a47a2ff8fd5426a22 (commits 8d2c2fbb, 6ee415b2; 955 tests,
  77/77 verifier, boot payload 15.7 to 14.4 MB raw), NOT yet merged into
  elo-wave2 (expect conflicts in site/build.py and site/build_data.js with
  the unified lazy lists; node --check afterwards). The site-side feature agents (recap and scouting,
  points and planner, curves/movers/motions/awards, simulator and pairing,
  school view and middle-school list, share links and offline) wait on it.
- 2.25 retune of the LD/PF/policy parameters, worktree agent-a17441bd072510532.
- 2.1 weekly automation (deploy/weekly.sh, gates, systemd timer), worktree
  agent-a2c6c0fc9ecced7eb, commit b0c0c6d1 plus an unfinished dry run; needs
  the Cloudflare token in ~/.config/debate-elo/env on the box before it can
  deploy on its own.
- 2.11 NPDL points: 88.8 percent per-row agreement on 2025-26, stays gated
  (npdl_rank null) until the residual identity gaps close; ship as a hybrid
  (official sheet number where it exists, projection elsewhere, both when
  they differ).
Box mirrors: ~/elo-wt/wave2 (the merged branch, DB and site built),
~/elo-wt/merge (wave 1 as deployed), ~/debate-elo (canonical, = wave 1).
