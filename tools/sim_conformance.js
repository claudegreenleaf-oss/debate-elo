/* The JS side of tools/sim_conformance.py: run site/sim.js on a fixed field,
   seed and parameter set, and print the result as JSON so the Python side can
   diff it byte for byte against npdl_elo/sim.py's own run of the same input.

     node tools/sim_conformance.js '<json spec>'

   The spec is {"field":[...], "num_prelims":N, "break_size":N, "params":{...},
   "n_sims":N, "seed":N, "mode": "simulate" | "optimize", "roster": [...],
   "weights": {"a,b": w, ...}} (optimize mode only).
*/
'use strict';
const path = require('path');
global.window = {};
require(path.resolve(__dirname, '..', 'site', 'sim.js'));
const S = global.window.NPDLSim;

const spec = JSON.parse(process.argv[2]);
let out;
if (spec.mode === 'optimize') {
  const weightMap = spec.weights;
  const weightFn = (a, b) => {
    const key = a < b ? a + ',' + b : b + ',' + a;
    if (!(key in weightMap)) throw new Error('missing weight for ' + key);
    return weightMap[key];
  };
  out = { best: S.optimalPairing(spec.roster, weightFn), top_k: S.topKPairings(spec.roster, weightFn, spec.k || 5) };
} else {
  out = S.simulate(spec.field, spec.ratings || null, spec.num_prelims, spec.break_size,
    spec.params, spec.n_sims, spec.seed);
}
process.stdout.write(JSON.stringify(out));
