/* Turning a Tabroom entry code into rated debaters.

   This is the part of the extension most likely to be wrong, so it is a pure
   function of (snapshot, code, season) with no DOM and no network, and it is
   tested against saved Tabroom pages in tests/fixtures/tabroom/.

   Tabroom writes an entry as a school prefix plus surnames - "AE Karshner &
   Rose-Berman", or just "GDI26 Kiekhaefer" for a single competitor. Codes are
   reused by different people season to season, so a code alone is not an
   identity; the season disambiguates it.

   Every result carries a confidence and a reason. A wrong rating shown
   confidently is worse than no rating, so anything below `exact` is rendered
   differently and `none` renders nothing at all. */

(function (root) {
  'use strict';

  const WS = /\s+/g;
  const PUNCT = /[^a-z0-9&' -]/g;

  function normCode(s) {
    return String(s || '').toLowerCase().replace(/\s+and\s+/g, ' & ')
      .replace(PUNCT, '').replace(WS, ' ').trim();
  }

  /* The surnames in a code, with the school prefix dropped. The prefix only
     ever attaches to the first fragment, so "AE Karshner & Rose-Berman" gives
     karshner and rose-berman rather than ae and rose-berman. */
  function surnames(code) {
    const c = normCode(code);
    if (!c) return [];
    return c.split('&').map(p => {
      const t = p.trim().split(' ').filter(Boolean);
      return t.length ? t[t.length - 1] : '';
    }).filter(Boolean);
  }

  /* Season a date falls in: the NPDL season starts in the autumn, so anything
     before July belongs to the season that began the previous calendar year. */
  function seasonOf(date) {
    const d = date instanceof Date ? date : new Date(date || Date.now());
    return d.getMonth() >= 6 ? d.getFullYear() : d.getFullYear() - 1;
  }

  function pickSeason(bySeason, season) {
    if (!bySeason) return null;
    const keys = Object.keys(bySeason);
    if (!keys.length) return null;
    if (season != null && bySeason[String(season)]) {
      return { ids: bySeason[String(season)], exact: true };
    }
    // Nearest season, so a code that has drifted a year still resolves.
    let best = null, bestGap = Infinity;
    for (const k of keys) {
      const gap = season == null ? 0 : Math.abs(Number(k) - season);
      if (gap < bestGap) { bestGap = gap; best = k; }
    }
    return best == null ? null : { ids: bySeason[best], exact: bestGap === 0 };
  }

  /* Resolve a code. Returns
       { ids: [personId], confidence: 'exact'|'season'|'surname', why: string }
     or { ids: [], confidence: 'none', why } when nothing is safe to claim. */
  function resolve(snap, code, season) {
    const key = normCode(code);
    if (!key) return { ids: [], confidence: 'none', why: 'empty code' };

    const hit = pickSeason(snap.codes && snap.codes[key], season);
    if (hit && hit.ids && hit.ids.length) {
      return hit.exact
        ? { ids: hit.ids, confidence: 'exact', why: 'entry code, same season' }
        : { ids: hit.ids, confidence: 'season',
            why: 'entry code, different season' };
    }

    // Fall back to surnames. Every surname must resolve to exactly one person,
    // otherwise we are guessing between people and would rather say nothing.
    const names = surnames(code);
    if (!names.length) return { ids: [], confidence: 'none', why: 'no surname' };
    const ids = [];
    for (const n of names) {
      const cand = (snap.surnames && snap.surnames[n]) || [];
      if (cand.length !== 1) {
        return { ids: [], confidence: 'none',
                 why: cand.length ? `"${n}" is ambiguous` : `"${n}" unknown` };
      }
      ids.push(cand[0]);
    }
    return { ids, confidence: 'surname', why: 'matched on surname only' };
  }

  root.DEMatch = { normCode, surnames, seasonOf, resolve };
})(typeof self !== 'undefined' ? self : globalThis);

if (typeof module !== 'undefined' && module.exports) {
  module.exports = (typeof self !== 'undefined' ? self : globalThis).DEMatch;
}
