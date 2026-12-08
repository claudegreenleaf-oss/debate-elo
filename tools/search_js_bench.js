/* What the palette's matcher costs and what it answers, outside the browser.

   Two things this measures that the end-to-end harness cannot separate: the
   one-off index build (which is scheduled on an idle callback, so it must be
   affordable there and nowhere else), and the per-query time of the matcher
   ALONE. reports/search_index_budget.json established that the shipped find()
   is ~6 ms of a ~178 ms keystroke-to-paint, so a matcher change can only ever
   be a correctness change; this is the file that keeps that claim honest.

     node tools/search_js_bench.js site/dist/data/bundle-core.js
*/
'use strict';
const path = require('path');

const core = process.argv[2] || 'site/dist/data/bundle-core.js';
global.window = {};
require(path.resolve(core));
const B = global.window.B;

/* The four tables as the design's tbl() hands them over: row objects, by
   reference. The shim must hold these very objects — tbl() decorates debaters
   with band_top/band_foot that the panels print. */
function tbl(name) {
  const src = B[name], F = src.fields;
  return src.rows.map(r => { const o = {}; for (let i = 0; i < F.length; i++) o[F[i]] = r[i]; return o; });
}
const t0 = now();
const T = { debaters: tbl('debaters'), schools: tbl('schools'),
            tournaments: tbl('tournaments'), judges: tbl('judges'), B };
const expand = now() - t0;

require(path.resolve(__dirname, '..', 'site', 'search.js'));
const S = global.window.NPDLSearch;

function now() { return Number(process.hrtime.bigint()) / 1e6; }

const heap0 = process.memoryUsage().heapUsed;
S.provide(T);
const b0 = now();
S.ensureIndex(T);
const build = now() - b0;
const heap = (process.memoryUsage().heapUsed - heap0) / 1e6;
const st = S.stats();

console.log(`expand 4 tables      ${expand.toFixed(1)} ms`);
console.log(`index build          ${build.toFixed(1)} ms  (entries ${st.entries_ms.toFixed(1)} + structures ${st.structures_ms.toFixed(1)})`);
console.log(`heap                 +${heap.toFixed(1)} MB`);
console.log(`entities ${st.entities}  bigram keys ${st.bigram_keys}  postings ${st.postings}`);
console.log(`alias forms ${st.alias_forms}  indexed chars ${st.indexed_chars}  phonetic keys ${st.phon_keys}`);

const QUERIES = ['sharon', 'menlo', 'chen', 'li', 'smith', 'an', 'cypress',
                 'doran katie', 'katie doran', 'alex', 'berkeley', 'nueva'];
const EXTRA = ['mlk', 'kate doran', 'k doran', 'georgatos', 'alex georgatos',
               'zoe katz', 'acuna', "o'connor", 'gm', 'grandmaster', 'novice',
               'CA1', 'nathan', 'bill', 'jaes logan', 'menlo-atherton'];

const get = () => T;
if (process.env.TIERS) {
  const [sub, ctx] = process.env.TIERS.split(',').map(Number);
  S.tiers(sub, ctx);
  console.log(`\ntiers: substring +${sub}, context +${ctx}`);
}
console.log('\nper query (median of 9, limit 48)');
const times = [];
for (const q of QUERIES.concat(EXTRA)) {
  const s = [];
  for (let r = 0; r < 9; r++) {
    S.flush();                                // every rep is a cold query
    const a = now(); const out = S.find(q, 48, get); const ms = now() - a;
    s.push(ms);
    if (r === 8) var last = out;
  }
  s.sort((x, y) => x - y);
  const med = s[4];
  times.push([q, med, s[8]]);
  console.log(`  ${q.padEnd(16)} ${med.toFixed(2).padStart(6)} ms  worst ${s[8].toFixed(2).padStart(6)} ms  ${last.length} rows`);
}
const meds = times.map(t => t[1]).sort((a, b) => a - b);
console.log(`median of medians ${meds[meds.length >> 1].toFixed(2)} ms  worst ${Math.max(...times.map(t => t[2])).toFixed(2)} ms`);

const name = h => h[1] === 'School' ? h[2].school : (h[2].name || '');
for (const [label, sub, ctx] of [['flat (measured)', 0, 0], ['substring first', 2000, 0],
                                 ['substring > context', 2000, 1000]]) {
  S.tiers(sub, ctx);
  console.log(`\ntop 6 per query — ${label}`);
  for (const q of QUERIES.concat(EXTRA)) {
    S.flush();
    const out = S.find(q, 6, get);
    console.log(`  ${q.padEnd(15)} ` + out.map(h => `${h[1][0]}:${name(h)}`).join(' | '));
  }
}
