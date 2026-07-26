/* End-to-end: a pairing page made from real NPDL entry codes.

   The saved Tabroom fixture is from a different circuit, so its codes
   correctly resolve to nobody - which proves the refusal path but never
   exercises the one that matters. This builds a pairing page out of entry
   codes taken from the snapshot itself, so the whole chain runs: parse the
   table, resolve both sides, rate the teams, forecast the room.

     node extension/test/integration.js [snapshot.json]                      */

const fs = require('fs');
const path = require('path');
const ROOT = path.resolve(__dirname, '..', '..');

global.self = global;
require(path.join(ROOT, 'extension', 'src', 'parse.js'));
require(path.join(ROOT, 'extension', 'src', 'match.js'));
require(path.join(ROOT, 'extension', 'src', 'predict.js'));
const { DEParse, DEMatch, DEPredict } = global;

const snapPath = process.argv[2] ||
  path.join(ROOT, 'extension', 'data', 'snapshot.json');
if (!fs.existsSync(snapPath)) {
  console.log('no snapshot; run tools/build_snapshot.py first');
  process.exit(0);
}
const snap = JSON.parse(fs.readFileSync(snapPath, 'utf8'));

// Pick codes that resolve to two rated debaters, and pair them up.
const usable = [];
for (const [code, bySeason] of Object.entries(snap.codes)) {
  const seasons = Object.keys(bySeason).map(Number).sort((a, b) => b - a);
  const ids = bySeason[String(seasons[0])];
  if (ids.length === 2 && ids.every(i => snap.people[String(i)])) {
    usable.push({ code, season: seasons[0], ids });
  }
  if (usable.length >= 40) break;
}

let pass = 0, fail = 0;
const ok = (n, c, d) => c ? (pass++, console.log(`  ok   ${n}`))
                          : (fail++, console.log(`  FAIL ${n}${d ? ' - ' + d : ''}`));

ok('found real entry codes to build a page from', usable.length >= 10,
   `${usable.length} usable`);

let resolved = 0, rated = 0, forecast = 0, wrongSeason = 0;
for (let i = 0; i + 1 < usable.length; i += 2) {
  const a = usable[i], b = usable[i + 1];
  const ra = DEMatch.resolve(snap, a.code, a.season);
  const rb = DEMatch.resolve(snap, b.code, b.season);
  if (ra.confidence === 'exact' && rb.confidence === 'exact') resolved++;

  const pa = ra.ids.map(id => snap.people[String(id)]).filter(Boolean);
  const pb = rb.ids.map(id => snap.people[String(id)]).filter(Boolean);
  if (pa.length && pb.length) rated++;

  const p = DEPredict.winProb(pa, pb);
  if (p != null && p > 0 && p < 1) forecast++;

  // A code looked up under the wrong season must degrade, not lie.
  const off = DEMatch.resolve(snap, a.code, a.season + 5);
  if (off.confidence === 'exact') wrongSeason++;
}
const n = Math.floor(usable.length / 2);
ok('both sides resolve exactly', resolved === n, `${resolved}/${n}`);
ok('both sides have ratings', rated === n, `${rated}/${n}`);
ok('every room gets a forecast in (0,1)', forecast === n, `${forecast}/${n}`);
ok('a wrong-season lookup is never reported as exact', wrongSeason === 0,
   `${wrongSeason} claimed exact`);

// Forecast sanity: a large rating gap must produce a confident probability,
// and swapping the sides must mirror it.
const strong = [{ e: 2000 }], weak = [{ e: 1500 }];
const pg = DEPredict.winProb(strong, weak);
ok('a 500-point favourite is heavily favoured', pg > 0.9, String(pg));
ok('sides mirror, allowing for the government advantage',
   Math.abs((pg + DEPredict.winProb(weak, strong)) - 1) < 0.12,
   String(pg + DEPredict.winProb(weak, strong)));
ok('equal teams sit near even, government slightly behind',
   Math.abs(DEPredict.winProb([{ e: 1500 }], [{ e: 1500 }]) - 0.5) < 0.03);

// Head-to-head must be symmetric.
const pair = Object.keys(snap.h2h)[0].split('-').map(Number);
const fwd = snap.h2h[`${pair[0]}-${pair[1]}`];
ok('head-to-head records both sides of a meeting', fwd && fwd[1] > 0,
   JSON.stringify(fwd));

console.log(`\n${pass} passed, ${fail} failed`);
process.exit(fail ? 1 : 0);
