/* Which refs the shipped bundle actually has a row for.

   The search index carries entities the bundle's open-division filter drops, so
   a target can be unreachable for the page and reachable for the engine. Both
   arms of the live evaluation are restricted to this set — as targets AND as
   distractors — so they see the same corpus.

     node tools/search_eval_present.js site/dist/data/bundle-core.js > /tmp/present_refs.json
*/
'use strict';
const path = require('path');
global.window = {};
require(path.resolve(process.argv[2] || 'site/dist/data/bundle-core.js'));
const B = global.window.B;

function col(name, field) {
  const src = B[name], at = src.fields.indexOf(field);
  if (at < 0) throw new Error(name + ' has no ' + field);
  return src.rows.map(r => r[at]);
}
process.stdout.write(JSON.stringify({
  debater: col('debaters', 'person_id'),
  school: col('schools', 'school'),
  tournament: col('tournaments', 'tourn_id'),
  judge: col('judges', 'judge_id')
}));
