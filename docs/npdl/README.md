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
