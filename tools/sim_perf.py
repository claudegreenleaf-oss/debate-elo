"""The wave 2 sim performance bar: 2,000 simulations of a 60-team, 5-prelim
tournament, timed inside headless Chromium (not Node -- the number that
matters is what a debater's browser actually pays), under 3 seconds.

    .venv/bin/python tools/sim_perf.py
    .venv/bin/python tools/sim_perf.py --n-sims 2000 --teams 60 --rounds 5 --break-size 16

Prints the measured wall time and exits nonzero if it does not clear the bar,
so this can gate a CI step later without anyone having to read the number.
"""
from __future__ import annotations

import argparse
import json
import pathlib

LAUNCH_ARGS = ["--disable-gpu", "--disable-software-rasterizer",
              "--disable-accelerated-2d-canvas"]

SIM_JS = pathlib.Path(__file__).resolve().parents[1] / "site" / "sim.js"

HARNESS = """
<!doctype html><html><head><meta charset="utf-8"></head><body>
<script>{sim_js}</script>
<script>
window.__runSim = function(field, numPrelims, breakSize, params, nSims, seed) {{
  const t0 = performance.now();
  const result = window.NPDLSim.simulate(field, null, numPrelims, breakSize, params, nSims, seed);
  const t1 = performance.now();
  return {{ ms: t1 - t0, breakProbSum: result.break_prob.reduce((a,b) => a+b, 0),
           teams: result.teams.length }};
}};
</script>
</body></html>
"""


def build_field(n_teams: int, seed: int = 1) -> list[dict]:
    # A simple deterministic linear spread; the point of this harness is
    # timing, not realism, so it does not need the real rating distribution.
    return [{"id": i, "rating": 1200.0 + (i * 37 % 500)} for i in range(n_teams)]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--n-sims", type=int, default=2000)
    ap.add_argument("--teams", type=int, default=60)
    ap.add_argument("--rounds", type=int, default=5)
    ap.add_argument("--break-size", type=int, default=16)
    ap.add_argument("--budget-ms", type=float, default=3000.0)
    ap.add_argument("--repeats", type=int, default=3,
                    help="run this many times and report the median, so a "
                         "cold-start JIT warmup does not decide the number")
    args = ap.parse_args()

    from playwright.sync_api import sync_playwright

    field = build_field(args.teams)
    params = {"side_adv": -10.0, "partner_alpha": 0.8}
    html = HARNESS.format(sim_js=SIM_JS.read_text())

    times = []
    with sync_playwright() as p:
        browser = p.chromium.launch(args=LAUNCH_ARGS)
        page = browser.new_page()
        page.set_content(html)
        for _ in range(args.repeats):
            out = page.evaluate(
                "([field, rounds, brk, params, n, seed]) => "
                "window.__runSim(field, rounds, brk, params, n, seed)",
                [field, args.rounds, args.break_size, params, args.n_sims, 2026],
            )
            times.append(out["ms"])
        browser.close()

    times.sort()
    median = times[len(times) // 2]
    result = {
        "n_sims": args.n_sims, "teams": args.teams, "rounds": args.rounds,
        "break_size": args.break_size, "runs_ms": times, "median_ms": median,
        "budget_ms": args.budget_ms, "pass": median < args.budget_ms,
    }
    print(json.dumps(result, indent=2))
    return 0 if result["pass"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
