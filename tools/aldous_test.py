"""Aldous's variance-stabilising update against the conventional logistic.

An open question from *Elo Ratings and the Sports Model* S2.1: conventional Elo
updates by K*(actual-expected), which satisfies the balance relation between the
update function and the win-probability function, but so does a second solution
that additionally holds the VARIANCE of the rating change constant. Aldous
suggests testing it on real ratings and does not answer it.

Scored the way everything else here is: forward-chaining out-of-sample log loss
on a held-out era, per format, with every other parameter held fixed so the only
difference is the update shape.
"""
from __future__ import annotations
import json, sys, dataclasses
sys.path.insert(0, ".")
from npdl_elo import config, db, evaluate
from npdl_elo.ratings import EloParams, load_matches

def score(matches, params, test_start, ctx):
    out = evaluate.evaluate_final(matches, params, test_start, min_games=3, ctx=ctx)
    a = out.get("all") or {}
    return a.get("log_loss"), a.get("accuracy"), a.get("n")

MODE = 'aldous'


def main():
    global MODE
    args = sys.argv[1:]
    if args and args[0] in ("aldous", "margin"):
        MODE = args.pop(0)
    fmts = args or list(config.RATED_FORMATS)
    print(f"{'format':8}{'update':>22}{'log loss':>11}{'accuracy':>10}{'n':>9}")
    for fmt in fmts:
        config.set_format(fmt)
        conn = db.connect()
        pth = config.data_file("elo_params.json")
        base = EloParams(**json.loads(pth.read_text())) if pth.exists() else EloParams()
        matches = load_matches(conn)
        _, test_start = evaluate.split_eras(matches)
        ctx = evaluate.engine_context(conn)
        rows = []
        variants = [("conventional", dataclasses.replace(base, variance_stabilised=False))]
        if MODE == "aldous":
            variants.append(("variance-stabilised",
                             dataclasses.replace(base, variance_stabilised=True)))
        else:
            # Margin comparison. If the fit left margin_weight at zero there is
            # nothing to compare, so give both arms a weight to work with.
            w = base.margin_weight or 0.2
            variants = [
                ("no margin", dataclasses.replace(base, margin_weight=0.0)),
                ("linear blend", dataclasses.replace(base, margin_weight=w, margin_joint=False)),
                ("joint additive", dataclasses.replace(base, margin_weight=w, margin_joint=True)),
            ]
        for label, p in variants:
            ll, acc, n = score(matches, p, test_start, ctx)
            rows.append((label, ll, acc, n))
            print(f"{fmt:8}{label:>22}{ll:>11.5f}{acc*100:>9.2f}%{n:>9,}")
        best = min(rows, key=lambda r: r[1])
        print(f"{'':8}{'best':>22}{best[1]:>11.5f}   {best[0]}\n")
        conn.close()

if __name__ == "__main__":
    main()
