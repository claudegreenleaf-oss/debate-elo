"""What is ``speak_credit`` actually buying? Four speaks maps, one engine.

Why this exists
---------------
``tools/speak_credit_sweep.py`` says the term wins: -0.00455 nats on the test
era, z -5.3, every stated constraint passing. It does not say WHY, and the
mechanism matters more than the number here, because the same sweep also shows
the whole rating scale inflating by +58 points and the Grandmaster population
going 166 -> 804.

The suspicion the sweep itself raises: mean clamped own-z is +0.418 on the side
that WON a round and -0.407 on the side that LOST. So ``1 + c*z`` is mostly a
bigger step for winners and a smaller one for losers - which is a win/loss K
asymmetry, a mechanism that contains no speaker information at all and that the
engine could implement without ever reading the speaker_points table. If that
component is the whole gain, the term is misnamed, its evidence is not evidence
for reading speaks, and it should be built and measured as what it is.

The decomposition
-----------------
z as it stands mixes three things. Each control removes one and keeps the rest,
on IDENTICAL coverage (the same 82.4% of debater-rounds carry a value in every
map, so nothing here is a coverage effect):

    real          z as load_speaks returns it: judge-generosity + result +
                  who-inside-the-team, all three.
    outcome       z replaced by the mean z of everyone on that side's outcome
                  (won / lost / split). Keeps ONLY the result asymmetry, and
                  carries zero per-debater information. If this reproduces the
                  gain, speak_credit is an asymmetric K wearing a speaker's
                  name.
    centred       z minus the mean z of the debaters scored in that round.
                  Removes the round-level "this judge scored this room high"
                  effect, which is about a third of z's variance and is an
                  undeclared round-quality weight sitting on top of panel_exp
                  and field_exp. Keeps result and within-team.
    side_centred  z minus the mean z of the debater's OWN side. Removes the
                  round effect AND the result asymmetry, leaving only "who
                  inside this partnership spoke better" - the question
                  speak_split asks. If the gain survives here, it really is
                  per-debater speaker credit.

Validation era only, on purpose. The test era was spent once by
speak_credit_sweep.py on the pre-registered winner. This is a mechanism
diagnostic, not a second bite at the acceptance bar, and nothing here may be
used to pick a shipped value.

The scale column is reported for every arm because it is the other half of the
question: whichever component drives the log-loss gain, we need to know whether
it is the same component that drives the inflation.

Run (on the box):
    WORKERS=13 ~/pw-venv/bin/python tools/speak_credit_controls.py
"""
from __future__ import annotations

import dataclasses
import json
import math
import os
import sys
from concurrent.futures import ProcessPoolExecutor

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _paths import DATA, REPORTS, connect, params  # noqa: E402

from npdl_elo import evaluate  # noqa: E402
from npdl_elo.ratings import (EloParams, load_matches,  # noqa: E402
                              load_schools, run_elo)

MIN_GAMES = 3
EPS = 1e-12
CS = [0.20, 0.40]                 # 0.40 won the validation sweep; 0.20 for shape
ARMS = ["real", "outcome", "outcome_all", "centred", "side_centred"]
# If the winning mechanism is "take a bigger step", the engine already has a
# number for that and it was fitted by tools/simple_elo.py. These arms move it
# instead of adding a sixth: k_init and k_final scaled together, speak_credit
# off. A sixth number is only worth arguing about if it buys something the
# fifth cannot.
K_FACTORS = [1.1, 1.2, 1.4]

CONN = connect()
MATCHES = load_matches(CONN)
CTX = evaluate.engine_context(CONN)
VAL_START, TEST_START = evaluate.split_eras(MATCHES)
BASE = params()
TITLES = json.load(open(DATA / "titles.json"))


def _clamp(z: float) -> float:
    return 2.0 if z > 2.0 else (-2.0 if z < -2.0 else z)


def _raw(v):
    return v[0] if isinstance(v, tuple) else v


def build_maps() -> dict[str, dict]:
    """The four maps, over exactly the keys the real one has."""
    speaks = CTX["speaks"]
    out = {"real": dict(speaks), "outcome": {}, "outcome_all": {},
           "centred": {}, "side_centred": {}}

    # The conditional means the engine would be using if it only knew the
    # result. Computed over the same clamped values speak_credit consumes.
    tot = {1: [0.0, 0], 0: [0.0, 0], -1: [0.0, 0]}
    for m in MATCHES:
        won = 0 if m.gov_score == 0.5 else (1 if m.gov_score > 0.5 else -1)
        for side, sgn in ((m.gov, won), (m.opp, -won)):
            for pid in side:
                v = speaks.get((m.match_id, pid))
                if v is not None:
                    tot[sgn][0] += _clamp(_raw(v))
                    tot[sgn][1] += 1
    cond = {k: (s / n if n else 0.0) for k, (s, n) in tot.items()}

    for m in MATCHES:
        won = 0 if m.gov_score == 0.5 else (1 if m.gov_score > 0.5 else -1)
        present = []
        for which, (side, sgn) in enumerate(((m.gov, won), (m.opp, -won))):
            for pid in side:
                # Same term, on every debater-round rather than the 82.4% that
                # happen to carry a speaker score. If this matches "outcome",
                # the speaker_points table is not being used for anything.
                out["outcome_all"][(m.match_id, pid)] = cond[sgn]
                v = speaks.get((m.match_id, pid))
                if v is not None:
                    present.append((pid, _raw(v), sgn, which))
        if not present:
            continue
        rmean = sum(z for _, z, _, _ in present) / len(present)
        smean = {}
        for which in (0, 1):
            zs = [z for _, z, _, w in present if w == which]
            if zs:
                smean[which] = sum(zs) / len(zs)
        for pid, z, sgn, which in present:
            k = (m.match_id, pid)
            out["outcome"][k] = cond[sgn]
            out["centred"][k] = z - rmean
            out["side_centred"][k] = z - smean[which]
    return out


MAPS = build_maps()


def _ll(p) -> float:
    q = min(max(p.expected, EPS), 1 - EPS)
    return -(p.actual * math.log(q) + (1 - p.actual) * math.log(1 - q))


def job(spec) -> dict:
    """One arm at one value: validation loss, per-round losses, and the scale.

    predict_from is None so a single forward pass gives both the prediction
    stream (filtered to the validation era, identical to the sweep's) and the
    final state the peak/title table needs.
    """
    kind, arm, c = spec
    ctx = dict(CTX)
    if kind == "credit":
        ctx["speaks"] = MAPS[arm]
        p = dataclasses.replace(BASE, speak_credit=c)
    else:
        # No sixth number: the fifth one, moved. k_init and k_final scale
        # together so the shape of the schedule is untouched and only the step
        # size changes.
        p = dataclasses.replace(BASE, k_init=BASE.k_init * c,
                                k_final=BASE.k_final * c)
    state, preds = run_elo(MATCHES, p, predict_from=None, **ctx)
    val = [q for q in preds
           if VAL_START <= q.match.date[:10] < TEST_START]
    st = evaluate.metrics(val, min_games=MIN_GAMES)
    per = {q.match.match_id: _ll(q) for q in val if q.min_games >= MIN_GAMES}
    min_rounds = TITLES.get("min_rounds", 12)
    peaks = sorted(state.peak[p] for p in state.peak
                   if state.games.get(p, 0) >= min_rounds)
    n = len(peaks)
    row = {"arm": arm, "c": c, "val_ll": st["log_loss"], "n": st["n"],
           "mean_peak": sum(peaks) / n, "p99_peak": peaks[int(n * 0.99)]}
    for t in TITLES["titles"]:
        row[t["code"]] = sum(1 for v in peaks if v >= t["cutoff"])
    return {**row, "per": per}


def pair(per_a: dict, per_b: dict) -> tuple[float, float]:
    shared = per_a.keys() & per_b.keys()
    d = [per_b[m] - per_a[m] for m in shared]
    mean = sum(d) / len(d)
    var = sum((x - mean) ** 2 for x in d) / (len(d) - 1)
    return mean, math.sqrt(var / len(d))


def main() -> None:
    workers = int(os.environ.get("WORKERS", "14"))
    groups = [[("credit", a, c) for a in ARMS] for c in CS]
    groups.append([("k", f"K x{f:.2f}", f) for f in K_FACTORS])
    specs = [("credit", "real", 0.0)] + [s for g in groups for s in g]
    print(f"{len(MATCHES):,} matches | val {VAL_START} | test {TEST_START}")
    print(f"coverage per map: " + ", ".join(
        f"{a} {len(MAPS[a]):,}" for a in ARMS))
    print(f"running {len(specs)} arms on {workers} workers", flush=True)
    with ProcessPoolExecutor(max_workers=workers) as ex:
        rows = list(ex.map(job, specs))
    by = {(r["arm"], r["c"]): r for r in rows}
    base = by[("real", 0.0)]

    codes = [t["code"] for t in TITLES["titles"]]
    print(f"\nVALIDATION ERA ({VAL_START} to {TEST_START}, n={base['n']:,})"
          f"  -- test era NOT touched here")
    print(f"  {'arm':<14}{'c':>6}{'val ll':>10}{'delta':>10}{'se':>9}{'z':>7}"
          f"{'mean peak':>11}" + "".join(f"{c:>7}" for c in codes))
    print("  " + "-" * (57 + 11 + 7 * len(codes)))
    print(f"  {'shipped':<14}{0.0:>6.2f}{base['val_ll']:>10.5f}"
          f"{0.0:>10.5f}{0.0:>9.5f}{'':>7}{base['mean_peak']:>11.1f}"
          + "".join(f"{base[c]:>7,}" for c in codes))
    out = []
    for g in groups:
        for kind, a, c in g:
            r = by[(a, c)]
            d, se = pair(base["per"], r["per"])
            z = d / se
            print(f"  {a:<14}{c:>6.2f}{r['val_ll']:>10.5f}{d:>+10.5f}"
                  f"{se:>9.5f}{z:>7.1f}{r['mean_peak']:>11.1f}"
                  + "".join(f"{r[c2]:>7,}" for c2 in codes))
            out.append({k: v for k, v in r.items() if k != "per"}
                       | {"kind": kind, "delta_vs_shipped": d,
                          "paired_se": se, "z": z})
        print()
    print("  negative delta = better than speak_credit=0")
    print("  'outcome' carries NO per-debater speaker information: it is the")
    print("  round result and nothing else. Whatever share of the gain it")
    print("  reproduces is not evidence for reading speaker points.")
    print("  'K x..' adds no parameter at all; it moves the one the engine has.")

    dest = REPORTS / "speak_credit_controls.json"
    json.dump({"val_start": VAL_START, "test_start": TEST_START,
               "min_games": MIN_GAMES, "arms": ARMS, "cs": CS,
               "k_factors": K_FACTORS,
               "base_params": "data/elo_params.json",
               "shipped": {k: v for k, v in base.items() if k != "per"},
               "rows": out,
               "note": "validation era only; the test era was spent once by "
                       "tools/speak_credit_sweep.py and nothing here may be "
                       "used to pick a shipped value"},
              open(dest, "w"), indent=1)
    print(f"\nwrote {dest}")


if __name__ == "__main__":
    main()
