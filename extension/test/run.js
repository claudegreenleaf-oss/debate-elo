/* Tests for the two risky pure modules: the Tabroom parser and the matcher.

   Both run against the real saved pages in tests/fixtures/tabroom/ and the
   real snapshot, with no browser and no network, so a Tabroom markup change or
   a snapshot format change fails here rather than silently on someone's screen.

     node extension/test/run.js [path/to/snapshot.json]                       */

const fs = require('fs');
const path = require('path');

const ROOT = path.resolve(__dirname, '..', '..');
const FIX = path.join(ROOT, 'tests', 'fixtures', 'tabroom');

let pass = 0, fail = 0;
function ok(name, cond, detail) {
  if (cond) { pass++; console.log(`  ok   ${name}`); }
  else { fail++; console.log(`  FAIL ${name}${detail ? ' - ' + detail : ''}`); }
}

// --- a DOM small enough to not need a dependency --------------------------
// Only what parse.js uses: querySelectorAll over table/thead/tbody/tr/th/td,
// textContent, and id. Written against the fixtures rather than in general.
function parseHTML(html) {
  const tagRe = /<(\/?)(table|thead|tbody|tr|th|td)\b([^>]*)>/gi;
  const root = { tag: 'root', children: [], attrs: {}, raw: '' };
  const stack = [root];
  let last = 0, m;
  while ((m = tagRe.exec(html))) {
    const top = stack[stack.length - 1];
    top.raw += html.slice(last, m.index);
    last = tagRe.lastIndex;
    if (m[1]) {
      for (let i = stack.length - 1; i > 0; i--) {
        if (stack[i].tag === m[2].toLowerCase()) { stack.length = i; break; }
      }
    } else if (!/\/>$/.test(m[0])) {
      const attrs = {};
      const ar = /([a-zA-Z_:-]+)\s*=\s*"([^"]*)"/g;
      let a; while ((a = ar.exec(m[3]))) attrs[a[1].toLowerCase()] = a[2];
      const node = { tag: m[2].toLowerCase(), children: [], attrs, raw: '',
                     id: attrs.id || '' };
      top.children.push(node);
      stack.push(node);
    }
  }
  stack[stack.length - 1].raw += html.slice(last);

  function decorate(n) {
    n.querySelectorAll = sel => {
      const tags = sel.split(',').map(s => s.trim().split(/\s+/).pop().toLowerCase());
      const out = [];
      (function walk(x) {
        for (const c of x.children) { if (tags.includes(c.tag)) out.push(c); walk(c); }
      })(n);
      return out;
    };
    n.querySelector = sel => n.querySelectorAll(sel)[0] || null;
    Object.defineProperty(n, 'textContent', {
      get() {
        let t = n.raw;
        for (const c of n.children) t += ' ' + c.textContent;
        return t.replace(/<[^>]*>/g, ' ').replace(/&amp;/g, '&')
                .replace(/&nbsp;/g, ' ').replace(/&#39;/g, "'");
      }, configurable: true
    });
    n.children.forEach(decorate);
    return n;
  }
  return decorate(root);
}

// --- load the modules ------------------------------------------------------
global.self = global;
require(path.join(ROOT, 'extension', 'src', 'parse.js'));
require(path.join(ROOT, 'extension', 'src', 'match.js'));
const { DEParse, DEMatch } = global;

console.log('parser, against the saved Tabroom pairing page');
const html = fs.readFileSync(path.join(FIX, 'pairing_round.html'), 'utf8');
const doc = parseHTML(html);
const pairs = DEParse.pairings(doc);
ok('finds pairings', pairs.length > 0, `${pairs.length} found`);
ok('reads both sides', pairs.every(p => p.gov.code && p.opp.code));
ok('reads the round id', pairs.length > 0 && pairs[0].roundId === 1540156,
   pairs.length ? String(pairs[0].roundId) : 'none');
ok('reads the room', pairs.length > 0 && /\w/.test(pairs[0].room),
   pairs.length ? pairs[0].room : '');
ok('does not mistake the header for a pairing',
   !pairs.some(p => /^aff$|^neg$/i.test(p.gov.code)));
if (pairs.length) {
  console.log(`       e.g. ${pairs[0].gov.code}  vs  ${pairs[0].opp.code}`
              + `   (${pairs[0].room})`);
}

/* The page above is from another circuit. A real NPDL pairing is shaped
   differently - its side columns have BLANK headers, which silently produced
   zero pairings until it was tested against. */
console.log('\nparser, against a real NPDL pairing page');
const npdl = parseHTML(fs.readFileSync(path.join(FIX, 'npdl_round.html'), 'utf8'));
const npairs = DEParse.pairings(npdl);
ok('parses an NPDL page whose side columns are unlabelled', npairs.length > 0,
   `${npairs.length} found`);
ok('does not mistake the judge column for a side',
   !npairs.some(p => /,/.test(p.gov.code) && /,/.test(p.opp.code)));
if (npairs.length) {
  console.log(`       e.g. ${npairs[0].gov.code}  vs  ${npairs[0].opp.code}`);
}
ok('refuses a header with more than two blank columns',
   DEParse.columns({ querySelector: () => ({
     querySelectorAll: () => [{ textContent: 'Room' }, { textContent: '' },
                              { textContent: '' }, { textContent: '' }] }) }) === null);

console.log('\ncode normalisation and surname extraction');
ok('normalises spacing and case',
   DEMatch.normCode('  AE   Karshner  &  Rose-Berman ') === 'ae karshner & rose-berman');
ok('treats "and" as "&"',
   DEMatch.normCode('AE Karshner and Rose-Berman') === DEMatch.normCode('AE Karshner & Rose-Berman'));
ok('drops the school prefix',
   JSON.stringify(DEMatch.surnames('AE Karshner & Rose-Berman')) ===
   JSON.stringify(['karshner', 'rose-berman']));
ok('handles a single-competitor code',
   JSON.stringify(DEMatch.surnames('GDI26 Kiekhaefer')) === JSON.stringify(['kiekhaefer']));
ok('season starts in the autumn', DEMatch.seasonOf('2025-10-01') === 2025);
ok('spring belongs to the previous season', DEMatch.seasonOf('2026-03-01') === 2025);

const snapPath = process.argv[2] ||
  path.join(ROOT, 'extension', 'data', 'snapshot.json');
if (!fs.existsSync(snapPath)) {
  console.log(`\n(no snapshot at ${snapPath} - skipping resolution tests)`);
} else {
  console.log('\nresolution against the real snapshot');
  const snap = JSON.parse(fs.readFileSync(snapPath, 'utf8'));
  const codes = Object.keys(snap.codes);
  ok('snapshot has codes and people', codes.length > 0 &&
     Object.keys(snap.people).length > 0);

  let exact = 0, none = 0;
  for (const c of codes.slice(0, 4000)) {
    const seasons = Object.keys(snap.codes[c]);
    const r = DEMatch.resolve(snap, c, Number(seasons[0]));
    if (r.confidence === 'exact') exact++;
    if (r.confidence === 'none') none++;
  }
  ok('a known code resolves exactly', exact > 3900, `${exact}/4000 exact`);
  ok('no known code fails outright', none === 0, `${none} failed`);

  const r = DEMatch.resolve(snap, 'Zzzz Nobody & Nobody2', 2025);
  ok('an unknown code is refused rather than guessed',
     r.confidence === 'none' && r.ids.length === 0, r.why);

  const amb = DEMatch.resolve(snap, 'XX Smith', 2025);
  ok('an ambiguous surname is refused',
     amb.confidence === 'none' || amb.ids.length === 1, amb.why);

  // The whole chain, on the real NPDL page: parse, resolve, rate, forecast.
  let npExact = 0, npRated = 0;
  for (const p of npairs) {
    const a = DEMatch.resolve(snap, p.gov.code, 2025);
    const b = DEMatch.resolve(snap, p.opp.code, 2025);
    if (a.confidence === 'exact' && b.confidence === 'exact') npExact++;
    const pa = a.ids.map(i => snap.people[String(i)]).filter(Boolean);
    const pb = b.ids.map(i => snap.people[String(i)]).filter(Boolean);
    if (pa.length && pb.length) npRated++;
  }
  ok('every NPDL room resolves both sides exactly', npExact === npairs.length,
     `${npExact}/${npairs.length}`);
  ok('every NPDL room can be rated', npRated === npairs.length,
     `${npRated}/${npairs.length}`);
}

console.log(`\n${pass} passed, ${fail} failed`);
process.exit(fail ? 1 : 0);
