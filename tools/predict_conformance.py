"""Check that `site/predict.js` is the same model as `npdl_elo/predictor.py`.

A thousand real matchups are drawn from the walk, both implementations are run
on identical inputs, and the run fails if any probability differs by more than
1e-9. The cases are written to a JSON file first so the JavaScript side reads
exactly what Python saw rather than reconstructing it.

    python tools/predict_conformance.py

Needs node on the PATH. Deterministic: the sample is drawn with a fixed seed.
"""
from __future__ import annotations

import argparse
import json
import random
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from npdl_elo import predictor
from npdl_elo.config import DATA
from npdl_elo.ratings import EloParams
from tools.model_protocol import (SEED, cache_dir, load_causal_speaks,
                                  load_inputs)

ROOT = Path(__file__).resolve().parent.parent

RUNNER = r"""
const fs = require('fs');
const P = require(process.argv[2]);
const cases = JSON.parse(fs.readFileSync(process.argv[3], 'utf8'));
const model = P.makePredictor(cases.params);
const out = cases.cases.map(function (c) {
  const gov = c.gov.map(P.fromRow);
  const opp = c.opp.map(P.fromRow);
  return [model.predict(gov, opp, c.ctx)].concat(model.assemble(gov, opp, c.ctx));
});
fs.writeFileSync(process.argv[4], JSON.stringify(out));
"""


def collect(n: int, seed: int = SEED):
    """Snapshot both teams exactly as they stood before `n` sampled rounds.

    Sampling happens during the walk rather than afterwards, because a state is
    mutated in place as the walk proceeds and a reference kept for later would
    describe the debater at the end of their career instead of at the round.
    """
    params = EloParams(**json.loads((DATA / "elo_params.json").read_text()))
    matches, ctx = load_inputs()
    rng = random.Random(seed)
    original_assemble = predictor.assemble
    captured: list = []
    seen = 0

    def spy(gov, opp, context, alpha):
        # Reservoir sample so one pass suffices, and snapshot the states to rows
        # immediately: `walk` mutates them in place, so a reference kept for
        # later would describe the debater at the end of their career rather
        # than at this round.
        nonlocal seen
        seen += 1
        case = {
            "gov": [list(s.to_row()) for s in gov],
            "opp": [list(s.to_row()) for s in opp],
            "ctx": {"day": context.day, "is_elim": context.is_elim,
                    "n_ballots": context.n_ballots, "field_size": context.field_size,
                    "round_seq": context.round_seq, "division": context.division,
                    "school_gov": context.school_gov, "school_opp": context.school_opp,
                    "school_elo_gov": context.school_elo_gov,
                    "school_elo_opp": context.school_elo_opp},
        }
        if len(captured) < n:
            captured.append(case)
        else:
            j = rng.randrange(seen)
            if j < n:
                captured[j] = case
        return original_assemble(gov, opp, context, alpha)

    predictor.assemble = spy
    try:
        predictor.walk(matches, params, ctx["schools"], speaks=ctx["speaks"],
                       leagues=ctx["leagues"],
                       feature_speaks=load_causal_speaks(matches))
    finally:
        predictor.assemble = original_assemble
    return captured, params


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cases", type=int, default=1000)
    ap.add_argument("--tolerance", type=float, default=1e-9)
    ap.add_argument("--model", default=None,
                    help="predictor parameters (default data/predictor.json)")
    args = ap.parse_args()

    model_path = Path(args.model) if args.model else DATA / "predictor.json"
    if not model_path.exists():
        raise SystemExit(f"{model_path} does not exist; run tools/fit_predictor.py --final")
    model = predictor.Predictor.from_json(json.loads(model_path.read_text()))

    # The captured states are mutated in place by the rest of the walk, so the
    # rows are snapshotted into plain lists above and rebuilt here.
    raw, _params = collect(args.cases)
    cases = []
    expected = []
    for c in raw:
        gov = [predictor.PersonState.from_row(r) for r in c["gov"]]
        opp = [predictor.PersonState.from_row(r) for r in c["opp"]]
        ctx = predictor.Context(**c["ctx"])
        vec = predictor.assemble(gov, opp, ctx, model.partner_alpha)
        expected.append([model.predict(gov, opp, ctx)] + vec)
        cases.append(c)

    with tempfile.TemporaryDirectory() as td:
        td = Path(td)
        (td / "cases.json").write_text(json.dumps(
            {"params": model.to_json(), "cases": cases}))
        (td / "run.js").write_text(RUNNER)
        proc = subprocess.run(
            ["node", str(td / "run.js"), str(ROOT / "site" / "predict.js"),
             str(td / "cases.json"), str(td / "out.json")],
            capture_output=True, text=True)
        if proc.returncode:
            raise SystemExit(f"node failed:\n{proc.stderr}")
        got = json.loads((td / "out.json").read_text())

    worst = 0.0
    worst_at = None
    for i, (a, b) in enumerate(zip(expected, got)):
        if len(a) != len(b):
            raise SystemExit(f"case {i}: python produced {len(a)} numbers, node {len(b)}")
        for j, (x, yv) in enumerate(zip(a, b)):
            d = abs(x - yv)
            if d > worst:
                worst, worst_at = d, (i, j)
    label = ["probability"] + list(predictor.FEATURES)
    print(f"{len(expected)} cases, worst absolute difference {worst:.3e}"
          + (f" on {label[worst_at[1]]} of case {worst_at[0]}" if worst_at else ""))
    out = cache_dir() / "predict_conformance.json"
    out.write_text(json.dumps({"cases": len(expected), "worst": worst,
                               "tolerance": args.tolerance}, indent=2) + "\n")
    if worst > args.tolerance:
        print("FAIL: site/predict.js is not the same model as npdl_elo/predictor.py")
        return 1
    print("OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
