# NPDL points

`calculator.js` is the NPDL's own calculator, copied verbatim from
parliamentarydebate.org/calculator on 2026-09-17. It is the specification for
every NPDL-points feature here (roadmap 2.11, 2.12): port it, do not
reinterpret it, and test the port against the calculator's own arithmetic and
against the published season sheets in `data/cache/rank_<season>_*.csv`.

What it says, in prose (the code wins where they differ):

- **Tournament points** come from a table indexed by the combined open plus
  novice field size (rows at 10, 12, 14, 17, 20, 23, 28, 33, 39, 46, 55, 65,
  78, 92, 110, 130, 155, 184, 219 teams) and the elimination round reached
  (triples, doubles, octos, quarters, semis, finals, champion; column 8 is
  "did not break").
- **Minus a break-percentage penalty**: first elim size over OPEN field size;
  6 points below 4.8 percent, then 5, 4, 3, 2, 1, and 0 from 26.9 percent up.
- **Plus the number of prelims**, plus walkover adjustments (got walked over,
  walked over others, closeout).
- **Floored at the points of the lowest breaking team.**
- A team that did not break scores its prelim record instead.
- Zero if fewer than five schools attended, or the open field is under 10.
- A team that broke with a losing or even prelim record only scores if the
  elim it reached was inside the top third of the open field.
- **Team season total** = best five tournament scores weighted
  1.0, 0.9, 0.6, 0.3, 0.1.

`article-xxi-xxii.txt` is the governing text (League Rules, Article XXI
Rankings and XXII TOC qualification). The calculator implements XXI.2, 2.D,
2.E, 3, 5 and 7 for invitationals; the rules add what the calculator leaves
out, and these are DIFFERENT formulas, not adjustments:

- **NPDL TOC** (XXI.4.A): 2 points per prelim ballot won, 2 for breaking,
  4 per elim win, 2 for the championship, with the invitational break-percentage
  penalty.
- **CHSSA member-league tournaments** (XXI.4.B: CFL, GGSA, YFL, SVFL, CVFL,
  SCDL, TCFL, WBFL, CBSR, OCSL, SDIVSL): only the first three of the season,
  all rounds are prelims, only the first four rounds count, and the records
  score 2-1 = 2, 3-0 = 5, 3-1 = 4, 4-0 = 9.
- **CHSSA state qualifiers and OSAA districts** (XXI.4.C): alternate 4,
  qualifier 8, not counted toward TOC qualification and not before March 2.
- **Eligibility** (XXI.1): open division only, invitationals only, at least
  5 schools, 10 teams and 3 prelims; nothing in June to August or between
  December 24 and January 2; only two-person teams; the host must be a school
  program, a college program, a league of 5+ high schools or an urban debate
  league. Teams that forfeited two or more prelims do not count toward field
  size (XXI.2.A). Multiple open divisions are separate tournaments (XXI.6.C).
- **Prelim adjustments** in the rules (XXI.2.E: 7+ prelims +3, 6 prelims +1,
  4 prelims -3, 3 prelims -6) are what the calculator's free-form "number of
  prelims adjustment" input stands for.
- **Irregular formats** such as the NPDL Round Robin fall under XXI.6.E (no
  points unless the Board awards them ad hoc). Check the season sheet for how
  each such event was actually scored before assuming zero.
- Individual rank (XXI.8) is the team rank a debater would have had with one
  partner throughout; school rank (XXI.9) sums unweighted points, hybrids at
  half value.

`rankings-explanation.txt` is the NPDL's prose explanation of the reasoning.

## Verification status

`npdl_points_db.VERIFIED_AGAINST_NPDL_SHEETS` is **False**, so `npdl_rank`
ships null and the bundle carries `npdl_points_verified: false`. What follows
is the exact residual as of the 2026-09-17 reconciliation, measured by
`tools/verify_npdl_tournaments.py` (level 1), `tools/verify_npdl_rows.py`
(level 2) and `tools/verify_npdl_points.py` (level 3).

**Level 1, the tournament tab** (`rank_<season>_751701561_1.csv`, joined by
the tourn_id in its Results URL, so no name matching):

| season | open field | N/JV field | AFS | open elim field | prelims | break penalty |
|---|---|---|---|---|---|---|
| 2025 | 97.1% | 94.9% | 91.4% | 95.7% | 95.7% | 95.7% |
| 2024 | 82.0% | 89.2% | 78.0% | 100% | 100% | 98.3% |
| 2023 | 84.6% | 95.5% | 47.6% | 96.6% | 100% | 92.2% |

2025's open field was 78.6% before this pass. What is left:

- Two 2025 tournaments (SCDL Fall, CFL 1) publish no results table, and our
  real-ballot fallback is one team over the sheet at each. Nothing in the dump
  distinguishes the extra team.
- Two 2025 tournaments (NYPDL October OL, NYPDL January) have a first elim
  round whose rooms contain byes, and the sheet counts one team more than the
  dump records in it. This is what keeps the break-percentage penalty at
  95.7%, and it accounts for 27 per-team rows.
- 2024 is held back by Tabroom gaps rather than rules: CBSR 2 publishes 7 of
  the sheet's 33 entries and NYPDL November I-P 72 of 85.
- **2023's AFS column does not equal its own Open Field plus N/JV Field at 27
  of its 67 tournaments.** 2024 and 2025 are internally consistent at every
  tournament. This is a property of the 2023 workbook, and since base_points
  is looked up from AFS it is also why 2023's per-team agreement is low.

**Level 2, the per-team-per-tournament tab** (`rank_<season>_0_1.csv`, joined
by tourn_id plus canonical school and both surnames, falling back to a surname
pair unique at that tournament). 2019 to 2022 have no such tab.

| season | rows joined | result | base_points | walkovers | prelim/break adj | calc_points |
|---|---|---|---|---|---|---|
| 2025 | 76.4% | 95.0% | 91.2% | 100% | 96.4% | **88.8%** |
| 2024 | 69.5% | - | - | - | - | **76.7%** |
| 2023 | 74.3% | - | - | - | - | **26.9%** |

The join, not the arithmetic, is the ceiling. Of 2025's 371 unjoined rows, 263
are at tournaments where we scored no team at all (Tabroom published results
we could not ingest), 90 have no team of ours with those surnames, and 18 name
a tournament the NPDL's own tournament tab does not carry. Requiring a school
match as well would drop a further 377: `entries.school` is empty or a
coaching service's name ("ivy", "alannahdebates", "liangyiyouthl") often
enough that it cannot gate the join.

Among joined 2025 rows, the remaining 11.2 percent is: 36 rows where the NPDL
reads its own elim points table a row high for octos and doubles (they give 10
for octos at AFS 43 through 64, where the table gives 7 to 9; Q, S, F and C
agree with our port at every AFS band in both seasons), 27 from the elim-field
byes above, 16 where every component agrees but our XXI.3.B.2 points floor is
higher than theirs, and 14 XXI.4.C qualifier rows whose alternate-or-qualifier
role Tabroom does not record.

2024 additionally loses 68 rows to one disagreement: **the 2024 NPDL TOC did
not apply the break-percentage penalty its own 2025 tab applies and XXI.4.A
requires** ("Break percentage penalties shall be the same as for
invitationals"). The engine follows the article and the current season, so it
is one point below the 2024 sheet on all 68.

**Level 3, the team-season tab** (`rank_<season>_510724239_1.csv`): 2025
matches 79.9% of the sheet's 835 teams and agrees exactly on 56.1% of those
(was 37%); 2024 matches 74.1% and agrees on 49.8%. A season total is the
weighted best five, so it is only as good as the product of five per-row
results; 88.8% per row compounds to about the 56% seen. Season totals will
not move much until level 2 is near-exact.

**To flip the flag**, re-run all three tools and require: level 1 essentially
complete on 2024 and 2025, and level 2 calc_points above 95% among joined rows
on both. Nothing else in the engine should be taken as verified in the
meantime.

## Manual adjustments

`data/npdl_manual_adjustments.csv` (optional, absent by default) carries
XXI.10 / XXI.6.E adjustments the Board made by hand, which no Tabroom data can
reproduce. Columns: `tourn_id, school, surname_a, surname_b, manual_adj`.
Every row it holds is added to that team's points at that tournament and is
labelled in the verifier's output, so a hand adjustment is never mistaken for
a computed one.

Do **not** copy the NPDL sheet's own `manual_adj` column into it wholesale.
On the 2025 tab that column is how the workbook carries the NPDL TOC's elim
credits (champion 20, semis 10, quarters 6, octos 2), which XXI.4.A specifies
and `toc_points` already computes; loading them would double-count. The 2024
tab puts the same credits in `base_points` instead.
