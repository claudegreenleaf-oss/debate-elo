/* The JS side of tools/search_port_conformance.py: compare fold and aka,
   entity by entity, against what npdl_elo/search.py produced from the same
   database.

   Only the entities both sides have are compared. The Python index is built
   from the database and the JS one from the bundle, and the bundle applies the
   open-division filter, so the Python side legitimately carries thousands of
   rows the page has no row for.

     node tools/search_port_conformance.js /tmp/py_index.json site/dist/data/bundle-core.js
*/
'use strict';
const fs = require('fs'), path = require('path');

const py = JSON.parse(fs.readFileSync(process.argv[2] || '/tmp/py_index.json', 'utf8'));
global.window = {};
require(path.resolve(process.argv[3] || 'site/dist/data/bundle-core.js'));
const B = global.window.B;

function tbl(name) {
  const src = B[name], F = src.fields;
  return src.rows.map(r => { const o = {}; for (let i = 0; i < F.length; i++) o[F[i]] = r[i]; return o; });
}
const T = { debaters: tbl('debaters'), schools: tbl('schools'),
            tournaments: tbl('tournaments'), judges: tbl('judges'), B };
require(path.resolve(__dirname, '..', 'site', 'search.js'));
const S = global.window.NPDLSearch;
S.provide(T); S.ensureIndex(T);

const REF = { Debater: o => o.person_id, School: o => o.school,
              Tournament: o => o.tourn_id, Judge: o => o.judge_id };
const PYK = { Debater: 'debater', School: 'school', Tournament: 'tournament', Judge: 'judge' };

const tally = {};
const examples = [];
for (const e of S.entries) {
  const kind = PYK[e.k];
  const row = py[kind][String(REF[e.k](e.o))];
  const t = tally[kind] || (tally[kind] = { compared: 0, missing: 0, fold_bad: 0, aka_bad: 0 });
  if (!row) { t.missing++; continue; }
  t.compared++;
  if (row[0] !== e.f) {
    t.fold_bad++;
    if (examples.length < 12) examples.push([kind, 'fold', row[0], e.f]);
  }
  if (row[1] !== e.a.join('|')) {
    t.aka_bad++;
    if (examples.length < 12) examples.push([kind, 'aka', row[1], e.a.join('|')]);
  }
}
console.log(JSON.stringify(tally, null, 1));
if (examples.length) { console.log('\nmismatches:'); for (const x of examples) console.log('  ' + JSON.stringify(x)); }

// The three worked examples the port was specified against.
const spot = [
  ['fold', 'Zoë Katz', 'zoe katz'], ['fold', 'Kayla Acuña', 'kayla acuna'],
  ['fold', 'Nathan O´Connor', "nathan o'connor"],
  ['fold', 'Ethan Park & Taylor Luna', 'ethan park taylor luna'],
  ['fold', 'A&M Consolidated', 'a m consolidated'],
  ['aliases', 'katie doran', 'catherine doran|doran|doran katie|k doran|katherine doran|katie'],
  ['aliases', 'alexander georgatos', 'a georgatos|alex georgatos|alexander|georgatos|georgatos alexander|sasha georgatos|xander georgatos'],
  ['aliases', 'jo smith', 'j smith|smith|smith jo'],
  ['aliases', 'kim', ''],
  ['aliases', 'mary anne van der berg', 'berg|berg mary|m berg|mary'],
  ['acronyms', 'james logan martin luther king jr invitational', 'jl|jlm|jlml|lk|lm|lml|lmlk|ml|mlk'],
  ['acronyms', 'berkeley invitational', ''],
];
let bad = 0;
console.log('\nworked examples from the spec:');
for (const [fn, input, want] of spot) {
  const got = fn === 'fold' ? S.fold(S.short(input))
            : fn === 'aliases' ? S.aliases(input).join('|')
            : S.acronyms(input).join('|');
  const ok = got === want;
  if (!ok) bad++;
  console.log(`  ${ok ? 'ok  ' : 'FAIL'} ${fn}(${JSON.stringify(input)}) = ${JSON.stringify(got)}` +
              (ok ? '' : ` want ${JSON.stringify(want)}`));
}
const anyBad = bad || Object.values(tally).some(t => t.fold_bad || t.aka_bad);
process.exit(anyBad ? 1 : 0);
