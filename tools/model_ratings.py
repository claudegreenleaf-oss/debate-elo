"""Candidates (a), (b) and (d): rating systems that are not the shipped Elo.

- **(a) Bradley-Terry, batch, time-decayed, L2-regularised.** Elo is the online
  approximation of exactly this model, so the honest question is whether the
  approximation is costing anything. Fitted in chronological blocks: at each
  block boundary the model refits on every earlier match with an exponential
  weight on age, then forecasts the block. Nothing in a block can reach its own
  forecast.
- **(b) TrueSkill-style Gaussian ratings.** Each debater carries a mean and a
  variance; a team is the weighted sum of its members; the update is the exact
  two-team closed form rather than a factor graph, which is all a 2v2 with no
  partial credit needs. Between-round dynamics inflate the variance, which is
  what lets a rating move again after a layoff.
- **(d) Ensembles.** A logit-space pool of the shipped Elo, Glicko-2 and
  whichever of (a) and (b) helps, with weights fitted on the validation era.

Every model is scored through `tools.model_protocol`, on the same rounds, and
its per-round probabilities are written to `.cache/` for the final table.

    python tools/model_ratings.py --which bt
    python tools/model_ratings.py --which trueskill
    python tools/model_ratings.py --which glicko
"""
from __future__ import annotations

import argparse
import json
import math
import sys
import time
from datetime import date as _date
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from tools.model_baseline import save as save_scored
from tools.model_protocol import (TEST_START, VAL_END, VAL_START, Scored,
                                  cache_dir, log_loss, load_inputs, summarise)

EPS = 1e-12


def _ord(s: str) -> int:
    return _date(int(s[:4]), int(s[5:7]), int(s[8:10])).toordinal()


def _scored(name: str, rows: list[tuple]) -> Scored:
    """rows: (match_id, tourn_id, prob, actual, min_games), any order."""
    rows = sorted(rows)
    a = np.array(rows, dtype=np.float64)
    return Scored(name, tuple(int(r[0]) for r in rows), a[:, 2], a[:, 3],
                  a[:, 1].astype(np.int64), a[:, 4].astype(np.int64))


# --- (a) Bradley-Terry -------------------------------------------------------

def _bt_fit(rows, n_people, lam, theta0):
    """L2-penalised Bradley-Terry by L-BFGS on the exact gradient.

    `rows` is (indices, signs, y, weight) in CSR-ish form. Written out rather
    than handed to sklearn because the design is one row per match with four
    non-zeros, the penalty must not touch the side term, and warm starting from
    the previous block is what makes a per-block refit affordable at all.
    """
    from scipy.optimize import minimize

    idx, sgn, y, w = rows

    # The likelihood is a weighted SUM, not a mean. Dividing it by the weight
    # total was the first version and it was wrong in a way that looked like a
    # verdict: the penalty then outweighed ten thousand rounds of evidence, every
    # theta collapsed to zero and Bradley-Terry "scored" 0.6930, which is exactly
    # log 2 and means the model had learned nothing at all. On this scale lam is
    # readable as a prior worth `lam` rounds of evidence per debater.
    def obj(z):
        theta = z[:n_people]
        side = z[n_people]
        margin = (theta[idx] * sgn).sum(axis=1) + side
        p = 1.0 / (1.0 + np.exp(-np.clip(margin, -40, 40)))
        ll = -np.sum(w * (y * np.log(np.clip(p, EPS, 1)) +
                          (1 - y) * np.log(np.clip(1 - p, EPS, 1))))
        pen = lam * float(theta @ theta)
        g = np.zeros_like(z)
        r = w * (p - y)
        np.add.at(g, idx.ravel(), (r[:, None] * sgn).ravel())
        g[n_people] = r.sum()
        g[:n_people] += 2.0 * lam * theta
        return ll + pen, g

    res = minimize(obj, theta0, jac=True, method="L-BFGS-B",
                   options={"maxiter": 400, "ftol": 1e-12, "gtol": 1e-8})
    if not np.isfinite(res.x).all():
        raise ValueError("Bradley-Terry fit diverged")
    return res.x


def run_bt(matches, lam: float, half_life: float, block_days: int,
           predict_from: str, predict_to: str, name: str) -> Scored:
    people = sorted({p for m in matches for p in m.gov + m.opp})
    pid = {p: i for i, p in enumerate(people)}
    n_people = len(people)

    usable = [m for m in matches if len(m.gov) and len(m.opp)]
    usable.sort(key=lambda m: (m.date[:10], m.sort_key, m.match_id))
    lo, hi = _ord(predict_from), _ord(predict_to) if predict_to != "9999" else 10 ** 9

    # One padded index/sign row per match. Teams of one or two, so four slots
    # with a zero sign for the absent partner keeps the array rectangular.
    K = max(max(len(m.gov), len(m.opp)) for m in usable) * 2
    idx_all = np.zeros((len(usable), K), dtype=np.int64)
    sgn_all = np.zeros((len(usable), K), dtype=np.float64)
    y_all = np.array([m.gov_score for m in usable], dtype=np.float64)
    day_all = np.array([_ord(m.date[:10]) for m in usable], dtype=np.float64)
    for r, m in enumerate(usable):
        for j, p in enumerate(m.gov):
            idx_all[r, j] = pid[p]
            sgn_all[r, j] = 1.0 / len(m.gov)
        for j, p in enumerate(m.opp):
            idx_all[r, K // 2 + j] = pid[p]
            sgn_all[r, K // 2 + j] = -1.0 / len(m.opp)

    z = np.zeros(n_people + 1)
    seen: dict[int, int] = {}
    out: list[tuple] = []
    blocks: dict[int, list[int]] = {}
    for r, m in enumerate(usable):
        d = int(day_all[r])
        if lo <= d < hi:
            blocks.setdefault(d // block_days, []).append(r)
        else:
            for p in m.gov + m.opp:
                seen[p] = seen.get(p, 0) + 1

    for key in sorted(blocks):
        cut = key * block_days
        train = np.where(day_all < cut)[0]
        if len(train):
            w = np.exp(-(cut - day_all[train]) * math.log(2.0) / half_life)
            z = _bt_fit((idx_all[train], sgn_all[train], y_all[train], w),
                        n_people, lam, z)
        theta, side = z[:n_people], z[n_people]
        for r in blocks[key]:
            m = usable[r]
            margin = float((theta[idx_all[r]] * sgn_all[r]).sum() + side)
            p = 1.0 / (1.0 + math.exp(-max(-40.0, min(40.0, margin))))
            out.append((m.match_id, m.tourn_id, p, m.gov_score,
                        min(seen.get(q, 0) for q in m.gov + m.opp)))
        for r in blocks[key]:
            for q in usable[r].gov + usable[r].opp:
                seen[q] = seen.get(q, 0) + 1
    return _scored(name, out)


# --- (b) TrueSkill-style Gaussian -------------------------------------------

def _v_w(t: float) -> tuple[float, float]:
    """Truncated-Gaussian correction terms for a win.

    The tail form below 6 sigma is the standard guard: `norm.pdf / norm.cdf`
    is 0/0 in float there, and returning the asymptote keeps a blowout from
    producing a NaN rating that then poisons every later round.
    """
    from math import erfc, exp, pi, sqrt
    if t < -6.0:
        v = -t
        return v, 1.0
    pdf = exp(-0.5 * t * t) / sqrt(2.0 * pi)
    cdf = 0.5 * erfc(-t / sqrt(2.0))
    v = pdf / max(cdf, 1e-300)
    return v, v * (v + t)


def run_trueskill(matches, mu0: float, sigma0: float, beta: float, tau: float,
                  side: float, alpha: float, predict_from: str, predict_to: str,
                  name: str) -> Scored:
    """Team skill is a weighted sum of its members.

    With ``alpha`` 0.5 the team is the plain mean, which is what standard
    TrueSkill does for equal-size teams once the scale is absorbed into beta.
    Above that the stronger partner carries more, mirroring the Elo's
    ``partner_alpha``: in parli one debater can very nearly carry a round, and a
    plain mean says they cannot.
    """
    from math import erfc, sqrt

    usable = sorted([m for m in matches if len(m.gov) and len(m.opp)],
                    key=lambda m: (m.date[:10], m.sort_key, m.match_id))
    mu: dict[int, float] = {}
    s2: dict[int, float] = {}
    last: dict[int, int] = {}
    seen: dict[int, int] = {}
    lo = predict_from
    hi = predict_to
    out: list[tuple] = []
    tau2 = tau * tau
    beta2 = beta * beta

    def weights(team):
        r = sorted(((mu.get(p, mu0), p) for p in team), reverse=True)
        if len(r) == 1:
            return {r[0][1]: 1.0}
        return {r[0][1]: alpha, r[1][1]: 1.0 - alpha}

    for m in usable:
        day = _ord(m.date[:10])
        everyone = m.gov + m.opp
        for p in everyone:
            if p not in mu:
                mu[p], s2[p], last[p] = mu0, sigma0 * sigma0, day
            else:
                # Skill drifts while nobody is watching, so uncertainty grows
                # with elapsed days rather than with rounds played.
                s2[p] += tau2 * max(0, day - last[p]) / 30.0
                last[p] = day

        wg, wo = weights(m.gov), weights(m.opp)
        mu_g = sum(w * mu[p] for p, w in wg.items())
        mu_o = sum(w * mu[p] for p, w in wo.items())
        var = sum(w * w * s2[p] for p, w in wg.items()) + \
              sum(w * w * s2[p] for p, w in wo.items())
        c = sqrt(2.0 * beta2 + var)
        t_pred = (mu_g - mu_o + side) / c
        p_gov = 0.5 * erfc(-t_pred / sqrt(2.0))

        if lo <= m.date[:10] < hi:
            out.append((m.match_id, m.tourn_id, p_gov, m.gov_score,
                        min(seen.get(q, 0) for q in everyone)))
        for q in everyone:
            seen[q] = seen.get(q, 0) + 1

        # A tied ballot is a draw and carries no directional information under
        # this update, so it only shrinks uncertainty; treating it as half a win
        # for each side would move both ratings in opposite directions on
        # evidence that says neither.
        if m.gov_score == 0.5:
            continue
        gov_won = m.gov_score > 0.5
        t = (mu_g - mu_o + side) / c if gov_won else (mu_o - mu_g - side) / c
        v, w_ = _v_w(t)
        for team, wts, sign in ((m.gov, wg, 1.0 if gov_won else -1.0),
                                (m.opp, wo, -1.0 if gov_won else 1.0)):
            for p, wt in wts.items():
                mu[p] += sign * wt * s2[p] / c * v
                s2[p] = max(s2[p] * (1.0 - wt * wt * s2[p] / (c * c) * w_), 1e-6)
    return _scored(name, out)


# --- (d) pooling -------------------------------------------------------------

def logit(p):
    p = np.clip(p, 1e-9, 1 - 1e-9)
    return np.log(p / (1 - p))


def fit_pool(probs: list[np.ndarray], actual: np.ndarray):
    """Logistic pool: weights and an intercept, fitted by L-BFGS on log loss.

    Pooling in logit space rather than averaging probabilities, because an
    average of two calibrated forecasts is underconfident by construction and
    the pool should be able to sharpen as well as hedge.
    """
    from scipy.optimize import minimize
    Z = np.column_stack([logit(p) for p in probs] + [np.ones(len(actual))])

    def obj(w):
        m = Z @ w
        p = 1.0 / (1.0 + np.exp(-np.clip(m, -40, 40)))
        ll = -np.mean(actual * np.log(np.clip(p, EPS, 1)) +
                      (1 - actual) * np.log(np.clip(1 - p, EPS, 1)))
        g = Z.T @ (p - actual) / len(actual)
        return ll, g

    w0 = np.zeros(Z.shape[1])
    w0[0] = 1.0
    return minimize(obj, w0, jac=True, method="L-BFGS-B").x


def apply_pool(w, probs: list[np.ndarray]) -> np.ndarray:
    Z = np.column_stack([logit(p) for p in probs] + [np.ones(len(probs[0]))])
    return 1.0 / (1.0 + np.exp(-np.clip(Z @ w, -40, 40)))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--which", required=True,
                    choices=("bt", "trueskill", "glicko", "whr"))
    ap.add_argument("--quick", action="store_true")
    args = ap.parse_args()

    matches, ctx = load_inputs()
    results: dict = {}

    if args.which == "bt":
        # lam reaches down to 0.05 because the first honest sweep settled at the
        # weakest penalty it was offered.
        grid = [(0.5, 1500.0, 28)] if args.quick else [
            (lam, hl, 28)
            for lam in (0.05, 0.15, 0.4, 1.0, 2.5)
            for hl in (700.0, 1500.0, 4000.0, 100000.0)
        ]
        best, best_ll = None, float("inf")
        for lam, hl, bd in grid:
            t0 = time.perf_counter()
            s = run_bt(matches, lam, hl, bd, VAL_START, VAL_END, "bt_val")
            ll = log_loss(s.prob, s.actual)
            print(f"  bt lam={lam} half_life={hl} block={bd}: val {ll:.5f} "
                  f"({time.perf_counter() - t0:.0f}s)", flush=True)
            if ll < best_ll:
                best, best_ll = (lam, hl, bd), ll
        results["val"] = {"lam": best[0], "half_life": best[1], "block_days": best[2],
                          "log_loss": best_ll}
        save_scored(run_bt(matches, *best, VAL_START, VAL_END, "bt_val"))
        t0 = time.perf_counter()
        s = run_bt(matches, *best, TEST_START, "9999", "bt_test")
        results["fit_seconds"] = time.perf_counter() - t0
        save_scored(s)
        results["test"] = summarise(s.prob, s.actual)

    elif args.which == "trueskill":
        # beta, tau and sigma0 all reach past where the first sweep settled:
        # it pinned beta at 9.0 and tau at 0.2, both the old maxima, and a
        # parameter resting on a bound means the bound was the constraint.
        grid = [(25.0, 8.333, 4.166, 0.083, 0.0, 0.5)] if args.quick else [
            (25.0, s0, beta, tau, side, alpha)
            for s0 in (8.333, 12.0)
            for beta in (4.166, 6.0, 9.0, 12.0, 16.0, 22.0)
            for tau in (0.0, 0.083, 0.2, 0.4, 0.8)
            for side in (0.0, -0.1, -0.25)
            for alpha in (0.5, 0.65, 0.8)
        ]
        best, best_ll = None, float("inf")
        for cfg in grid:
            s = run_trueskill(matches, *cfg, VAL_START, VAL_END, "ts_val")
            ll = log_loss(s.prob, s.actual)
            if ll < best_ll:
                best, best_ll = cfg, ll
        print(f"  best trueskill {best}: val {best_ll:.5f}", flush=True)
        results["val"] = {"config": list(best), "log_loss": best_ll}
        save_scored(run_trueskill(matches, *best, VAL_START, VAL_END, "ts_val"))
        t0 = time.perf_counter()
        s = run_trueskill(matches, *best, TEST_START, "9999", "ts_test")
        results["fit_seconds"] = time.perf_counter() - t0
        save_scored(s)
        results["test"] = summarise(s.prob, s.actual)

    elif args.which == "whr":
        # Whole-History Rating is the time-dynamic Bradley-Terry that candidate
        # (a)'s block-refitted version approximates, and it is already built
        # here, so it is measured under the same protocol rather than rebuilt.
        from npdl_elo.evaluate import evaluate_whr
        from npdl_elo.whr import WHRParams
        grid = [(0.0003, 2.0)] if args.quick else [
            (w2, vg) for w2 in (0.0001, 0.0003, 0.001, 0.003) for vg in (1.0, 2.0, 4.0)]
        best, best_ll = None, float("inf")
        for w2, vg in grid:
            wp = WHRParams(w2=w2, virtual_games=vg)
            preds = evaluate_whr(matches, wp, VAL_START)
            rows = [(p.match.match_id, p.match.tourn_id, p.expected, p.actual, p.min_games)
                    for p in preds if VAL_START <= p.match.date[:10] < VAL_END]
            s = _scored("whr_val", rows)
            ll = log_loss(s.prob, s.actual)
            print(f"  whr w2={w2} virtual_games={vg}: val {ll:.5f}", flush=True)
            if ll < best_ll:
                best, best_ll = (w2, vg), ll
        results["val"] = {"w2": best[0], "virtual_games": best[1], "log_loss": best_ll}
        wp = WHRParams(w2=best[0], virtual_games=best[1])
        preds = evaluate_whr(matches, wp, VAL_START)
        rows = [(p.match.match_id, p.match.tourn_id, p.expected, p.actual, p.min_games)
                for p in preds if VAL_START <= p.match.date[:10] < VAL_END]
        save_scored(_scored("whr_val", rows))
        t0 = time.perf_counter()
        preds = evaluate_whr(matches, wp, TEST_START)
        results["fit_seconds"] = time.perf_counter() - t0
        rows = [(p.match.match_id, p.match.tourn_id, p.expected, p.actual, p.min_games)
                for p in preds if p.match.date[:10] >= TEST_START]
        s = _scored("whr_test", rows)
        save_scored(s)
        results["test"] = summarise(s.prob, s.actual)

    else:
        from npdl_elo.ratings import GlickoParams, run_glicko
        best, best_ll = None, float("inf")
        combos = [(0.3, 0.0)] if args.quick else [
            (tau, side) for tau in (0.3, 0.5, 0.8) for side in (0.0, -10.0, -20.0)]
        for tau, side in combos:
            gp = GlickoParams(tau=tau, side_adv=side)
            _, preds, _, _ = run_glicko(matches, gp, predict_from=VAL_START)
            rows = [(p.match.match_id, p.match.tourn_id, p.expected, p.actual, p.min_games)
                    for p in preds if VAL_START <= p.match.date[:10] < VAL_END]
            s = _scored("glicko_val", rows)
            ll = log_loss(s.prob, s.actual)
            print(f"  glicko tau={tau} side={side}: val {ll:.5f}", flush=True)
            if ll < best_ll:
                best, best_ll = (tau, side), ll
        results["val"] = {"tau": best[0], "side_adv": best[1], "log_loss": best_ll}
        gp = GlickoParams(tau=best[0], side_adv=best[1])
        t0 = time.perf_counter()
        _, preds, _, _ = run_glicko(matches, gp, predict_from=VAL_START)
        results["fit_seconds"] = time.perf_counter() - t0
        for era, lo, hi in (("val", VAL_START, VAL_END), ("test", TEST_START, "9999")):
            rows = [(p.match.match_id, p.match.tourn_id, p.expected, p.actual, p.min_games)
                    for p in preds if lo <= p.match.date[:10] < hi]
            s = _scored(f"glicko_{era}", rows)
            save_scored(s)
            if era == "test":
                results["test"] = summarise(s.prob, s.actual)

    print(json.dumps(results, indent=2, default=float))
    out = cache_dir() / f"ratings_{args.which}.json"
    out.write_text(json.dumps(results, indent=2, sort_keys=True, default=float) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
