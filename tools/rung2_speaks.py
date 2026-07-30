"""Rung 2: re-test the three partner mechanisms under the elite-weighted arbiter.

``partner_alpha``, ``mismatch_damp`` and ``partner_split`` were all built, all
measured across cs_partner.py / cs_bandfit.py / cs_tune.py, and all switched off
because none moved GLOBAL log loss. That is the expected result rather than a
refutation: 12,388 debaters' rounds drown out the few hundred where partner
carrying actually distorts a rating, and ``speak_split``'s own docstring states
the bug it exists to fix -

    "A debater who got ahead early and then partnered with someone weaker can
     stay ahead of them indefinitely on no further evidence."

- which is precisely the complaint. So all three are re-measured here against the
frozen elite weighting, where the rounds that matter carry up to 100x the weight
they carried in the sweeps that rejected them.

Two surfaces, because they answer different questions (see npdl_elo/elite.py):
MAX guards elite calibration, BOTH is where an ordering claim is observable.
Everything is reported as a PAIRED delta against the shipped configuration with a
standard error, because there are ~0.14 nats in total and an unpaired difference
of a few ten-thousandths is noise.

The global test-era log loss and the worst calibration bucket ride along as the
hard constraints, so a configuration that wins the arbiter by decalibrating is
visible rather than shortlisted.

Run: WORKERS=100 python3 tools/rung2_speaks.py
"""
from __future__ import annotations

import dataclasses
import itertools
import json
import math
import os
import sys
from concurrent.futures import ProcessPoolExecutor

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _paths import DATA, REPORTS, connect, params  # noqa: E402

from npdl_elo import elite, evaluate  # noqa: E402
from npdl_elo.ratings import load_matches, run_elo  # noqa: E402

MIN_GAMES = 3
EPS = 1e-12

CONN = connect()
MATCHES = load_matches(CONN)
CTX = evaluate.engine_context(CONN)
BASE = params()
VAL_START, TEST_START = evaluate.split_eras(MATCHES)
EW = elite.load(DATA / "elite_weights.json")
_BASE = json.load(open(REPORTS / "baseline.json"))
# The published epsilon is on the HYBRID (0.61964 + 2*se). These configurations
# change the Elo rating, and Elo alone scores worse than the hybrid it feeds -
# 0.62570 against 0.61964 - so checking Elo against the hybrid's epsilon fails
# every configuration including the shipped one, which is what the first run of
# this sweep did. The like-for-like guard for a RATE change is Elo's own baseline
# plus the same tolerance; the hybrid epsilon is then applied once, to whichever
# configuration is actually chosen, by rebuilding the hybrid on top of it.
_SURF = _BASE["constraint_surface"]
HYBRID_EPSILON = _BASE["epsilon"]["value"]
ELO_BASELINE = _SURF["elo"]["log_loss"]
EPSILON = ELO_BASELINE + 2 * _BASE["epsilon"]["paired_se"]

# One-at-a-time, so each mechanism's own marginal effect is attributable, plus a
# joint grid for the interactions the one-at-a-time sweep cannot see.
AXES = {
    "partner_alpha": [0.5, 0.55, 0.6, 0.7, 0.8],
    "mismatch_damp": [0.0, 0.25, 0.5, 1.0, 2.0],
    "partner_split": [0.0, 0.05, 0.10, 0.15, 0.25],
}
# The ramp: partner_split fitted band by band moved monotonically from 0.25 for a
# thin record to 0.07 for a veteran, which is what these two express.
RAMPS = [
    {},
    {"partner_split": 0.25, "partner_split_end": 0.07, "partner_split_tau": 12.0},
    {"partner_split": 0.25, "partner_split_end": 0.00, "partner_split_tau": 20.0},
]


def _ll(p):
    q = min(max(p.expected, EPS), 1 - EPS)
    return -(p.actual * math.log(q) + (1 - p.actual) * math.log(1 - q))


def evaluate_config(overrides: dict) -> dict:
    p = dataclasses.replace(BASE, **overrides)
    _, preds = run_elo(MATCHES, p, predict_from=None, **CTX)

    mx = elite.elite_loss(preds, EW, min_games=MIN_GAMES, shape=elite.SHAPE_MAX)
    bo = elite.elite_loss(preds, EW, min_games=MIN_GAMES, shape=elite.SHAPE_BOTH)
    conc = elite.elite_concordance(preds, EW)

    test = [q for q in preds if q.match.date[:10] >= TEST_START]
    gstats = evaluate.metrics(test, min_games=MIN_GAMES)
    cal = elite.calibration_ratio(test, min_games=MIN_GAMES)
    worst = cal["worst_ratio"]

    return {
        "ece": cal["ece"],
        "overrides": overrides,
        "elite_max": mx["elite_log_loss"],
        "elite_both": bo["elite_log_loss"],
        "ee_auc": conc.get("auc"),
        "ee_n": conc.get("n"),
        "global_test_ll": gstats["log_loss"],
        "global_test_acc": gstats["accuracy"],
        "worst_calib": worst,
        # Per-round losses, kept so the driver can pair against the baseline
        # without re-running anything.
        "_per_round": {q.match.match_id: _ll(q) for q in preds
                       if q.min_games >= MIN_GAMES},
    }


def paired(base_pr: dict, alt_pr: dict, shape: str) -> dict:
    shared = base_pr.keys() & alt_pr.keys()
    ws, ds = [], []
    for mid in shared:
        ws.append(EW.w(mid, shape))
        ds.append(alt_pr[mid] - base_pr[mid])
    sw = sum(ws)
    mean = sum(w * d for w, d in zip(ws, ds)) / sw
    var = sum(w * (d - mean) ** 2 for w, d in zip(ws, ds)) / sw
    n_eff = sw * sw / sum(w * w for w in ws)
    se = math.sqrt(var / n_eff) if n_eff > 0 else float("nan")
    return {"delta": mean, "se": se, "z": mean / se if se else float("nan")}


def main() -> None:
    workers = int(os.environ.get("WORKERS", "8"))
    configs = [{}]
    labels = ["shipped baseline"]

    for axis, values in AXES.items():
        for v in values:
            if v == getattr(BASE, axis):
                continue
            configs.append({axis: v})
            labels.append(f"{axis}={v}")
    for r in RAMPS[1:]:
        configs.append(r)
        labels.append("partner_split ramp "
                      f"{r['partner_split']}->{r['partner_split_end']}")
    grid = [dict(zip(AXES, combo)) for combo in itertools.product(*AXES.values())]
    for g in grid:
        if all(g[k] == getattr(BASE, k) for k in g):
            continue
        configs.append(g)
        labels.append("joint " + " ".join(f"{k[:5]}={v}" for k, v in g.items()))

    print(f"{len(configs)} configurations on {workers} workers")
    print(f"  Elo-scale epsilon {EPSILON:.5f} (Elo baseline {ELO_BASELINE:.5f} "
          f"+ 2 se); hybrid epsilon {HYBRID_EPSILON:.5f} applied to the winner",
          flush=True)

    with ProcessPoolExecutor(max_workers=workers) as ex:
        results = list(ex.map(evaluate_config, configs))

    base = results[0]
    base_pr = base["_per_round"]
    rows = []
    for label, r in zip(labels, results):
        pm = paired(base_pr, r["_per_round"], elite.SHAPE_MAX)
        pb = paired(base_pr, r["_per_round"], elite.SHAPE_BOTH)
        rows.append({
            "label": label, "overrides": r["overrides"],
            "elite_max": r["elite_max"], "elite_both": r["elite_both"],
            "d_max": pm["delta"], "se_max": pm["se"], "z_max": pm["z"],
            "d_both": pb["delta"], "se_both": pb["se"], "z_both": pb["z"],
            "ee_auc": r["ee_auc"],
            "global_test_ll": r["global_test_ll"],
            "worst_calib": r["worst_calib"], "ece": r["ece"],
            "passes_epsilon": r["global_test_ll"] <= EPSILON,
            "passes_calib": r["worst_calib"] <= 1.20,
        })

    print(f"\nONE AT A TIME (paired against the shipped configuration; negative "
          f"delta = better)")
    print(f"  {'configuration':<34}{'dMAX':>9}{'z':>7}{'dBOTH':>9}{'z':>7}"
          f"{'AUC':>8}{'test ll':>9}{'calib':>7}{'ece':>7}{'ok':>4}")
    print("  " + "-" * 94)
    singles = [r for r in rows if len(r["overrides"]) <= 3
               and not r["label"].startswith("joint")]
    for r in singles:
        ok = "y" if (r["passes_epsilon"] and r["passes_calib"]) else "NO"
        print(f"  {r['label']:<34}{r['d_max']:>+9.5f}{r['z_max']:>+7.1f}"
              f"{r['d_both']:>+9.5f}{r['z_both']:>+7.1f}{r['ee_auc']:>8.4f}"
              f"{r['global_test_ll']:>9.5f}{r['worst_calib']:>6.2f}x"
              f"{r['ece']:>7.4f}{ok:>4}")

    ok_rows = [r for r in rows if r["passes_epsilon"] and r["passes_calib"]
               and r["label"] != "shipped baseline"]
    print(f"\n  {len(ok_rows)} of {len(rows)-1} configurations satisfy both hard "
          f"constraints")
    for key, name in (("d_both", "BOTH"), ("d_max", "MAX")):
        best = sorted(ok_rows, key=lambda r: r[key])[:6]
        print(f"\n  best by paired {name} delta, constraints satisfied")
        for r in best:
            print(f"    {r['label']:<44}{r[key]:>+.5f} "
                  f"(z {r['z_both' if key=='d_both' else 'z_max']:+.1f})  "
                  f"AUC {r['ee_auc']:.4f}  test {r['global_test_ll']:.5f}")

    REPORTS.mkdir(exist_ok=True)
    dest = REPORTS / "rung2_speaks.json"
    json.dump({"epsilon_elo": EPSILON, "epsilon_hybrid": HYBRID_EPSILON, "baseline": rows[0], "rows": rows},
              open(dest, "w"), indent=1)
    print(f"\nwrote {dest}")


if __name__ == "__main__":
    main()
