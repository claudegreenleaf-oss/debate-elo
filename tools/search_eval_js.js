/* Does the ported matcher actually find what the Python one measured?

   reports/search_eval.json holds a Python A/B: one scorer, two sets of inputs.
   This is the same experiment against what SHIPS — the design's own find() as
   the "old" arm, byte-for-byte from site/src/index.dc.html:2329-2362, and
   site/search.js as the "new" one — over the query set
   tools/search_eval_queries.py emits from the harness itself, so the two arms
   and the Python run all see identical queries.

   Absolute recall is NOT comparable to reports/search_eval.json: that ran on
   the scoped 12,388-debater corpus with 9,877 teams in the index, and this
   runs on whatever bundle-core.js was built from (unscoped, 36,076 entities,
   no teams and no rounds because find()'s contract has no kind for them). Only
   the same-run deltas mean anything, and the shapes that must land close to
   the Python numbers are reversed (39.9%) and nickname (59.5%), because those
   two are alias generation and nothing else.

     node tools/search_eval_js.js /tmp/eval_queries.json site/dist/data/bundle-core.js
*/
'use strict';
const fs = require('fs'), path = require('path');

const qfile = process.argv[2] || '/tmp/eval_queries.json';
const core = process.argv[3] || 'site/dist/data/bundle-core.js';
const LIMIT = 5;

global.window = {};
require(path.resolve(core));
const B = global.window.B;

function tbl(name) {
  const src = B[name], F = src.fields;
  return src.rows.map(r => { const o = {}; for (let i = 0; i < F.length; i++) o[F[i]] = r[i]; return o; });
}
const T = { debaters: tbl('debaters'), schools: tbl('schools'),
            tournaments: tbl('tournaments'), judges: tbl('judges'), B };

/* ---- the OLD arm: index.dc.html 2321-2362, unchanged ---- */
let _sx = null;
function searchIndex() {
  if (_sx) return _sx;
  const out = [];
  for (const d of T.debaters) out.push([d.name.toLowerCase(), 'Debater', d]);
  for (const s of T.schools) out.push([s.school.toLowerCase(), 'School', s]);
  for (const t of T.tournaments) out.push([t.name.toLowerCase(), 'Tournament', t]);
  for (const j of T.judges) out.push([j.name.toLowerCase(), 'Judge', j]);
  return (_sx = out);
}
function findOld(q, cap) {
  const s = q.trim().toLowerCase();
  if (s.length < 2) return [];
  const ix = searchIndex(), hit = [];
  for (let i = 0; i < ix.length; i++) {
    const t = ix[i][0], at = t.indexOf(s);
    if (at < 0) continue;
    const par = t.indexOf('(');
    const c = at === 0 ? 0 : t.charCodeAt(at - 1);
    const word = at === 0 ? 0 : (c === 32 || c === 40 || c === 45 ? 1 : 3);
    hit.push([(par >= 0 && at > par ? 5 : 0) + word, at, i]);
  }
  hit.sort((a, b) => a[0] - b[0] || a[1] - b[1] || a[2] - b[2]);
  const out = [], seen = {}, LIM = 48;
  for (let i = 0; i < hit.length; i++) {
    const e = ix[hit[i][2]];
    if (seen[e[1]]) continue;
    seen[e[1]] = 1; out.push(e);
  }
  for (let i = 0; i < hit.length && out.length < LIM; i++) {
    const e = ix[hit[i][2]];
    if (out.indexOf(e) < 0) out.push(e);
  }
  return out.slice(0, cap);
}

require(path.resolve(__dirname, '..', 'site', 'search.js'));
const S = global.window.NPDLSearch;
S.provide(T);
S.ensureIndex(T);

/* ---- what a hit is, in the terms the query file uses ---- */
const REF = { Debater: o => o.person_id, School: o => o.school,
              Tournament: o => o.tourn_id, Judge: o => o.judge_id };
const KIND = { debater: 'Debater', school: 'School', tournament: 'Tournament', judge: 'Judge' };

const data = JSON.parse(fs.readFileSync(qfile, 'utf8'));
// A target the bundle has no row for cannot be returned by either arm — the
// open-division filter drops 6,320 debater and 4,805 judge refs the search
// tables still carry. Counting those as misses would just add a constant to
// both arms; they are dropped and the count reported.
const present = { Debater: new Set(T.debaters.map(d => d.person_id)),
                  School: new Set(T.schools.map(s => s.school)),
                  Tournament: new Set(T.tournaments.map(t => t.tourn_id)),
                  Judge: new Set(T.judges.map(j => j.judge_id)) };
const rows = data.queries.filter(r => present[KIND[r.kind]].has(r.ref));
console.log(`queries ${data.queries.length}  reachable in the bundle ${rows.length}` +
            `  (dropped ${data.queries.length - rows.length})`);

const SHAPES = ['full', 'surname', 'reversed', 'initial', 'nickname', 'typo', 'drop', 'plain'];

function run(name, find) {
  const t = {}, tr = {};
  for (const s of SHAPES) { t[s] = [0, 0, 0, 0]; tr[s] = [0, 0, 0, 0]; }
  const t0 = Number(process.hrtime.bigint()) / 1e6;
  for (const r of rows) {
    const kind = KIND[r.kind];
    const got = find(r.q, LIMIT);
    let at = -1;
    for (let i = 0; i < got.length && i < LIMIT; i++) {
      if (got[i][1] === kind && REF[kind](got[i][2]) === r.ref) { at = i; break; }
    }
    for (const cell of (r.resolved ? [t[r.shape], tr[r.shape]] : [t[r.shape]])) {
      cell[3]++;
      if (at === 0) cell[0]++;
      if (at >= 0) { cell[1]++; cell[2] += 1 / (at + 1); }
    }
  }
  const ms = Number(process.hrtime.bigint()) / 1e6 - t0;
  return { name, t, tr, ms };
}

const arms = [];
arms.push(run('old', (q, n) => findOld(q, n)));
const CONFIGS = [['flat (measured)', 0, 0, 1], ['substring first', 2000, 0, 1],
                 ['substring > context', 2000, 1000, 1],
                 // Same engine, prominence off. Not a candidate configuration —
                 // a control. The surname shape is the one that reads WORSE than
                 // the old matcher, and this arm says whether that is the port
                 // or the benchmark: targets here are sampled uniformly, so
                 // putting the prominent Chen first can only cost recall, while
                 // it is the whole point for a reader typing "chen".
                 ['substring > context, prom off', 2000, 1000, 0]];
for (const [label, sub, ctx, prom] of CONFIGS) {
  S.tiers(sub, ctx);
  if (S.prom) S.prom(prom);
  arms.push(run(label, (q, n) => { S.flush(); return S.find(q, n, () => T); }));
}
S.tiers(2000, 1000);
if (S.prom) S.prom(1);

const pct = v => (v * 100).toFixed(1).padStart(6) + '%';
console.log('\nrecall@1 by query shape');
process.stdout.write('shape'.padEnd(12) + 'n'.padStart(7));
for (const a of arms) process.stdout.write(a.name.padStart(21));
console.log();
for (const s of SHAPES) {
  if (!arms[0].t[s][3]) continue;
  process.stdout.write(s.padEnd(12) + String(arms[0].t[s][3]).padStart(7));
  for (const a of arms) process.stdout.write(pct(a.t[s][0] / a.t[s][3]).padStart(21));
  console.log();
}
const tot = a => SHAPES.reduce((x, s) => [x[0] + a.t[s][0], x[1] + a.t[s][1],
                                          x[2] + a.t[s][2], x[3] + a.t[s][3]], [0, 0, 0, 0]);
process.stdout.write('ALL'.padEnd(12) + String(tot(arms[0])[3]).padStart(7));
for (const a of arms) { const x = tot(a); process.stdout.write(pct(x[0] / x[3]).padStart(21)); }
console.log();

console.log('\nrecall@5 by query shape');
for (const s of SHAPES) {
  if (!arms[0].t[s][3]) continue;
  process.stdout.write(s.padEnd(12) + String(arms[0].t[s][3]).padStart(7));
  for (const a of arms) process.stdout.write(pct(a.t[s][1] / a.t[s][3]).padStart(21));
  console.log();
}
process.stdout.write('ALL'.padEnd(12) + String(tot(arms[0])[3]).padStart(7));
for (const a of arms) { const x = tot(a); process.stdout.write(pct(x[1] / x[3]).padStart(21)); }
console.log();

console.log('\nseconds per arm: ' + arms.map(a => `${a.name} ${(a.ms / 1000).toFixed(1)}`).join('  '));

const out = { queries: rows.length, dropped: data.queries.length - rows.length,
              limit: LIMIT, arms: {} };
for (const a of arms) {
  const by = {}, byr = {};
  for (const s of SHAPES) {
    if (!a.t[s][3]) continue;
    by[s] = { n: a.t[s][3], r1: a.t[s][0] / a.t[s][3], r5: a.t[s][1] / a.t[s][3],
              mrr: a.t[s][2] / a.t[s][3] };
    if (a.tr[s][3]) byr[s] = { n: a.tr[s][3], r1: a.tr[s][0] / a.tr[s][3],
                               r5: a.tr[s][1] / a.tr[s][3] };
  }
  const x = tot(a);
  out.arms[a.name] = { by_shape: by, by_shape_resolved: byr,
                       overall: { n: x[3], r1: x[0] / x[3], r5: x[1] / x[3], mrr: x[2] / x[3] } };
}
fs.writeFileSync(process.env.OUT || '/tmp/search_eval_js.json', JSON.stringify(out, null, 1));
console.log('wrote ' + (process.env.OUT || '/tmp/search_eval_js.json'));
