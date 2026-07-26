/* Win probability, and how much to trust it.

   This mirrors the published engine rather than reimplementing it. Since the
   simplification, a team is the flat mean of its members and the forecast is
   the plain Elo logistic, so the whole of it is two lines - which is the point
   of having simplified.

   Two things the site does and this deliberately does not: the home-league
   adjustment (it needs to know which league a tournament belongs to, which is
   not on the page) and the speaker-points fusion for thin records (already
   baked into the published rating). Both are noted where they would apply. */

(function (root) {
  'use strict';

  const SCALE = 400;
  const SIDE_ADV = -10;          // government advantage, in rating points

  function teamRating(people) {
    const v = people.filter(Boolean).map(p => p.e);
    if (!v.length) return null;
    return v.reduce((a, b) => a + b, 0) / v.length;
  }

  /* Combined uncertainty for a team, if the snapshot carries per-debater
     standard errors. Two independent estimates average to sd/sqrt(2), not sd. */
  function teamSe(people) {
    const v = people.filter(p => p && typeof p.elo_se === 'number')
                    .map(p => p.elo_se);
    if (!v.length || v.length !== people.filter(Boolean).length) return null;
    return Math.sqrt(v.reduce((a, b) => a + b * b, 0)) / v.length;
  }

  /* P(government wins). */
  function winProb(gov, opp) {
    const g = teamRating(gov), o = teamRating(opp);
    if (g == null || o == null) return null;
    return 1 / (1 + Math.pow(10, (o - g - SIDE_ADV) / SCALE));
  }

  /* The forecast is only as sharp as the ratings behind it. Where standard
     errors exist, this widens the interval on the probability so a match
     between two thin records does not read as a confident call. */
  function winProbRange(gov, opp) {
    const p = winProb(gov, opp);
    if (p == null) return null;
    const gs = teamSe(gov), os = teamSe(opp);
    if (gs == null || os == null) return { p, lo: null, hi: null };
    const se = Math.sqrt(gs * gs + os * os);
    const g = teamRating(gov), o = teamRating(opp);
    const at = d => 1 / (1 + Math.pow(10, (o - (g + d) - SIDE_ADV) / SCALE));
    return { p, lo: at(-1.96 * se), hi: at(1.96 * se) };
  }

  /* Was a completed result a surprise? Used on results pages. Returns the
     probability the model gave the side that actually won. */
  function upsetScore(gov, opp, govWon) {
    const p = winProb(gov, opp);
    if (p == null) return null;
    return govWon ? p : 1 - p;
  }

  root.DEPredict = { winProb, winProbRange, upsetScore, teamRating, teamSe,
                     SCALE, SIDE_ADV };
})(typeof self !== 'undefined' ? self : globalThis);

if (typeof module !== 'undefined' && module.exports) {
  module.exports = (typeof self !== 'undefined' ? self : globalThis).DEPredict;
}
