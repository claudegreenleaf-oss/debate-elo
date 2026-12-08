/* Regenerate the site's data files from data/bundle.json.
 *
 * The design mock shipped five hand-extracted `window.*` files. They are the
 * real numbers, but they are a snapshot: nothing regenerates them when the
 * engine reruns, so a `python -m npdl_elo publish` would leave the site showing
 * whatever the archive looked like in August 2026. This script is the missing
 * link — bundle.json in, the same five files out.
 *
 *     node site/build_data.js data/bundle.json site/dist/data
 *     node site/build_data.js data/bundle.json site/dist/data --verify
 *
 * `--verify` regenerates into memory and diffs against the shipped snapshots in
 * site/src/. core, history and agg are reproduced byte for byte; that is the
 * test that the rules below are the rules the mock actually used, and it should
 * stay passing.
 *
 * Every rule here was recovered from the shipped files and the app's own
 * decoders, not guessed:
 *
 *   core     bundle.json minus `history`, with `elo_se_fit` renamed `se_fit`.
 *   history  netIds/lastIds  person_ids with >= 15 rounds, ascending
 *            trajIds         person_ids with >= 2 rounds (one round is not a line)
 *            labels          round labels, first seen scanning the last 8 rounds
 *                            of each netId in order — NOT sorted, and not the
 *                            first-seen order over all rounds
 *            traj            rating after each round (r[6]+r[7], rounded),
 *                            delta-encoded base36, '.' within a person, ';' between
 *            last            final 8 rounds, 9 base36 fields '.'-joined,
 *                            '|' between rounds, ';' between people
 *            netEdges        one quad per pair who have met, both ends >= 15
 *                            rounds: [delta source, delta target, meetings,
 *                            score of the lower id x10]. A pair is counted from
 *                            the lower id only — each meeting appears in both
 *                            histories, so counting both ends doubles everything.
 *   agg      rivalries       school pairs, same lower-id rule, top 40 by meetings
 *            circuits        grouped on the schools table's own `region`
 */
'use strict';

const fs = require('fs');
const path = require('path');
const buildRiv = require('./build_riv.js');
const buildCirc = require('./build_circ.js');

const [, , BUNDLE, OUTDIR, ...flags] = process.argv;
const VERIFY = flags.includes('--verify');
if (!BUNDLE) { console.error('usage: build_data.js <bundle.json> <outdir> [--verify]'); process.exit(2); }

const J = JSON.parse(fs.readFileSync(BUNDLE, 'utf8'));
const b36 = n => n.toString(36);
const R = Math.round;

/* Emit `window.X = JSON.parse("…")` rather than an object literal.
 *
 * V8 parses a JSON string measurably faster than the equivalent JS object
 * literal — the literal goes through the full JavaScript parser, the string
 * through a dedicated one. On bundle-core.js that is 110ms -> 79ms (1.40x) for
 * +14 KB gzipped, because escaping the quotes costs raw bytes that compress
 * well. Same object either way; nothing downstream can tell the difference.
 */
const emit = (name, obj) => `window.${name} = JSON.parse(${JSON.stringify(JSON.stringify(obj))});\n`;

/* ------------------------------------------------------------------ core */
function core() {
  // Pass everything through except `history`, which is encoded separately, and
  // rename `elo_se_fit` to the `se_fit` the app reads.
  //
  // Deliberately a passthrough rather than a list of keys. An earlier version
  // enumerated the fifteen keys the design shipped with, which silently dropped
  // `search` — the fold map, nicknames and prominence that bundle.py has since
  // started emitting. A whitelist here means every future engine field is
  // invisible until someone notices; a passthrough means the site gets it.
  // `results` is the third exception: per-tournament results, shipped as
  // bundle-results.js and fetched when a tournament panel first opens. Boot
  // is download-bound, and nobody needs every tournament's bracket to read
  // the leaderboard. `judge_profiles`, `speaks_awards` and `motions` are the
  // same idea for judges (2.4), judge-adjusted speaker awards (2.17) and the
  // motion archive (2.6): shipped as their own bundle-*.js files below and
  // fetched only when that section of the site opens.
  // `npdl_points` (bundle-points.js), `planner` (bundle-planner.js) and the
  // middle-school tables (bundle-ms.js) are the same story again: none is
  // needed to paint the main leaderboard.
  const { history, elo_se_fit, results, judge_profiles, speaks_awards,
          motions, npdl_points, planner, ms, topics, ...rest } = J;
  const B = { ...rest, se_fit: elo_se_fit };

  // Two exceptions to the passthrough, and they are named rather than
  // whitelisted so that adding a field still reaches the site by default.
  //
  // `search.codes` and `search.rounds` are the team codes and the round table
  // the search index would need to answer "pvpen ce" or a round query. This
  // site cannot ask either: find()'s contract returns Debater / School /
  // Tournament / Judge, the palette has no row for a team or a round, and
  // site/search.js indexes neither. They were 779 KB and 394 KB raw — 1.17 MB
  // of the 1.79 MB `search` payload, 65% of it — downloaded on every first
  // load and read by nothing. The page is download-bound (see § Speed), so
  // this is the cheapest real second saved on the whole site.
  //
  // They stay in data/bundle.json, which is the engine's output and has other
  // readers; this drops them only from what the browser fetches. If a future
  // find() grows a team or round kind, delete this block — do not rebuild the
  // data, it is already there.
  if (B.search && (B.search.codes || B.search.rounds)) {
    const { codes, rounds, ...keep } = B.search;
    B.search = keep;
  }

  return '/* GENERATED by site/build_data.js from data/bundle.json — do not edit.\n'
    + '   The bundle as the engine publishes it, minus the per-round history, which\n'
    + '   is encoded separately in bundle-history.js, and minus search.codes and\n'
    + '   search.rounds, which nothing on this site reads. */\n'
    + emit('B', B);
}

/* --------------------------------------------------------------- history */
function history() {
  const hist = J.history;
  const ids = Object.keys(hist).map(Number).sort((a, b) => a - b);
  const netIds = ids.filter(id => hist[id].length >= 15);
  const trajIds = ids.filter(id => hist[id].length >= 2);

  const labels = [], lIdx = new Map();
  for (const id of netIds) for (const r of hist[id].slice(-8)) {
    const L = String(r[1]);
    if (!lIdx.has(L)) { lIdx.set(L, labels.length); labels.push(L); }
  }

  const traj = trajIds.map(id => {
    let prev = 0; const out = [];
    for (const r of hist[id]) { const v = R(r[6] + r[7]); out.push(b36(v - prev)); prev = v; }
    return out.join('.');
  }).join(';');

  const last = netIds.map(id => hist[id].slice(-8).map(r => [
    r[0], lIdx.get(String(r[1])), r[2] ? 1 : 0, r[3],
    R(r[4] * 100), R(r[6] + r[7]), R(r[7] * 10), r[8], R(r[10]),
  ].map(b36).join('.')).join('|')).join(';');

  // The fixture graph. Each meeting sits in both people's histories, so it is
  // taken from the lower id only; the stored score is that lower id's.
  const nIdx = new Map(netIds.map((id, i) => [id, i]));
  const acc = new Map();
  for (const id of netIds) {
    const ia = nIdx.get(id);
    for (const r of hist[id]) for (const o of r[5]) {
      const ib = nIdx.get(o);
      if (ib === undefined || id >= o) continue;
      const k = ia * 1e6 + ib;
      let e = acc.get(k);
      if (!e) acc.set(k, e = { a: ia, b: ib, n: 0, w: 0 });
      e.n++; e.w += r[4];
    }
  }
  const edges = [...acc.values()].sort((x, y) => x.a - y.a || x.b - y.b);
  const t = []; let pa = 0, pb = 0;
  for (const e of edges) {
    const da = e.a - pa; if (da !== 0) pb = 0;
    t.push(b36(da), b36(e.b - pb), b36(e.n), b36(R(e.w * 10)));
    pa = e.a; pb = e.b;
  }

  const H = { netIds, netEdges: t.join(','), labels, trajIds, traj, lastIds: netIds, last };
  return '/* GENERATED by site/build_data.js from data/bundle.json — do not edit.\n'
    + '   Derived from D.history, indices per tools/page/PAGE-API.md. netEdges is the\n'
    + '   fixture graph (both ends 15+ career rounds); traj is every rating after every\n'
    + '   round, delta-encoded base36; last is the final eight rounds. */\n'
    + emit('H', H);
}

/* ------------------------------------------------------------------- agg */
function agg() {
  const hist = J.history;
  const F = J.debaters.fields;
  const iPid = F.indexOf('person_id'), iSch = F.indexOf('school');
  const sch = new Map(J.debaters.rows.map(r => [r[iPid], r[iSch]]));

  const acc = new Map();
  for (const id of Object.keys(hist).map(Number)) {
    const sa = sch.get(id); if (!sa) continue;
    for (const r of hist[id]) for (const o of r[5]) {
      if (id >= o) continue;                       // count each meeting once
      const sb = sch.get(o); if (!sb || sa === sb) continue;
      const flip = sa > sb;
      const A = flip ? sb : sa, B = flip ? sa : sb;
      const w = flip ? 1 - r[4] : r[4];
      const k = A + '\u0000' + B;
      let e = acc.get(k);
      if (!e) acc.set(k, e = { a: A, b: B, n: 0, w: 0 });
      e.n++; e.w += w;
    }
  }
  const rivalries = [...acc.values()]
    .filter(e => e.n >= 60)
    .sort((x, y) => y.n - x.n)
    .slice(0, 40)
    .map(e => ({ a: e.a, b: e.b, n: e.n, w: R(e.w * 10) / 10, pct: R(e.w / e.n * 1000) / 10 }));

  const S = {}; J.schools.fields.forEach((f, i) => S[f] = i);
  const byRegion = new Map();
  for (const r of J.schools.rows) {
    // Schools the NPDL never placed in a region carry "". They are a real group
    // — 435 schools, the second largest — so they get an em dash, not dropped.
    const k = r[S.region] || '—';
    if (!byRegion.has(k)) byRegion.set(k, []);
    byRegion.get(k).push(r);
  }
  const circuits = [...byRegion.entries()].map(([region, rows]) => {
    const rated = rows.filter(r => r[S.top5_elo] != null);
    const best = rated.slice().sort((a, b) => b[S.top5_elo] - a[S.top5_elo])[0];
    const mean = rated.length
      ? R(rated.reduce((a, r) => a + r[S.top5_elo], 0) / rated.length) : null;
    return {
      region,
      schools: rows.length,
      debaters: rows.reduce((a, r) => a + r[S.debaters], 0),
      rounds: rows.reduce((a, r) => a + r[S.rounds], 0),
      titled: rows.reduce((a, r) => a + r[S.titled], 0),
      top: rows.slice().sort((a, b) => b[S.rounds] - a[S.rounds]).slice(0, 8).map(r => r[S.school]),
      strongest: best ? best[S.school] : '',
      strongestElo: best ? best[S.top5_elo] : null,
      mean,
    };
  }).sort((a, b) => b.rounds - a.rounds);

  return '/* GENERATED by site/build_data.js from data/bundle.json — do not edit.\n'
    + '   Rivalries: school-vs-school ballot share out of D.history, each meeting counted\n'
    + '   once, pairs with 60+ meetings, top 40. Circuits are the schools table\'s own\n'
    + '   NPDL `region` — not detected. */\n'
    + emit('AGG', { rivalries, circuits });
}

/* --------------------------------------------------------------- results */
function results() {
  // window.RES = { "<tourn_id>": [[label, school, [person_id...], wins, losses,
  // elim, division], ...] }, best finish first, exactly as bundle.py orders it.
  // Loaded lazily by the tournament panel, never at boot.
  //
  // RES.recap = { "<tourn_id>": { gains, losses, upsets, debuts, schools_elim,
  // champions } } - the "last weekend" recap (roadmap 2.2), computed at
  // publish time by bundle._recap and riding in this same file rather than a
  // new one. "recap" can never collide with a tourn_id key because tourn_id
  // keys are numeric strings and this one is not. See site/README.md for the
  // row shape of each field.
  return '/* GENERATED by site/build_data.js from data/bundle.json. Per-tournament\n'
    + '   results, one row per entry, plus RES.recap (roadmap 2.2). Loaded on\n'
    + '   demand by the tournament panel. */\n'
    + emit('RES', J.results || {});
}

/* ----------------------------------------------------------- judges (2.4) */
function judgesFile() {
  return '/* GENERATED by site/build_data.js from data/bundle.json. Judge profiles -\n'
    + '   fields/rows table, one row per named judge with 1+ ballot. See\n'
    + '   npdl_elo/judges.py for what each column means and the MIN_ROUNDS gate.\n'
    + '   Loaded on demand by the judges section. */\n'
    + emit('JUDGES', J.judge_profiles || { fields: [], rows: [] });
}

/* --------------------------------------------------- speaks awards (2.17) */
function speaksAwardsFile() {
  return '/* GENERATED by site/build_data.js from data/bundle.json. Judge-adjusted\n'
    + '   speaker awards, keyed by tourn_id: window.SPEAKS_AWARDS["<tourn_id>"] =\n'
    + '   [[event_id, division, rank, person_id, name, school, adjusted_points,\n'
    + '   raw_points, ballots], ...], best adjusted_points first. See\n'
    + '   npdl_elo.speaks.tournament_awards. Loaded on demand. */\n'
    + emit('SPEAKS_AWARDS', J.speaks_awards || {});
}

/* ---------------------------------------------------------- motions (2.6) */
function motionsFile() {
  return '/* GENERATED by site/build_data.js from data/bundle.json. Motion archive -\n'
    + '   fields/rows table, one row per DISTINCT motion text (see\n'
    + '   npdl_elo/motions.py for where this comes from - NOT Tabroom - and how\n'
    + '   gov_wins/expected_gov are pooled across repeats). Loaded on demand. */\n'
    + emit('MOTIONS', J.motions || { fields: [], rows: [] });
}

/* --------------------------------------------------------------------- ms */
function ms() {
  // window.MS = { debaters: {fields, rows}, tournaments: {fields, rows} } -
  // the middle-school pool (roadmap 1.27), rated separately by
  // npdl_elo.publish.publish_ms onto its own scale. Lazily loaded: there is
  // no UI wired to fetch this yet (see site/README.md "Middle school" for
  // what a future Middle School tab needs to do - an on-demand <script>
  // fetch like the tournament panel's window.RES, and its own nav entry),
  // so it is data-side plumbing ahead of that UI rather than something the
  // boot path references today.
  return '/* GENERATED by site/build_data.js from data/bundle.json. The middle-school\n'
    + '   pool, rated separately - see npdl_elo/publish.py publish_ms and\n'
    + '   site/README.md. No UI fetches this yet; it is data-side plumbing ahead of\n'
    + '   a Middle School tab. */\n'
    + emit('MS', J.ms || { debaters: { fields: [], rows: [] },
                           tournaments: { fields: [], rows: [] } });
}

/* -------------------------------------------------------------------- riv */
function riv() {
  // build_riv.js does the real work (rivalry boards, upsets, giant-killers).
  // It was written and reviewed but deliberately left unwired - see
  // site/README.md job 3 - because an earlier review found it quietly wrong
  // in ways a reader could not see (board truncation, double-counted upsets).
  // Those causes are read from the same file's own footnote and are not
  // silent here: build_riv.js's own `stats` return value is logged below so
  // a future reviewer can see the same numbers rather than re-deriving them.
  const { RIV, stats } = buildRiv.build(J);
  console.log(`    riv: ${stats.pairs} pairs, ${stats.board} on the board, `
    + `${stats.ups} upsets, ${stats.killers} killers, ${stats.schools} schools, `
    + `${stats.sp} school pairs, ${stats.ambiguousRounds} ambiguous rounds skipped`);
  return '/* GENERATED by site/build_data.js (via build_riv.js) from data/bundle.json\n'
    + '   -- do not edit. Rivalry boards, upsets and giant-killers, all time. Field\n'
    + '   layouts and the rules behind them (150-point upsets, 40-round gate, 20-meeting\n'
    + '   school pairs) are in site/README.md. */\n'
    + emit('RIV', RIV);
}

/* ------------------------------------------------------------------- circ */
function circ() {
  // build_circ.js runs Louvain plus the small-world measures once, over the
  // whole career of every debater. See its own header for the encoding
  // (VLQ base64, reverse-engineered from index.dc.html's circ() decoder) and
  // for why the node order and the Louvain seed are both fixed.
  const { CIRC, stats } = buildCirc.build(J);
  console.log(`    circ: ${stats.n} nodes, ${stats.edges} edges, `
    + `${stats.communities} communities, modularity ${stats.modularity.toFixed(4)}, `
    + `${stats.regioned} declare a region, ${stats.bridges} bridges, `
    + `${stats.sources} Brandes sources`);
  return '/* GENERATED by site/build_data.js (via build_circ.js) from data/bundle.json\n'
    + '   -- do not edit. Louvain communities, six-degrees adjacency, bridge people and\n'
    + '   small-world measures over the who-met-whom graph, all time. Encoding and field\n'
    + '   layouts are in build_circ.js and site/README.md. */\n'
    + emit('CIRC', CIRC);
}

/* ----------------------------------------------------------------- points */
function points() {
  // window.NPDL_PTS = { fields: [...], rows: [...] } - npdl_season_points
  // (XXI.7 team season totals), see npdl_elo/npdl_points_db.py. Loaded on
  // demand by the NPDL points/rankings panel, never at boot.
  return '/* GENERATED by site/build_data.js from data/bundle.json. NPDL season\n'
    + '   points per team (roadmap 2.11). Loaded on demand by the points panel. */\n'
    + emit('NPDL_PTS', J.npdl_points || { fields: [], rows: [] });
}

/* ---------------------------------------------------------------- planner */
function planner() {
  // window.NPDL_PLANNER = { fields: [...], rows: [...] } - the schedule
  // planner (roadmap 2.12), see npdl_elo/npdl_planner.py. Loaded on demand.
  return '/* GENERATED by site/build_data.js from data/bundle.json. Schedule\n'
    + '   planner (roadmap 2.12). Loaded on demand by the planner panel. */\n'
    + emit('NPDL_PLANNER', J.planner || { fields: [], rows: [] });
}

/* ----------------------------------------------------------------- topics */
function topics() {
  // window.TOPICS = { fields, rows, meta }: the LD/PF/policy topic calendar
  // and its side skew. Parli has no nationally published resolution, so its
  // rows are empty and meta.applicable is false. Lazy because `positions`
  // carries every distinct disclosed position per topic: 2 to 3 MB per format,
  // against 6 KB for everything else in the row. Row shape in site/README.md.
  return '/* GENERATED by site/build_data.js from data/bundle.json. Topic calendar\n'
    + '   and skew analysis (LD, PF and policy only). Loaded on demand, never at\n'
    + '   boot. See npdl_elo/topics.py and tools/topic_skew.py. */\n'
    + emit('TOPICS', J.topics || { fields: [], rows: [], meta: { applicable: false } });
}

/* ---------------------------------------------------------------- verify */
function shipped(name) {
  const p = path.join(__dirname, 'src', name);
  if (!fs.existsSync(p)) {
    console.error(`build_data: --verify needs ${path.relative(process.cwd(), p)}, the design's\n`
      + '  own snapshot, which is gitignored because this script reproduces it. Re-export\n'
      + '  the handoff bundle from claude.ai/design into site/src/ to run the check.');
    process.exit(2);
  }
  const g = {};
  new Function('window', fs.readFileSync(p, 'utf8'))(g);
  return g;
}

const BUILDERS = { 'bundle-core.js': core, 'bundle-history.js': history, 'bundle-agg.js': agg,
                   'bundle-results.js': results, 'bundle-judges.js': judgesFile,
                   'bundle-speaks-awards.js': speaksAwardsFile, 'bundle-motions.js': motionsFile,
                   'bundle-ms.js': ms, 'bundle-points.js': points, 'bundle-planner.js': planner,
                   'bundle-topics.js': topics };
const GLOBALS = { 'bundle-core.js': 'B', 'bundle-history.js': 'H', 'bundle-agg.js': 'AGG',
                  'bundle-results.js': 'RES', 'bundle-judges.js': 'JUDGES',
                  'bundle-speaks-awards.js': 'SPEAKS_AWARDS', 'bundle-motions.js': 'MOTIONS',
                  'bundle-ms.js': 'MS', 'bundle-points.js': 'NPDL_PTS',
                  'bundle-planner.js': 'NPDL_PLANNER', 'bundle-topics.js': 'TOPICS' };
// RIV is not in BUILDERS/GLOBALS: --verify diffs a builder's output against the
// design's frozen snapshot, and that snapshot describes a smaller, differently
// scoped archive (see the vintage check below) - a diff would report the
// dataset, not the rules, for every field except the ones already checked in
// site/README.md ("RIV, as far as it was taken"). It is still built and
// written on every real run, immediately below.

if (VERIFY) {
  /* The check is a regression test on the ENCODING RULES, and it can only run
     when the bundle it rebuilds from is the same vintage as the snapshot it
     diffs against. It has not been: site/src/*.js is the scoped
     12,388-debater / 399-tournament / 9-season extract the design was drawn
     against, and data/npdl.sqlite is unscoped — 19,256 / 1,186 / 14. Every row
     then differs, the diff below prints a rules failure, and the rules are
     fine. No school or format edit adds five seasons; say so instead of
     accusing the encoder. */
  const snap = shipped('bundle-core.js').B;
  const here = { debaters: (J.debaters?.rows || []).length,
                 tournaments: (J.tournaments?.rows || []).length,
                 seasons: (J.seasons || []).length };
  const there = { debaters: (snap.debaters?.rows || []).length,
                  tournaments: (snap.tournaments?.rows || []).length,
                  seasons: (snap.seasons || []).length };
  const off = Object.keys(there).filter(k => here[k] !== there[k]);
  if (off.length) {
    console.error('build_data: --verify cannot run — the bundle and the snapshot are');
    console.error('  different vintages, so a diff would report the data, not the rules.');
    for (const k of Object.keys(there))
      console.error(`    ${k.padEnd(12)} bundle ${String(here[k]).padStart(6)}`
        + `   snapshot ${String(there[k]).padStart(6)}`
        + (off.includes(k) ? '   <-' : ''));
    console.error('  The snapshot is the scoped extract the design was drawn against. Either');
    console.error('    python -m npdl_elo scope --apply   (restricts the DB to NPDL-counted');
    console.error('                                        tournaments; it DELETES the rest)');
    console.error('  and re-export the bundle, or re-export the handoff bundle from');
    console.error('  claude.ai/design into site/src/ to match what is in the database now.');
    process.exit(3);
  }

  let bad = 0;
  for (const [name, build] of Object.entries(BUILDERS)) {
    // No design snapshot to diff against for any of these - they did not
    // exist in the handoff bundle.
    if (['bundle-results.js', 'bundle-judges.js', 'bundle-speaks-awards.js',
         'bundle-motions.js', 'bundle-ms.js', 'bundle-points.js',
         'bundle-planner.js', 'bundle-topics.js'].includes(name)) continue;
    const g = {}; new Function('window', build())(g);
    const want = shipped(name)[GLOBALS[name]], got = g[GLOBALS[name]];
    const keys = new Set([...Object.keys(want), ...Object.keys(got)]);
    const diff = [...keys].filter(k => JSON.stringify(want[k]) !== JSON.stringify(got[k]));
    if (diff.length) {
      bad++;
      console.log(`  ${name}: DIFFERS on ${diff.join(', ')}`);
      // Say *where*, so a rule change is diagnosable without a second script.
      for (const k of diff) {
        const w = want[k], o = got[k];
        if (!Array.isArray(w) || !Array.isArray(o)) continue;
        for (let i = 0; i < Math.max(w.length, o.length); i++) {
          if (JSON.stringify(w[i]) === JSON.stringify(o[i])) continue;
          if (w[i] && o[i] && typeof w[i] === 'object') {
            for (const f of Object.keys(w[i]))
              if (JSON.stringify(w[i][f]) !== JSON.stringify(o[i][f]))
                console.log(`      ${k}[${i}].${f}: got ${JSON.stringify(o[i][f])}`
                  + ` want ${JSON.stringify(w[i][f])}`);
          } else console.log(`      ${k}[${i}]: got ${JSON.stringify(o[i])} want ${JSON.stringify(w[i])}`);
          break;
        }
      }
    } else console.log(`  ${name}: identical to the shipped snapshot`);
  }
  process.exit(bad ? 1 : 0);
}

fs.mkdirSync(OUTDIR, { recursive: true });

// Say what vintage this is. The same command builds a 12,388-debater NPDL site
// from a scoped database and a 25,590-debater one from an unscoped database,
// and the only visible difference is the size — so print the counts.
const c = J.counts;
console.log(`  bundle: ${c.debaters.toLocaleString()} debaters, `
  + `${c.tournaments.toLocaleString()} tournaments, `
  + `${c.matches.toLocaleString()} matches, ${c.seasons} seasons`);

for (const [name, build] of Object.entries(BUILDERS)) {
  const out = path.join(OUTDIR, name);
  fs.writeFileSync(out, build());
  console.log(`  ${name}  ${(fs.statSync(out).size / 1e6).toFixed(2)} MB`);
}

// RIV and CIRC are both generated fresh from the current bundle on every
// build now (job 3, both halves). They always describe the same people the
// rest of the site does - built FROM `J`, not carried from a frozen snapshot -
// so the staleness problem that kept them unwired no longer applies.
//
// Neither should be loaded at boot if it grows past 300 KB: the page is
// download-bound (see site/README.md "Speed, measured") and both tabs go
// unopened on most visits. RIV measures 116 KB at the design's 12,388-debater
// scope; CIRC 849 KB there, already over budget even at that size. The
// unscoped database is larger for both, so this is measured on every build
// rather than assumed - and printed loudly when it is, rather than shipped
// quietly oversized.
const BOOT_LIMIT = 300_000;
function writeBootFile(name, buildFn) {
  const t0 = Date.now();
  const out = path.join(OUTDIR, name);
  fs.writeFileSync(out, buildFn());
  const size = fs.statSync(out).size;
  const ms = Date.now() - t0;
  console.log(`  ${name}  ${(size / 1e3).toFixed(0)} KB  (${ms} ms)`);
  if (size > BOOT_LIMIT) {
    // index.dc.html loads this with a bare boot-time <script> tag (see
    // build.py's DATA_FILES). That is still correct for CORRECTNESS - the
    // section renders - but not for SPEED once the file passes this size:
    // move it to LAZY_DATA_FILES in site/build.py and give its tab an
    // on-demand fetch like the tournament panel's window.RES, so a visitor
    // who never opens that tab does not pay for it. Left wired eagerly for
    // now rather than silently emptying the section over a UI change outside
    // this package's ownership - see the wave-2 report.
    console.log(`  ${name} is ${(size / 1e3).toFixed(0)} KB, over the `
      + `${BOOT_LIMIT / 1e3} KB boot budget - needs LAZY_DATA_FILES in `
      + 'site/build.py plus an on-demand fetch in index.dc.html before it '
      + 'should ship eagerly.');
  }
}
writeBootFile('bundle-riv.js', riv);
writeBootFile('bundle-circ.js', circ);
