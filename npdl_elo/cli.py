"""Command line interface: python -m npdl_elo <command>"""
from __future__ import annotations

import argparse
import json
import logging
import sys
from dataclasses import asdict

from . import build as build_mod
from . import bundle as bundle_mod
from . import db, evaluate, publish as publish_mod, report, scope as scope_mod, speaks
import os

from .config import DATA, REPORTS, ROOT, WORKERS
from .ratings import EloParams, load_matches

PARAMS_PATH = DATA / "elo_params.json"
DIVISIONS = ("open", "novice", "jv", "middle")


def _load_params() -> EloParams:
    if PARAMS_PATH.exists():
        return EloParams(**json.loads(PARAMS_PATH.read_text()))
    return EloParams()


def _matches(conn, args):
    """All rated matches.

    Ratings always use every division: novice and open pools are connected by
    the debaters who move between them, and splitting the data would discard
    that link. `--division` filters the report, not the ratings.
    """
    matches = load_matches(conn)
    if not matches:
        sys.exit("No matches in the database. Run `python -m npdl_elo build` first.")
    return matches


def _division(args) -> str | None:
    div = getattr(args, "division", None)
    return None if div in (None, "all") else div


# --- commands ----------------------------------------------------------------

def cmd_build(args):
    build_mod.build(refresh=args.refresh, expand=not args.no_expand,
                    workers=args.workers)


def cmd_stats(args):
    conn = db.connect()
    q = lambda s: conn.execute(s).fetchone()[0]  # noqa: E731
    print("Dataset")
    print(f"  tournaments   {q('SELECT COUNT(*) FROM tournaments')}")
    print(f"  parli events  {q('SELECT COUNT(*) FROM events')}")
    print(f"  rounds        {q('SELECT COUNT(*) FROM rounds')}")
    print(f"  matches       {q('SELECT COUNT(*) FROM matches')}")
    print(f"  ballots       {q('SELECT COUNT(*) FROM ballots')}")
    print(f"  debaters      {q('SELECT COUNT(*) FROM debaters')}")
    print(f"  named         {q('SELECT COUNT(*) FROM debaters WHERE last_name IS NOT NULL')}")
    print(f"  gov win rate  {q('SELECT ROUND(AVG(gov_score),4) FROM matches')}")
    print("\nBy season")
    rows = conn.execute(
        "SELECT t.season, COUNT(DISTINCT t.tourn_id) tn, COUNT(m.match_id) mn"
        " FROM tournaments t LEFT JOIN matches m USING (tourn_id)"
        " GROUP BY 1 ORDER BY 1"
    ).fetchall()
    for r in rows:
        print(f"  {r['season']}   {r['tn']:>3} tournaments   {r['mn']:>6} matches")
    print("\nBy division")
    for r in conn.execute(
        "SELECT e.division, COUNT(m.match_id) n FROM events e"
        " LEFT JOIN matches m USING (event_id) GROUP BY 1 ORDER BY 2 DESC"
    ):
        print(f"  {r['division'] or '?':<8} {r['n']}")


def cmd_tune(args):
    conn = db.connect()
    matches = _matches(conn, args)
    val_start, test_start = evaluate.split_eras(matches)
    if not val_start:
        sys.exit("Not enough history to split eras.")
    print(f"{len(matches)} matches | validation from {val_start} | test from {test_start}")

    # The tuner must see exactly what production sees, or it optimises a
    # different engine from the one that ships.
    ectx = evaluate.engine_context(conn)
    # base= matters: tune_elo builds each candidate from the search grid, and
    # anything outside the grid would otherwise fall back to the dataclass
    # default. Since the winner is written straight back over elo_params.json,
    # omitting this would quietly switch off every mechanism the grid does not
    # mention - the speaks fusion, the home-league term, monotone_result.
    best, info, top = evaluate.tune_elo(
        matches, val_start, test_start, n_samples=args.samples,
        min_games=args.min_games, division=_division(args), ctx=ectx,
        base=_load_params(),
    )
    print(f"\nBest validation log loss: {info['val_log_loss']:.5f}  ({info['configs']} configs)")
    print("Top configurations:")
    for ll, p in top[:8]:
        print(f"  {ll:.5f}  K {p.k_init:>4.0f}->{p.k_final:<4.0f} tau {p.k_tau:>4.0f}"
              f"  side {p.side_adv:>+5.0f}  panel^{p.panel_exp}  carry {p.season_carry}"
              f"  elim x{p.elim_weight}")

    PARAMS_PATH.write_text(json.dumps(asdict(best), indent=1), encoding="utf-8")
    print(f"\nSaved tuned parameters -> {PARAMS_PATH}")

    final = evaluate.evaluate_final(matches, best, test_start,
                                    min_games=args.min_games,
                                    division=_division(args), ctx=ectx)
    (REPORTS / "evaluation.json").write_text(json.dumps(final, indent=1), encoding="utf-8")
    _print_eval(final)


def cmd_eval(args):
    conn = db.connect()
    matches = _matches(conn, args)
    params = _load_params()
    _, test_start = evaluate.split_eras(matches)
    ectx = evaluate.engine_context(conn)
    final = evaluate.evaluate_final(matches, params, test_start,
                                    min_games=args.min_games,
                                    division=_division(args), ctx=ectx)
    _print_eval(final)
    print("\nEngine comparison (test era, experienced debaters)")
    comp = evaluate.compare_engines(matches, params, test_start,
                                    min_games=args.min_games,
                                    division=_division(args), ctx=ectx)
    for name in ("elo", "glicko2"):
        s = comp[name]
        if s and s.get("n"):
            print(f"  {name:<8} log loss {s['log_loss']:.4f}   acc {s['accuracy']*100:5.1f}%"
                  f"   brier {s['brier']:.4f}   skill {s['skill']*100:5.2f}%   n={s['n']}")
    (REPORTS / "evaluation.json").write_text(
        json.dumps({"final": final, "comparison": comp}, indent=1), encoding="utf-8"
    )


def _print_eval(final: dict):
    print("\nOut-of-sample accuracy on the held-out test era")
    print(f"  {'subset':<22}{'n':>7}{'log loss':>11}{'accuracy':>11}{'brier':>9}{'skill':>9}")
    for key, label in (
        ("all", "all predictions"), ("min_games_5", ">=5 prior rounds"),
        ("min_games_10", ">=10 prior rounds"), ("min_games_20", ">=20 prior rounds"),
    ):
        s = final.get(key) or {}
        if not s.get("n"):
            continue
        print(f"  {label:<22}{s['n']:>7}{s['log_loss']:>11.4f}"
              f"{s['accuracy']*100:>10.1f}%{s['brier']:>9.4f}{s['skill']*100:>8.2f}%")
    base = (final.get("all") or {}).get("baseline_log_loss")
    if base:
        print(f"  (no-information baseline log loss: {base:.4f})")
    print("\nCalibration (experienced debaters)")
    print(f"  {'bucket':<12}{'n':>7}{'predicted':>12}{'observed':>11}")
    for row in final.get("calibration", []):
        print(f"  {row['bin']:<12}{row['n']:>7}{row['predicted']:>12.3f}{row['observed']:>11.3f}")


def cmd_rank(args):
    conn = db.connect()
    matches = _matches(conn, args)
    params = _load_params()

    if args.season:
        # A season board is the standing as that season ended, not today's.
        rows = report.season_leaderboard(
            conn, matches, params, season=args.season,
            min_games=args.min_games, limit=args.limit, division=_division(args),
        )
        if not rows:
            sys.exit(f"No rated debates in the {args.season} season.")
        cols = ["rank", "name", "school", "elo", "change", "peak", "rounds",
                "wins", "win_pct"]
        print(f"NPDL parliamentary debate Elo — {args.division}, "
              f"{args.season}-{str(args.season + 1)[2:]} season"
              f"  (rating as the season finished)")
        print(report.render_table(rows, cols))
        print("\n->", report.write_csv(
            rows, f"leaderboard_{args.division}_{args.season}.csv", cols))
        return

    rows = report.leaderboard(
        conn, matches, params, min_games=args.min_games,
        season=None, limit=args.limit, division=_division(args),
    )
    cols = ["rank", "name", "school", "elo", "peak_elo", "glicko2", "glicko2_rd",
            "rounds", "win_pct", "seasons"]
    title = f"NPDL parliamentary debate Elo — {args.division}, all-time"
    print(title)
    print(report.render_table(rows, cols))
    print("\n->", report.write_csv(rows, f"leaderboard_{args.division}_alltime.csv", cols))


def cmd_teams(args):
    conn = db.connect()
    matches = _matches(conn, args)
    rows = report.team_table(
        conn, matches, _load_params(), min_rounds=args.min_games,
        season=args.season, limit=args.limit, division=_division(args),
    )
    cols = ["rank", "team", "school", "team_elo", "rounds", "win_pct", "seasons"]
    print(f"Partnership ratings — {args.division}")
    print(report.render_table(rows, cols))
    print("\n->", report.write_csv(rows, "teams.csv", cols))


def cmd_scope(args):
    """Restrict the dataset to the tournaments the NPDL rankings counted."""
    conn = db.connect()
    res = scope_mod.resolve(conn, refresh=args.refresh)
    print(f"{'season':<8}{'source':<14}{'listed':>7}{'kept':>7}   coverage note")
    for season, info in sorted(res["seasons"].items()):
        note = ""
        if info["missing_from_db"]:
            note = f"{len(info['missing_from_db'])} listed ids had no usable Tabroom data"
        if info["unmatched_names"]:
            note = (f"{len(info['unmatched_names'])} names unmatched "
                    f"(e.g. {', '.join(info['unmatched_names'][:3])})")
        print(f"{season:<8}{info['mode']:<14}{info['listed']:>7}"
              f"{info['resolved']:>7}   {note}")
    print(f"\nranked set: {len(res['keep'])} tournaments; "
          f"{len(res['drop'])} outside it")
    if args.apply:
        out = scope_mod.apply(conn, res["keep"])
        print(f"dropped {out['dropped']} tournaments from the database")
    else:
        print("(dry run - pass --apply to restrict the database)")


def cmd_publish(args):
    """Clean the raw ingest and materialise ratings + views for SQL use."""
    conn = db.connect()
    print("Cleaning ...")
    for k, v in publish_mod.clean(conn).items():
        print(f"  {k:32} {v}")
    print("\nPublishing ratings and views ...")
    facts = publish_mod.publish(conn, _load_params())
    for k, v in facts.items():
        print(f"  {k:32} {v}")
    if not args.no_csv:
        print("\nExports:")
        for path in publish_mod.export_csv(conn):
            print("  ", path)
    print(f"\nDatabase ready: {DATA / 'npdl.sqlite'}")
    print("  try:  sqlite3 data/npdl.sqlite \"SELECT name, school, elo, rounds"
          " FROM v_debaters ORDER BY elo DESC LIMIT 20\"")


def cmd_serve(args):
    """Serve the built page on localhost.

    Opening a 20 MB file over file:// is fine, but a local server makes it
    shareable on the LAN and removes any size ceiling, so the page can carry the
    full dataset instead of a trimmed one.
    """
    import functools, http.server, socketserver, webbrowser
    out = REPORTS / "debate-elo.html"
    if not out.exists():
        cmd_page(args)
    handler = functools.partial(http.server.SimpleHTTPRequestHandler,
                                directory=str(REPORTS))
    socketserver.TCPServer.allow_reuse_address = True
    with socketserver.TCPServer(("", args.port), handler) as httpd:
        url = f"http://localhost:{args.port}/debate-elo.html"
        print(f"serving {REPORTS} at {url}\nctrl-c to stop")
        if not args.no_open:
            webbrowser.open(url)
        try:
            httpd.serve_forever()
        except KeyboardInterrupt:
            print("\nstopped")


def cmd_page(args):
    """Export the client-side bundle and render the standalone search page."""
    import subprocess, sys as _sys
    conn = db.connect()
    path = bundle_mod.write(conn, _load_params())
    size = os.path.getsize(path) / 1e6
    print(f"bundle  {path}  ({size:.2f} MB)")
    out = REPORTS / "debate-elo.html"
    tool = ROOT / "tools" / "make_page.py"
    subprocess.run([_sys.executable, str(tool), path, str(out)], check=True)
    print(f"\nOpen it directly - no server needed:\n  {out}")


def cmd_ask(args):
    """Answer a natural-language question, or open a prompt if none is given."""
    from . import ask as ask_mod
    conn = db.connect()
    print("building the index ...", flush=True)
    asker = ask_mod.Asker(conn)
    print(f"  {asker.vocab.describe()['phrases']:,} vocabulary phrases, "
          f"{len(asker.linker.candidates):,} entity forms\n")

    def answer(question: str) -> None:
        result = asker.ask(question)
        print(ask_mod.format_answer(result))
        tried = result.get("readings_tried")
        if tried and tried > 1:
            print(f"  ({tried} readings tried; "
                  f"{result.get('readings_scored', 1)} produced rows)")

    if args.question:
        answer(" ".join(args.question))
        return
    print("Ask a question, or a blank line to quit. Examples:")
    for ex in ("best winrate in 2019 of a partnership",
               "highest speaks from Tim Zhu",
               "vesta thomas MLK round 3 opponents",
               "top 5 judges by ballots",
               "who did keira chatwin partner with"):
        print(f"  {ex}")
    print()
    while True:
        try:
            q = input("ask> ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return
        if not q:
            return
        try:
            answer(q)
        except Exception as exc:                       # keep the prompt alive
            print(f"  could not answer: {exc}")
        print()


def cmd_speaks(args):
    """The speaker-point dataset and its data-quality audit.

    Speaker points are NOT in the displayed rating. The published Elo is the
    simplified engine - ballots only, no speaks fusion, no speaker-point margin.

    They ARE in the head-to-head calculator, which is a prediction rather than a
    rating and is allowed to use anything that correlates: prior speaker form as
    engine features, the round's margin in the update, and the speaks fusion on the
    elaborate rating it uses internally. Never as a forecast of the round that
    produced them - tests/test_leakage.py enforces that. See the README.
    """
    conn = db.connect()
    report_ = speaks.audit(conn)
    print("Speaker-point data quality")
    print(f"  events with speaks     {report_['events_with_speaks']}")
    print(f"  scales detected        {report_['events_by_scale']}")
    print(f"  events unnormalisable  {report_['events_unnormalisable']}")
    print(f"  awards recorded        {report_['awards_total']}")
    print(f"  usable after cleaning  {report_['awards_valid']}")
    print(f"  rejected               {report_['awards_rejected']}"
          f"  (missing {report_['rejected_missing']},"
          f" zero {report_['rejected_zero']},"
          f" negative {report_['rejected_negative']},"
          f" off-scale {report_['rejected_out_of_band']})")
    print(f"  normalised to z-score  {report_['normalised']}")
    print(f"  judges modelled        {report_['judges_modelled']}"
          f"  (generosity sd {report_['judge_effect_sd']} z,"
          f" range {report_['judge_effect_range']})")

    rows = speaks.by_debater(
        conn, min_ballots=args.min_games, season=args.season,
        division=_division(args), 
    )[: args.limit]
    cols = ["rank", "name", "school", "z_adj_mean", "z_mean", "scale", "avg",
            "avg_trimmed", "best", "ballots", "dropped"]
    print("\nSpeaker points — z_adj_mean normalises for tournament scale AND judge"
          "\ngenerosity; raw averages are not comparable across tournaments.")
    print(report.render_table(rows, cols))
    print("\n->", report.write_csv(rows, "speaker_points.csv", cols))


def cmd_profile(args):
    conn = db.connect()
    matches = _matches(conn, args)
    pid = args.person
    if not pid.isdigit():
        row = conn.execute(
            "SELECT person_id, display_name FROM debaters WHERE display_name LIKE ?"
            " ORDER BY display_name LIMIT 10", (f"%{pid}%",)
        ).fetchall()
        if not row:
            sys.exit(f"No debater matching {pid!r}")
        if len(row) > 1:
            print("Multiple matches:")
            for r in row:
                print(f"  {r['person_id']}  {r['display_name']}")
            return
        pid = row[0]["person_id"]
    prof = report.profile(conn, matches, _load_params(), int(pid))
    print(f"{prof['name']}   (person {prof['person_id']})")
    print(f"  Elo {prof['elo']}   peak {prof['peak_elo']}   "
          f"{prof['wins']}/{prof['rounds']} rounds")
    print(f"  Tournaments: {len(prof['tournaments'])}")
    print("  Partners: " + ", ".join(f"{p['name'].split(' (')[0]} ({p['rounds']})"
                                     for p in prof['partners'][:6]))
    print(f"\n  {'date':<12}{'side':<6}{'result':<8}{'expected':<10}{'elo after':<11}opponents")
    for h in prof["history"][-40:]:
        res = {1.0: "W", 0.0: "L"}.get(h["score"], f"{h['score']:.2f}")
        opps = " & ".join(o.split(" (")[0] for o in h["opponents"])
        print(f"  {h['date']:<12}{h['side']:<6}{res:<8}{h['expected']:<10.3f}"
              f"{h['rating_after']:<11.1f}{opps}")
    (REPORTS / f"profile_{prof['person_id']}.json").write_text(
        json.dumps(prof, indent=1), encoding="utf-8")


def main(argv=None):
    ap = argparse.ArgumentParser(prog="npdl_elo", description=__doc__)
    ap.add_argument("-v", "--verbose", action="store_true")
    sub = ap.add_subparsers(dest="cmd", required=True)

    def common(p, div_default="open"):
        p.add_argument("--division", default=div_default,
                       choices=[*DIVISIONS, "all"])
        p.add_argument("--min-games", type=int, default=10, dest="min_games")
        p.add_argument("--season", type=int, default=None)
        p.add_argument("--limit", type=int, default=100)

    p = sub.add_parser("build", help="discover, download and ingest all NPDL tournaments")
    p.add_argument("--refresh", action="store_true", help="ignore cached HTTP responses")
    p.add_argument("--no-expand", action="store_true", help="current season only")
    p.add_argument("--workers", type=int, default=WORKERS,
                   help="concurrent download workers (global rate limit is unchanged)")
    p.set_defaults(func=cmd_build)

    p = sub.add_parser("stats", help="dataset summary")
    p.set_defaults(func=cmd_stats)

    p = sub.add_parser("tune", help="fit Elo hyperparameters to out-of-sample accuracy")
    common(p)
    p.add_argument("--samples", type=int, default=400)
    p.set_defaults(func=cmd_tune, min_games=3)

    p = sub.add_parser("eval", help="report accuracy of the saved parameters")
    common(p)
    p.set_defaults(func=cmd_eval, min_games=3)

    p = sub.add_parser("rank", help="debater leaderboard")
    common(p)
    p.set_defaults(func=cmd_rank)

    p = sub.add_parser("teams", help="partnership leaderboard")
    common(p)
    p.set_defaults(func=cmd_teams, min_games=6)

    p = sub.add_parser("scope", help="restrict data to NPDL ranking-counted tournaments")
    p.add_argument("--apply", action="store_true", help="actually delete the rest")
    p.add_argument("--refresh", action="store_true")
    p.set_defaults(func=cmd_scope)

    p = sub.add_parser("publish", help="clean the data and materialise ratings + views")
    p.add_argument("--no-csv", action="store_true")
    p.set_defaults(func=cmd_publish)

    p = sub.add_parser("page", help="build the standalone search page (one HTML file)")
    p.set_defaults(func=cmd_page)

    p = sub.add_parser("serve", help="serve the page on localhost (no size limit)")
    p.add_argument("--port", type=int, default=8777)
    p.add_argument("--no-open", action="store_true")
    p.set_defaults(func=cmd_serve)

    p = sub.add_parser("ask", help="ask a natural-language question")
    p.add_argument("question", nargs="*", help="the question; omit for a prompt")
    p.set_defaults(func=cmd_ask)

    p = sub.add_parser("speaks", help="speaker-point dataset, cleaned and normalised")
    common(p)
    p.set_defaults(func=cmd_speaks)

    p = sub.add_parser("profile", help="one debater's record and rating history")
    common(p)
    p.add_argument("person", help="person id or part of a name")
    p.set_defaults(func=cmd_profile)

    args = ap.parse_args(argv)
    logging.basicConfig(
        level=logging.INFO if args.verbose else logging.WARNING,
        format="%(levelname)s %(message)s",
    )
    args.func(args)


if __name__ == "__main__":
    main()
