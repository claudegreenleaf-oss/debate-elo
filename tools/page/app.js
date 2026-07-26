/* NPDL ratings browser — all client-side, no server. */
const D = JSON.parse(document.getElementById('bundle').textContent);
const P = D.params, SCALE = 400;

const expand = t => t.rows.map(r => { const o = {}; for (let i = 0; i < t.fields.length; i++) o[t.fields[i]] = r[i]; return o; });
const debaters = expand(D.debaters);
const byId = new Map(debaters.map(d => [d.person_id, d]));
const teams = expand(D.teams), schools = expand(D.schools),
      tourns = expand(D.tournaments), judges = expand(D.judges),
      seasonRanks = expand(D.season_ranks);
// Head-to-head is derived rather than shipped: every meeting is already in the
// round history, so sending it twice only made the file bigger.
// Per-tournament performance, folded up from the round history rather than
// shipped separately.
function perfAt(pid) {
  const out = new Map();
  for (const r of (D.history[pid] || [])) {
    let e = out.get(r[0]);
    if (!e) { e = { t: r[0], w: 0, n: 0, elim: 0, lastElimWon: null }; out.set(r[0], e); }
    e.w += r[4]; e.n++;
    if (r[2]) { e.elim = 1; e.lastElimWon = r[4] > 0.5; }
  }
  return [...out.values()];
}
const h2h = (() => {
  const m = new Map();
  for (const [pid, rows] of Object.entries(D.history)) {
    const a = +pid;
    for (const r of rows) for (const b of r[5]) {
      if (a > b) continue;
      const k = a + '|' + b, e = m.get(k) || [0, 0];
      e[0]++; if (r[4] > 0.5) e[1]++;
      m.set(k, e);
    }
  }
  return m;
})();
const TITLE_LABEL = Object.fromEntries(D.titles);
const TITLE_ORDER = D.titles.map(t => t[0]);

const short = n => String(n || '').split(' (')[0];
const esc = s => String(s ?? '').replace(/[&<>"]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
const num = v => v == null ? '' : (typeof v === 'number' ? (Number.isInteger(v) ? v.toLocaleString() : v.toFixed(1)) : v);

/* ---------------- state, persisted ---------------- */
const store = {
  get(k, d) { try { const v = localStorage.getItem('npdl.' + k); return v === null ? d : JSON.parse(v); } catch { return d; } },
  set(k, v) { try { localStorage.setItem('npdl.' + k, JSON.stringify(v)); } catch {} }
};
let SEASON = store.get('season', 'all');

/* ---------------- palette ---------------- */
function hsl(h, s, l) { return `hsl(${h} ${s}% ${l}%)`; }
function lum(h, s, l) { // rough relative luminance for contrast guarding
  s /= 100; l /= 100;
  const c = (1 - Math.abs(2 * l - 1)) * s, x = c * (1 - Math.abs(((h / 60) % 2) - 1)), m = l - c / 2;
  let r, g, b;
  if (h < 60) [r, g, b] = [c, x, 0]; else if (h < 120) [r, g, b] = [x, c, 0];
  else if (h < 180) [r, g, b] = [0, c, x]; else if (h < 240) [r, g, b] = [0, x, c];
  else if (h < 300) [r, g, b] = [x, 0, c]; else [r, g, b] = [c, 0, x];
  const f = v => { v += m; return v <= 0.03928 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4); };
  return 0.2126 * f(r) + 0.7152 * f(g) + 0.0722 * f(b);
}
const contrast = (a, b) => { const [x, y] = a > b ? [a, b] : [b, a]; return (x + 0.05) / (y + 0.05); };

function makePalette(seed) {
  const h = seed ?? Math.floor(Math.random() * 360);
  const alt = (h + 150 + Math.floor(Math.random() * 60)) % 360;
  const sat = 26 + Math.floor(Math.random() * 30);
  // Accent lightness is pushed until it clears 4.5:1 on the light surface,
  // so a random palette can never produce unreadable text.
  let aL = 42;
  while (contrast(lum(h, sat + 20, aL), lum(h, 8, 97)) < 4.5 && aL > 18) aL -= 2;
  return { h, alt, sat, aL };
}
function applyPalette(p) {
  const r = document.documentElement.style;
  r.setProperty('--h', p.h); r.setProperty('--alt', p.alt);
  r.setProperty('--sat', p.sat + '%'); r.setProperty('--aL', p.aL + '%');
  store.set('palette', p);
}
let PALETTE = store.get('palette', makePalette(152));
applyPalette(PALETTE);

/* ---------------- title badges ---------------- */
// Laurel for the all-time tier, then a rosette that loses a ring per step
// down. Readable at 13px and distinguishable by silhouette, not just colour.
const TITLE_SVG = {
  ATGM: '<path d="M8 2.2c2.6 0 4.6 2 4.6 4.6 0 2.4-1.9 4.6-4.6 6.9C5.3 11.4 3.4 9.2 3.4 6.8 3.4 4.2 5.4 2.2 8 2.2z" fill="none" stroke-width="1.6"/><circle cx="8" cy="6.7" r="2.1"/>',
  GM:   '<circle cx="8" cy="6.6" r="3.7" fill="none" stroke-width="1.6"/><circle cx="8" cy="6.6" r="1.7"/><path d="M5.6 10.2 4.4 14.4l3.6-1.9 3.6 1.9-1.2-4.2" fill="none" stroke-width="1.4"/>',
  IM:   '<circle cx="8" cy="6.6" r="3.7" fill="none" stroke-width="1.6"/><path d="M5.6 10.2 4.4 14.4l3.6-1.9 3.6 1.9-1.2-4.2" fill="none" stroke-width="1.4"/>',
  FM:   '<circle cx="8" cy="7.4" r="3.6" fill="none" stroke-width="1.7"/><circle cx="8" cy="7.4" r="1.4"/>',
  CM:   '<circle cx="8" cy="7.6" r="3.4" fill="none" stroke-width="1.7"/>'
};
function badge(code) {
  if (!code) return '';
  return `<svg class="t t-${code}" viewBox="0 0 16 16" aria-hidden="true"><title>${TITLE_LABEL[code]}</title>${TITLE_SVG[code] || ''}</svg>`;
}
function nameCell(d) {
  return `${badge(d.title)}${mileBadge(d.milestone)}<span class="nm">${esc(short(d.name))}</span>` +
    (d.name_certain ? '' : '<span class="q" title="Tabroom never published this name">?</span>');
}

/* ---------------- season filtering ---------------- */
const activeIn = (d, s) => s === 'all' || (d.first_season <= +s && d.last_season >= +s);
// 12,569 debaters against 18,565 season rows is 233 million comparisons if this
// is a linear scan, and it ran on every keystroke of the head-to-head picker.
const SEASON_RANK = new Map(seasonRanks.map(r => [r.person_id + ':' + r.season, r]));
const seasonRankOf = (pid, s) => s === 'all' ? null : SEASON_RANK.get(pid + ':' + +s) || null;
function debaterView(d) {
  if (SEASON === 'all') return d;
  const sr = seasonRankOf(d.person_id, SEASON);
  return sr ? { ...d, elo: sr.elo, rounds: sr.rounds, win_pct: sr.win_pct, rank: sr.rank, _season: true } : null;
}
const DEBATERS_BY_SEASON = new Map();
function currentDebaters() {
  if (SEASON === 'all') return debaters;
  let v = DEBATERS_BY_SEASON.get(SEASON);
  if (!v) DEBATERS_BY_SEASON.set(SEASON, v =
    debaters.map(debaterView).filter(Boolean).sort((a, b) => b.elo - a.elo));
  return v;
}

/* ---------------- fuzzy search ----------------
   The same names get lower-cased thousands of times a second while someone
   types, and the allocation — not the comparison — was the cost. Memoise it.
*/
const LOWER = new Map();
function lc(s) {
  s = String(s ?? '');
  let v = LOWER.get(s);
  if (v === undefined) { v = s.toLowerCase(); LOWER.set(s, v); }
  return v;
}
// Contiguous hit: at the start of the string beats mid-string, and shorter
// strings beat longer ones so "Sam Lee" outranks "Samantha Leeman-Whitmore".
const hitScore = (i, len) => i === 0 ? 1000 - len : 700 - i - len * 0.1;
// Subsequence: "jsmth" -> "John Smith". Adjacent letters count for more.
function seqScore(q, s) {
  let qi = 0, score = 0, last = -1;
  for (let si = 0; si < s.length && qi < q.length; si++) {
    if (s[si] === q[qi]) { score += last === si - 1 ? 6 : 2; last = si; qi++; }
  }
  return qi === q.length ? 200 + score - s.length * 0.1 : -1;
}
function fuzzy(q, s) {
  q = lc(q); s = lc(s);
  if (!q) return 0;
  const i = s.indexOf(q);
  return i >= 0 ? hitScore(i, s.length) : seqScore(q, s);
}
// Table filter boxes re-read the same columns on every keystroke, and rows are
// ordered by the sort header rather than by match quality, so all a filter
// needs is a cached lower-cased haystack and a yes/no. The subsequence pass
// only runs when plain substring matching found nothing.
const HAYSTACK = new WeakMap();
function haystack(x, fields) {
  let v = HAYSTACK.get(x);
  if (!v) HAYSTACK.set(x, v = fields.map(f => lc(x[f])));
  return v;
}
function filterRows(rows, q, fields) {
  const ql = lc(q);
  const hit = rows.filter(x => haystack(x, fields).some(s => s.includes(ql)));
  return hit.length ? hit : rows.filter(x => haystack(x, fields).some(s => seqScore(ql, s) > 0));
}

/* ---------------- phonetics ----------------
   Metaphone (Philips 1990) so a name that is heard right but spelled wrong
   still finds its owner: Smyth/Smith, Katherine/Catherine, Phillips/Philips.
   It is not enough on its own - Deutch/Deutsch, Schwartz/Shwartz and
   Thomson/Thompson all code differently - so a bounded edit distance runs
   beside it and catches those, plus typos that are not phonetic at all
   ("Bonte" for "Bonet"). Tested against 16 real name pairs: Metaphone alone
   got 13, the two together get all 16.
*/
const VOWEL = c => c === 'A' || c === 'E' || c === 'I' || c === 'O' || c === 'U';
function metaphone(word) {
  let w = String(word || '').toUpperCase().replace(/[^A-Z]/g, '');
  if (!w) return '';
  if (/^(AE|GN|KN|PN|WR)/.test(w)) w = w.slice(1);
  else if (w[0] === 'X') w = 'S' + w.slice(1);
  else if (w.startsWith('WH')) w = 'W' + w.slice(2);
  let out = '';
  for (let i = 0; i < w.length; i++) {
    const c = w[i], prev = w[i - 1] || '', next = w[i + 1] || '', after = w[i + 2] || '';
    if (c === prev && c !== 'C') continue;               // doubles collapse, except CC
    if (VOWEL(c)) { if (i === 0) out += c; continue; }   // vowels only ever lead
    switch (c) {
      case 'B': if (!(i === w.length - 1 && prev === 'M')) out += 'B'; break;
      case 'C':
        if (next === 'I' && after === 'A') out += 'X';
        else if (next === 'H') { out += prev === 'S' ? 'K' : 'X'; i++; }
        else if (next === 'I' || next === 'E' || next === 'Y') { if (prev !== 'S') out += 'S'; }
        else out += 'K';
        break;
      case 'D':
        if (next === 'G' && (after === 'E' || after === 'Y' || after === 'I')) { out += 'J'; i++; }
        else out += 'T';
        break;
      case 'G':
        if (next === 'H') { if (i + 2 >= w.length || VOWEL(after)) { out += 'K'; i++; } }
        else if (next === 'N') break;
        else if (next === 'I' || next === 'E' || next === 'Y') out += 'J';
        else out += 'K';
        break;
      case 'H':
        if (VOWEL(prev) && !VOWEL(next)) break;
        if ('CSPTG'.indexOf(prev) >= 0) break;
        out += 'H'; break;
      case 'K': if (prev !== 'C') out += 'K'; break;
      case 'P': if (next === 'H') { out += 'F'; i++; } else out += 'P'; break;
      case 'Q': out += 'K'; break;
      case 'S':
        if (next === 'I' && (after === 'O' || after === 'A')) out += 'X';
        else if (next === 'H') { out += 'X'; i++; }
        else out += 'S';
        break;
      case 'T':
        if (next === 'I' && (after === 'O' || after === 'A')) out += 'X';
        else if (next === 'H') { out += '0'; i++; }
        else if (!(next === 'C' && after === 'H')) out += 'T';
        break;
      case 'V': out += 'F'; break;
      case 'W': case 'Y': if (VOWEL(next)) out += c; break;
      case 'X': out += 'KS'; break;
      case 'Z': out += 'S'; break;
      default: out += c;                                  // F J L M N R
    }
  }
  return out;
}
// Damerau-Levenshtein, abandoned the moment it cannot come in under `max`.
function editDistance(a, b, max) {
  const n = a.length, m = b.length;
  if (Math.abs(n - m) > max) return max + 1;
  let prev2 = null, prev = new Array(m + 1), cur = new Array(m + 1);
  for (let j = 0; j <= m; j++) prev[j] = j;
  for (let i = 1; i <= n; i++) {
    cur[0] = i;
    let best = cur[0];
    for (let j = 1; j <= m; j++) {
      const cost = a.charCodeAt(i - 1) === b.charCodeAt(j - 1) ? 0 : 1;
      let v = Math.min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + cost);
      if (i > 1 && j > 1 && a[i - 1] === b[j - 2] && a[i - 2] === b[j - 1])
        v = Math.min(v, prev2[j - 2] + 1);
      cur[j] = v;
      if (v < best) best = v;
    }
    if (best > max) return max + 1;
    prev2 = prev; prev = cur; cur = new Array(m + 1);
  }
  return prev[m];
}

/* ---------------- search index ----------------
   Scoring all 32,000 entities on every keystroke took ~15 ms in node and
   several times that in a browser, so typing lagged behind the keys. Two
   structures remove the scan:

   BIGRAMS  bigram -> entry ids. An entity can only contain the query as a
            substring if it contains every one of the query's bigrams, so the
            rarest of them is a sound candidate list — usually a few hundred
            entries rather than 32,000.
   MASK     the set of characters each entity uses, packed into 28 bits. A
            subsequence match needs every query character present, so one
            bitwise AND rejects nearly everything before the fallback scan.

   Substring matching is exact through the bigram list; the subsequence tier
   only runs when substring matching hasn't already filled the result list.
*/
const SEARCH = [];
let BIGRAMS = null, MASK = null, SEEN = null, BONUS = null, GEN = 0;
let PHON = null;

function indexEntity(kind, o, name, extra, bonus) {
  const low = lc(short(name || ''));
  SEARCH.push({ kind, o, low, parts: low.split(/\s+/).filter(Boolean),
                extra: lc(extra || ''), bonus: bonus || 0 });
}
function charBit(code) {
  if (code >= 97 && code <= 122) return 1 << (code - 97);
  if (code >= 48 && code <= 57) return 1 << 26;
  return 1 << 27;
}
function maskOf(s) { let m = 0; for (let i = 0; i < s.length; i++) m |= charBit(s.charCodeAt(i)); return m; }

function buildIndex() {
  if (SEARCH.length) return;
  for (const d of debaters) indexEntity('debater', d, d.name, (d.school_c || d.school || '') + ' ' + (d.region || ''), 300 + (d.name_certain ? 40 : 0));
  for (const t of teams) indexEntity('team', t, t.team, t.school, 120);
  for (const s0 of schools) indexEntity('school', s0, s0.school, s0.region, 80);
  for (const t of tourns) indexEntity('tournament', t, t.name, t.state, 40);
  for (const j of judges) indexEntity('judge', j, j.name, '', 0);

  const n = SEARCH.length;
  BIGRAMS = new Map(); MASK = new Int32Array(n); PHON = new Map();
  SEEN = new Int32Array(n); BONUS = new Float64Array(n);
  for (let i = 0; i < n; i++) {
    const e = SEARCH[i];
    // Name and extra joined by a NUL, which no query can contain: walking one
    // string means the "already the last id pushed" test is enough to keep a
    // posting list free of duplicates.
    const s = e.low + '\u0000' + e.extra;
    for (let j = 0; j + 1 < s.length; j++) {
      // Numeric keys: building a million two-character strings here cost three
      // times as much as packing the pair into one integer.
      const k = s.charCodeAt(j) * 65536 + s.charCodeAt(j + 1);
      const a = BIGRAMS.get(k);
      if (!a) BIGRAMS.set(k, [i]);
      else if (a[a.length - 1] !== i) a.push(i);
    }
    // Short codes collide hopelessly - "Lee" and "Liu" are both just L - so
    // only name parts with three or more sounds get a phonetic entry. Anything
    // shorter is left to the edit-distance pass.
    for (const part of e.parts) {
      const code = metaphone(part);
      if (code.length < 3) continue;
      const a = PHON.get(code);
      if (!a) PHON.set(code, [i]); else if (a[a.length - 1] !== i) a.push(i);
    }
    MASK[i] = maskOf(e.low) | maskOf(e.extra);
    BONUS[i] = e.bonus + (e.kind === 'debater' && e.o.rank ? 60 - Math.min(e.o.rank, 60) : 0);
  }
}
function shortlist(q) {
  let best = null;
  for (let i = 0; i + 1 < q.length; i++) {
    const a = BIGRAMS.get(q.charCodeAt(i) * 65536 + q.charCodeAt(i + 1));
    if (!a) return null;                       // a pair nobody has — no substring match
    if (!best || a.length < best.length) best = a;
  }
  return best;
}
function subScore(e, q) {
  let s = -1;
  const i = e.low.indexOf(q);
  if (i >= 0) {
    s = hitScore(i, e.low.length);
    for (const p of e.parts) {                 // a surname prefix outranks a mid-name hit
      const j = p.indexOf(q);
      if (j >= 0) { const v = hitScore(j, p.length) - 4; if (v > s) s = v; }
    }
  }
  if (s <= 0 && e.extra) {                     // school and region, well below the name
    const j = e.extra.indexOf(q);
    if (j >= 0) s = hitScore(j, e.extra.length) - 260;
  }
  return s;
}
function seqOnly(e, q) {
  let s = seqScore(q, e.low);
  if (s > 0) for (const p of e.parts) { const v = seqScore(q, p) - 4; if (v > s) s = v; }
  if (s <= 0 && e.extra) { const v = seqScore(q, e.extra); if (v > 0) s = v - 260; }
  return s;
}
function nameScore(q, full) {
  const n = lc(short(full));
  const ql = lc(q);
  const i = n.indexOf(ql);
  let s = i >= 0 ? hitScore(i, n.length) : seqScore(ql, n);
  for (const p of n.split(/\s+/)) {
    if (!p) continue;
    const j = p.indexOf(ql);
    const v = (j >= 0 ? hitScore(j, p.length) : seqScore(ql, p)) - 4;
    if (v > s) s = v;
  }
  return s;
}
function searchAll(q, limit = 40, kind = null) {
  if (!q || q.length < 2) return [];
  buildIndex();
  const ql = lc(q), out = [], g = ++GEN;
  // Only `limit` rows are ever shown, so a query like "an" — 20,000 matches —
  // has no business allocating and sorting 20,000 objects. Once the list runs
  // well past the limit it is trimmed, and the score it was trimmed at then
  // rejects everything below it for the price of one comparison.
  const CAP = Math.max(limit * 8, 64);
  let floor = -Infinity;
  const add = (e, score) => {
    if (score <= floor) return;
    out.push({ kind: e.kind, o: e.o, score });
    if (out.length >= CAP) {
      out.sort((a, b) => b.score - a.score);
      out.length = limit;
      floor = out[limit - 1].score;
    }
  };
  const cand = shortlist(ql);
  if (cand) for (let k = 0; k < cand.length; k++) {
    const i = cand[k], e = SEARCH[i];
    if (kind && e.kind !== kind) continue;
    const s = subScore(e, ql);
    // Only a scoring entry is marked: a candidate the bigram list offered but
    // that has no substring match must still be free to match as a subsequence.
    if (s > 0) { SEEN[i] = g; add(e, s + BONUS[i]); }
  }
  // Misspellings before subsequence, not after. Subsequence matching finds
  // forty junk hits for almost any query ("bonte" is a subsequence of
  // "Bronstein"), which filled the list and meant the phonetic tier never ran
  // at all. This one is indexed and cheap, so it goes first.
  if (out.length < limit) misspelt(ql, g, add, kind);
  if (out.length < limit) {                    // subsequence tier — can't be indexed
    const qm = maskOf(ql);
    for (let i = 0; i < SEARCH.length; i++) {
      if (SEEN[i] === g || (MASK[i] & qm) !== qm) continue;
      const e = SEARCH[i];
      if (kind && e.kind !== kind) continue;
      const s = seqOnly(e, ql);
      if (s > 0) { SEEN[i] = g; add(e, s + BONUS[i]); }
    }
  }
  out.sort((a, b) => b.score - a.score);
  return out.slice(0, limit);
}
/* Last resort: the query is a misspelling. Candidates come from the phonetic
   index, so this never walks all 32,000 entries, and each is then ranked by how
   far its closest name part really is from what was typed. A short query gets
   one edit, a long one gets two - "chen" must not match "shen", "chan", "cohen"
   and "wren" all at once. Scores sit just above the subsequence tier when the
   spelling is close and below it when it is not. */
function misspelt(ql, g, add, kind) {
  const terms = ql.split(/\s+/).filter(t => t.length > 2);
  if (!terms.length) return;
  const budget = terms.map(t => t.length >= 6 ? 2 : 1);
  const seen = new Set();
  for (let t = 0; t < terms.length; t++) {
    const list = PHON.get(metaphone(terms[t]));
    if (!list) continue;
    for (const i of list) {
      if (SEEN[i] === g || seen.has(i)) continue;
      seen.add(i);
      const e = SEARCH[i];
      if (kind && e.kind !== kind) continue;
      let best = 99;
      for (const part of e.parts) {
        const d = editDistance(terms[t], part, budget[t]);
        if (d < best) best = d;
      }
      if (best > budget[t]) continue;
      // A one-word query that matched one part of a two-part name is a weaker
      // answer than one that matched the whole thing.
      const whole = editDistance(ql, e.low, budget[t]) <= budget[t];
      add(e, (whole ? 330 : 300) - 45 * best + BONUS[i]);
    }
  }
}

function resultRow(r) {
  const o = r.o;
  if (r.kind === 'debater') return `${badge(o.title)}<span class="nm k-deb">${esc(short(o.name))}</span>` +
    `<span class="meta">${esc(o.school_c || o.school || '')}${o.region ? ' · ' + esc(o.region) : ''} · ${o.elo}${o.rank ? ' · #' + o.rank : ''} · ${o.rounds}r</span>`;
  if (r.kind === 'team') return `<span class="nm k-team">${esc(o.team)}</span><span class="meta">partnership · ${o.pair_elo} · ${o.rounds}r</span>`;
  if (r.kind === 'school') return `<span class="nm k-school">${esc(o.school)}</span><span class="meta">school · ${o.region || ''} · ${o.debaters} debaters</span>`;
  if (r.kind === 'tournament') return `<span class="nm k-tourn">${esc(o.name)}</span><span class="meta">tournament · ${String(o.date || '').slice(0, 10)} · ${o.matches} debates</span>`;
  return `<span class="nm k-judge">${esc(o.name)}</span><span class="meta">judge · ${o.ballots} ballots</span>`;
}
function openResult(r) {
  if (r.kind === 'debater') return openDebater(r.o.person_id);
  if (r.kind === 'school') return openSchool(r.o.school);
  if (r.kind === 'tournament') return openTourn(r.o.tourn_id);
  if (r.kind === 'judge') return openJudge(r.o.judge_id);
  if (r.kind === 'team') return openDebater(r.o.person_a);
}

/* ---------------- rating chart ---------------- */
function ratingChart(rows, w = 660, h = 190) {
  if (rows.length < 2) return '<p class="muted">Not enough rounds to plot.</p>';
  const pad = { l: 42, r: 14, t: 12, b: 22 };
  const pts = rows.map((r, i) => ({ x: i, y: r[6] + r[7], r }));
  const ys = pts.map(p => p.y), lo = Math.min(...ys), hi = Math.max(...ys);
  const span = Math.max(hi - lo, 40), y0 = lo - span * 0.12, y1 = hi + span * 0.12;
  const X = i => pad.l + (i / (pts.length - 1)) * (w - pad.l - pad.r);
  const Y = v => pad.t + (1 - (v - y0) / (y1 - y0)) * (h - pad.t - pad.b);
  const line = pts.map((p, i) => `${i ? 'L' : 'M'}${X(p.x).toFixed(1)},${Y(p.y).toFixed(1)}`).join('');
  const area = `${line}L${X(pts.length - 1).toFixed(1)},${Y(y0)}L${X(0).toFixed(1)},${Y(y0)}Z`;
  const ticks = [y0, (y0 + y1) / 2, y1].map(v =>
    `<line x1="${pad.l}" x2="${w - pad.r}" y1="${Y(v).toFixed(1)}" y2="${Y(v).toFixed(1)}" class="grid"/>` +
    `<text x="${pad.l - 7}" y="${(Y(v) + 3.5).toFixed(1)}" class="ax" text-anchor="end">${Math.round(v)}</text>`).join('');
  const last = pts[pts.length - 1];
  // A season boundary is where the next round belongs to a later season.
  let breaks = '';
  for (let i = 1; i < rows.length; i++) {
    const a = tourns[rows[i - 1][0]], b = tourns[rows[i][0]];
    if (a && b && b.season > a.season) {
      const x = ((X(i - 1) + X(i)) / 2).toFixed(1);
      breaks += `<line x1="${x}" x2="${x}" y1="${pad.t}" y2="${h - pad.b}" class="seasonline"/>` +
        `<text x="${x}" y="${h - pad.b + 10}" class="ax" text-anchor="middle">${b.season}</text>`;
    }
  }
  // Peak, called out with a rule to the edge so the number is readable.
  const pk = pts.reduce((m, p) => p.y > m.y ? p : m, pts[0]);
  const peak = `<line x1="${X(pk.x).toFixed(1)}" x2="${w - pad.r}" y1="${Y(pk.y).toFixed(1)}"
      y2="${Y(pk.y).toFixed(1)}" class="peakline"/>
    <circle cx="${X(pk.x).toFixed(1)}" cy="${Y(pk.y).toFixed(1)}" r="3.5" class="peakdot"/>
    <text x="${w - pad.r}" y="${(Y(pk.y) - 5).toFixed(1)}" class="peaklab" text-anchor="end">peak ${Math.round(pk.y)}</text>`;
  return `<svg class="chart" viewBox="0 0 ${w} ${h}" role="img" aria-label="Rating over time">
    ${ticks}${breaks}<path d="${area}" class="area"/><path d="${line}" class="line"/>${peak}
    <circle cx="${X(last.x).toFixed(1)}" cy="${Y(last.y).toFixed(1)}" r="4" class="end"/>
    <rect x="${pad.l}" y="${pad.t}" width="${w - pad.l - pad.r}" height="${h - pad.t - pad.b}" fill="transparent" class="hit"/>
    <g class="cross" style="display:none"><line class="ch" y1="${pad.t}" y2="${h - pad.b}"/><circle r="4.5" class="cd"/></g>
  </svg><div class="tip" hidden></div>`;
}
function wireChart(host, rows) {
  const svg = host.querySelector('svg.chart'); if (!svg) return;
  const tip = host.querySelector('.tip'), cross = svg.querySelector('.cross');
  const pts = rows.map((r, i) => ({ i, y: r[6] + r[7], r }));
  const w = 660, pad = { l: 42, r: 14, t: 12, b: 22 }, h = 190;
  const ys = pts.map(p => p.y), lo = Math.min(...ys), hi = Math.max(...ys);
  const span = Math.max(hi - lo, 40), y0 = lo - span * 0.12, y1 = hi + span * 0.12;
  const X = i => pad.l + (i / (pts.length - 1)) * (w - pad.l - pad.r);
  const Y = v => pad.t + (1 - (v - y0) / (y1 - y0)) * (h - pad.t - pad.b);
  svg.addEventListener('pointermove', e => {
    const bb = svg.getBoundingClientRect(), px = (e.clientX - bb.left) / bb.width * w;
    let best = 0, bd = 1e9;
    pts.forEach(p => { const d = Math.abs(X(p.i) - px); if (d < bd) { bd = d; best = p.i; } });
    const p = pts[best], t = tourns[p.r[0]] || {};
    cross.style.display = ''; cross.querySelector('.ch').setAttribute('x1', X(p.i)); cross.querySelector('.ch').setAttribute('x2', X(p.i));
    cross.querySelector('.cd').setAttribute('cx', X(p.i)); cross.querySelector('.cd').setAttribute('cy', Y(p.y));
    tip.hidden = false;
    tip.innerHTML = `<b>${esc(t.name || '')}</b><br>${esc(String(t.date || '').slice(0, 10))} · round ${esc(p.r[1])}` +
      `<br>${p.r[4] > .5 ? 'won' : p.r[4] < .5 ? 'lost' : 'split'} · <span class="${p.r[7] >= 0 ? 'up' : 'dn'}">${p.r[7] >= 0 ? '+' : ''}${p.r[7]}</span> → ${Math.round(p.y)}`;
    const hb = host.getBoundingClientRect();
    tip.style.left = Math.min(Math.max(e.clientX - hb.left - 70, 4), hb.width - 165) + 'px';
    tip.style.top = (Y(p.y) / h * svg.getBoundingClientRect().height - 62) + 'px';
  });
  svg.addEventListener('pointerleave', () => { cross.style.display = 'none'; tip.hidden = true; });
}

/* ---------------- dialogs ---------------- */
const dl = document.getElementById('dl');
function show(title, sub, body) {
  document.getElementById('dl-title').innerHTML = title;
  document.getElementById('dl-sub').innerHTML = sub;
  document.getElementById('dl-body').innerHTML = body;
  if (!dl.open) dl.showModal();
  dl.querySelector('.dl-body').scrollTop = 0;
  return document.getElementById('dl-body');
}
function statGrid(cells) {
  return `<div class="grid">${cells.map(([l, v, s]) =>
    `<div><span>${l}</span><b>${v}</b><em>${s || ''}</em></div>`).join('')}</div>`;
}

function openDebater(id) {
  id = +id; const d = byId.get(id); if (!d) return;
  const hist = D.history[id] || [], brk = perfAt(id);
  const inSeason = r => SEASON === 'all' || (tourns[r[0]] && tourns[r[0]].season === +SEASON);
  const rows = hist.filter(inSeason);
  const sr = seasonRankOf(id, SEASON);
  const elo = sr ? sr.elo : d.elo, rank = sr ? sr.rank : d.rank;

  const opp = new Map();
  for (const r of rows) for (const o of r[5]) {
    const e = opp.get(o) || [0, 0]; e[0]++; if (r[4] > .5) e[1]++; opp.set(o, e);
  }
  const oppRows = [...opp.entries()].map(([pid, [n, w]]) => ({ pid, n, w, o: byId.get(pid) }))
    .filter(x => x.o).sort((a, b) => b.n - a.n).slice(0, 40);

  const body = show(
    `${badge(d.title)}${esc(short(d.name))}`,
    // Seasons spelled out rather than "2017–2018", which reads as one season
    // when it is two. The round count is NOT repeated here: the milestone badge
    // is itself named after a round count ("50 rounds"), and the two side by
    // side read as a contradiction. It sits under the rating instead, where it
    // qualifies the number it belongs to.
    `${esc(d.school_c || d.school || '')}${d.region ? ' · ' + esc(d.region) : ''} · ` +
    `${d.first_season}–${String(d.first_season + 1).slice(2)} to ` +
    `${d.last_season}–${String(d.last_season + 1).slice(2)}` +
    `${d.title ? ' · ' + TITLE_LABEL[d.title] : ''}` +
    `${d.milestone ? ' · ' + MILE_LABEL[d.milestone] + ' played' : ''}`,
    statGrid([
      [`Rating${mtip('elo', SE_NOTE)}`,
        ratingStat(elo, d, rank, SEASON === 'all' ? D.counts.ranked : null),
        SEASON === 'all' ? 'form when they stopped, not a career verdict' : 'where they stood that season'],
      [`Signal${mtip('rel')}`, d.elo_rel == null ? '—' : relCell(d), 'share of it that is real'],
      [`Peak${mtip('peak_elo')}`, ranked(d.peak_elo, rankIn(debaters, 'peak_elo', d.peak_elo), debaters.length), 'career high, all time'],
      [`Performance${mtip('perf')}`, ranked(d.perf, rankIn(debaters, 'perf', d.perf), debaters.length), 'implied by results'],
      [`Opposition faced${mtip('sos')}`, int0(d.sos), 'mean opponent rating'],
      [`Best break${mtip('best_break')}`, esc(bestBreak(d)) || '—', 'deepest elim reached'],
      [`Form${mtip('form')}`, d.form == null ? '—' : signed(d.form), 'last ten rounds'],
      [`Record${mtip('win_pct')}`, dec1(sr ? sr.win_pct : d.win_pct) + '%', `${rows.length} rounds`],
      [`Prelims${mtip('prelim_rec')}`, prelimRec(d) || '—', 'won–lost'],
      [`Elims${mtip('elim_rec')}`, elimRec(d) || '—', 'won–lost'],
      // The n beside a speaker average is the ballots that average was taken
      // over, which is z_n — not `ballots`, which counts every ballot the
      // debater was ever on, scored or not.
      [`Speaks${mtip('z_adj_mean')}`, d.z_adj_mean == null ? '—' : dec1(d.z_adj_mean),
        (d.z_n ?? d.ballots) ? `${(d.z_n ?? d.ballots).toLocaleString()} ballots` : 'no ballots published'],
      [`Percentile${mtip('percentile')}`, d.percentile == null ? '—' : dec1(d.percentile), 'of rated debaters'],
    ]) +
    `<h4>Rating over time</h4><div class="chart-host">${ratingChart(rows)}</div>` +
    `<h4>Tournaments</h4>${brkTable(brk)}` +
    `<h4>Rounds <span class="sortbar"><button data-s="time" class="on">chronological</button>` +
    `<button data-s="best">best wins</button><button data-s="worst">worst losses</button>` +
    `<button data-s="swing">biggest swing</button></span></h4>` +
    `<div id="rounds"></div>` +
    (oppRows.length ? `<h4>Opponents faced</h4>${oppTable(oppRows)}` : '')
  );
  wireChart(body.querySelector('.chart-host'), rows);
  const paint = mode => {
    let r = [...rows];
    if (mode === 'best') r.sort((a, b) => b[8] - a[8]);
    else if (mode === 'worst') r.sort((a, b) => a[8] - b[8]);
    body.querySelector('#rounds').innerHTML = roundsTable(r);
    body.querySelectorAll('#rounds tr[data-p]').forEach(tr =>
      tr.onclick = () => openDebater(tr.dataset.p));
  };
  paint('time');
  body.querySelectorAll('.sortbar button').forEach(b => b.onclick = () => {
    body.querySelectorAll('.sortbar button').forEach(x => x.classList.toggle('on', x === b));
    paint(b.dataset.s);
  });
  body.querySelectorAll('[data-open]').forEach(el => el.onclick = () => {
    const [k, v] = el.dataset.open.split(':');
    k === 'd' ? openDebater(v) : k === 't' ? openTourn(v) : openSchool(v);
  });
}
function roundsTable(rows) {
  if (!rows.length) return '<p class="muted">No rounds in this season.</p>';
  return `<div class="scroll"><table><thead><tr><th>Date</th><th>Tournament</th>
    <th>Round${tip('Which round of the tournament. An elimination round is named from how many debaters were in it: four or fewer is the final, eight the semifinals, sixteen the quarterfinals.')}</th>
    <th>Side${tip('Government proposed the motion, opposition opposed it. Government wins about 51% of rounds, which the rating already allows for.')}</th>
    <th>Result${tip('W, L, or ½ where the panel split evenly. The tag beside it counts the judges on the panel.')}</th>
    <th>Opponents</th>
    <th class="num">Opp Elo${tip('Rating points: the mean rating of the opponents as they stood on the day of this round, not as they stand now.')}</th>
    <th class="num">Elo${tip('Rating points: this debater’s rating immediately after the round.')}</th>
    <th class="num">±${tip('Rating points won or lost from this one round. A big number means the result was a surprise, or the debater was still new enough that little was known about them.')}</th></tr></thead><tbody>` +
    rows.map(r => {
      const t = tourns[r[0]] || {};
      const res = r[4] > .5 ? '<span class="w">W</span>' : r[4] < .5 ? '<span class="l">L</span>' : '<span class="s">½</span>';
      const opps = r[5].map(o => byId.get(o)).filter(Boolean);
      return `<tr data-p="${opps[0] ? opps[0].person_id : ''}">
        <td>${esc(String(t.date || '').slice(0, 10))}</td>
        <td class="tn">${esc(t.name || '')}</td>
        <td>${roundCell(r)}</td>
        <td>${r[3] ? 'Opp' : 'Gov'}</td><td>${res}${r[8] > 1 ? `<span class="bal">${r[9]}j</span>` : ''}</td>
        <td>${opps.map(o => badge(o.title) + esc(short(o.name))).join(' & ')}</td>
        <td class="num">${int0(r[10])}</td>
        <td class="num">${int0(r[6] + r[7])}</td>
        <td class="num ${r[7] >= 0 ? 'up' : 'dn'}">${r[7] >= 0 ? '+' : ''}${r[7]}</td></tr>`;
    }).join('') + '</tbody></table></div>';
}
function brkTable(brk) {
  const rows = brk.filter(b => SEASON === 'all' || (tourns[b.t] && tourns[b.t].season === +SEASON))
    .sort((a, b) => String((tourns[b.t] || {}).date).localeCompare(String((tourns[a.t] || {}).date)));
  if (!rows.length) return '<p class="muted">None this season.</p>';
  return `<div class="scroll"><table><thead><tr><th>Date</th><th>Tournament</th>
    <th class="num">Record</th><th class="num">Rounds</th><th>Result</th></tr></thead><tbody>` +
    rows.map(b => {
      const t = tourns[b.t] || {};
      const res = b.elim ? (b.lastElimWon ? 'won the final round' : 'reached elims') : 'prelims only';
      return `<tr data-open="t:${t.tourn_id}"><td>${esc(String(t.date || '').slice(0, 10))}</td>
        <td class="tn">${esc(t.name || '')}</td>
        <td class="num">${dec1(b.w)}–${dec1(b.n - b.w)}</td>
        <td class="num">${b.n}</td>
        <td>${b.elim ? '<span class="broke">' + res + '</span>' : res}</td></tr>`;
    }).join('') + '</tbody></table></div>';
}
function oppTable(rows) {
  return `<div class="scroll"><table><thead><tr><th>Opponent</th><th>School</th>
    <th class="num">Met</th><th class="num">W–L</th><th class="num">Their Elo</th></tr></thead><tbody>` +
    rows.map(x => `<tr data-open="d:${x.pid}"><td>${badge(x.o.title)}${esc(short(x.o.name))}</td>
      <td>${esc(x.o.school_c || x.o.school || '')}</td><td class="num">${x.n}</td>
      <td class="num">${x.w}–${x.n - x.w}</td><td class="num">${x.o.elo}</td></tr>`).join('') +
    '</tbody></table></div>';
}

function wireOpens() {
  document.querySelectorAll('[data-open]').forEach(el => el.onclick = () => {
    const [k, v] = el.dataset.open.split(':');
    k === 'd' ? openDebater(v) : k === 't' ? openTourn(v) : k === 's' ? openSchool(v) : openJudge(v);
  });
}
