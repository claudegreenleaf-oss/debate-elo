/* What actually runs on a Tabroom page.

   Rules it follows, in order of importance:
     1. Never break Tabroom. Every step is wrapped; a failure leaves the page
        exactly as it was.
     2. Never show a confident number for the wrong person. Anything the
        matcher is unsure about is marked, and anything it cannot resolve gets
        no chip at all.
     3. Stay out of the way. A compact chip beside the entry code, and nothing
        else until asked. */

(function () {
  'use strict';

  const { DEMatch, DEParse, DEPredict, DEData, DEPanel } = self;
  const SEEN_KEY = 'de-seen-codes';

  function chip(rating, rank, se, confidence) {
    const s = document.createElement('span');
    s.className = 'de-chip' + (confidence !== 'exact' ? ' de-chip-soft' : '');
    const bits = [Math.round(rating).toLocaleString()];
    if (typeof se === 'number') bits.push('±' + Math.round(se));
    s.textContent = bits.join(' ');
    if (rank) {
      const r = document.createElement('span');
      r.className = 'de-chip-rank';
      r.textContent = '#' + rank;
      s.appendChild(r);
    }
    s.title = confidence === 'exact'
      ? 'NPDL parli rating — click for scouting'
      : 'Identified by ' + confidence + ' — may be the wrong debater';
    return s;
  }

  /* Who is the viewer? Inferred, as requested, from the codes that keep
     recurring across the pages they look at: your own entry appears in every
     round you are paired into, opponents appear once. Overridden by the
     options page when set. */
  async function identity(snap) {
    const store = await chrome.storage.local.get(['de-me', SEEN_KEY]);
    if (store['de-me'] && store['de-me'].length) return store['de-me'];
    const seen = store[SEEN_KEY] || {};
    let bestCode = null, bestN = 0;
    for (const [code, n] of Object.entries(seen)) {
      if (n > bestN) { bestN = n; bestCode = code; }
    }
    // Two sightings is not evidence; a code seen across several rounds is.
    if (!bestCode || bestN < 3) return null;
    const r = DEMatch.resolve(snap, bestCode, DEMatch.seasonOf());
    return r.confidence === 'exact' ? r.ids : null;
  }

  async function noteSeen(codes) {
    try {
      const store = await chrome.storage.local.get(SEEN_KEY);
      const seen = store[SEEN_KEY] || {};
      for (const c of codes) {
        const k = DEMatch.normCode(c);
        if (k) seen[k] = (seen[k] || 0) + 1;
      }
      await chrome.storage.local.set({ [SEEN_KEY]: seen });
    } catch (e) { /* storage is a nicety, not a requirement */ }
  }

  async function run() {
    const snap = await DEData.load();
    if (!snap || !snap.people) return;

    const pairs = DEParse.pairings(document);
    if (!pairs.length) return;

    const season = DEMatch.seasonOf();
    const me = await identity(snap);
    const mine = me ? DEData.people(snap, me) : null;

    for (const p of pairs) {
      for (const side of ['gov', 'opp']) {
        const info = p[side];
        const res = DEMatch.resolve(snap, info.code, season);
        info.res = res;
        info.people = DEData.people(snap, res.ids);
        if (!info.people.length) continue;

        const rating = DEPredict.teamRating(info.people);
        const se = DEPredict.teamSe(info.people);
        const rank = info.people.length === 1 ? info.people[0].rk : null;
        const c = chip(rating, rank, se, res.confidence);
        c.addEventListener('click', ev => {
          ev.preventDefault(); ev.stopPropagation();
          const other = side === 'gov' ? p.opp : p.gov;
          DEPanel.show(snap, info.people, other.people || [], {
            code: info.code, confidence: res.confidence, why: res.why,
            isGov: side === 'gov',
            range: (p.gov.people && p.opp.people)
              ? DEPredict.winProbRange(p.gov.people, p.opp.people) : null,
            h2h: mine ? DEData.teamHeadToHead(snap, mine, info.people) : null
          });
        });
        info.cell.appendChild(c);
      }

      // A whole-room verdict, once both sides are known.
      if (p.gov.people && p.opp.people &&
          p.gov.people.length && p.opp.people.length) {
        const r = DEPredict.winProbRange(p.gov.people, p.opp.people);
        if (r && r.p != null) {
          const won = DEParse.winner(p);
          const tag = document.createElement('span');
          if (won) {
            // Round already decided: say how surprising it was, which is more
            // use after the fact than a forecast nobody can act on.
            const chance = won === 'gov' ? r.p : 1 - r.p;
            tag.className = 'de-odds' + (chance < 0.3 ? ' de-upset' : '');
            tag.textContent = chance < 0.3
              ? `upset · ${(100 * chance).toFixed(0)}%`
              : `${(100 * chance).toFixed(0)}% expected`;
            tag.title = `The model gave the winning side a `
              + `${(100 * chance).toFixed(0)}% chance beforehand`;
            if (chance < 0.3) p.row.classList.add('de-upset-row');
          } else {
            const close = Math.abs(r.p - 0.5) < 0.08;
            p.row.classList.add(close ? 'de-close-room' : 'de-clear-room');
            tag.className = 'de-odds';
            tag.textContent = `${(100 * r.p).toFixed(0)}% gov`;
            tag.title = close ? 'Close room' : 'One side clearly favoured';
          }
          p.gov.cell.appendChild(tag);
        }
      }
    }

    await noteSeen(pairs.flatMap(p => [p.gov.code, p.opp.code]));
  }

  try {
    run().catch(() => { /* leave Tabroom untouched on any failure */ });
  } catch (e) { /* ditto */ }
})();
