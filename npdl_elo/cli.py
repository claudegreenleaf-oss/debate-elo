"""Command line interface: python -m npdl_elo <command>"""
from __future__ import annotations

import argparse
import json
import logging
import sys
from dataclasses import asdict
from pathlib import Path

from . import build as build_mod
from . import bundle as bundle_mod
from . import db, evaluate, publish as publish_mod, report, scope as scope_mod, speaks
import os

from . import config
from .config import DATA, ROOT, WORKERS
from .discover import ID_CEILING
from .ratings import EloParams, load_matches

# Artefact locations follow the active format, so they are resolved per call
# rather than bound at import. For parli they resolve to the original paths.
PARAMS_NAME = "elo_params.json"
DIVISIONS = ("open", "novice", "jv", "middle")


def _params_path():
    return config.data_file(PARAMS_NAME)


def _reports():
    return config.reports_dir()


def _site_dist(fmt: str) -> Path:
    """Where `site` writes for one format.

    Parli keeps the original `site/dist` - deploy.sh, bookmarks and the site
    verifier all hardcode it, and it is the only one anything actually
    publishes. Every other format gets a sibling `site/dist-<fmt>` so it can be
    built and inspected without overwriting what deploy.sh reads.
    """
    name = "dist" if fmt == config.DEFAULT_FORMAT else f"dist-{fmt}"
    return ROOT / "site" / name


def _load_params() -> EloParams:
    path = _params_path()
    if path.exists():
        return EloParams(**json.loads(path.read_text()))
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
    if args.shards and args.shards > 1:
        from . import parallel_build
        parallel_build.build_parallel(fmt=args.fmt, workers=args.shards,
                                      from_cache=args.from_cache or
                                      args.fmt != config.DEFAULT_FORMAT)
        return
    build_mod.build(refresh=args.refresh, expand=not args.no_expand,
                    workers=args.workers, fmt=args.fmt,
                    from_cache=args.from_cache)


def cmd_crawl(args):
    """Download every tournament dump in an id range, format-independent.

    This warms the shared cache rather than building any one format: a dump
    holds every event at that tournament, so one sweep serves all four.
    """
    from . import discover as discover_mod
    res = discover_mod.crawl(start=args.start, stop=args.stop,
                             workers=args.workers, refresh=args.refresh)
    print(f"requested {res['requested']} ids; {res['found']} held usable data")
    print("Now rebuild each format:  python -m npdl_elo --format <f> build")


def cmd_classify(args):
    """Build the classification manifest: one parse of the cache for all formats."""
    from . import discover as discover_mod
    man = discover_mod.build_manifest(formats=config.RATED_FORMATS, force=args.force)
    recs = [r for r in man["tournaments"].values() if r]
    print(f"classified {len(man['tournaments'])} cached tournaments")
    for fmt in config.RATED_FORMATS:
        n = sum(1 for r in recs if fmt in r.get("formats", {}))
        print(f"  {fmt:8} {n:>6} tournaments")


def cmd_stats(args):
    conn = db.connect()
    q = lambda s: conn.execute(s).fetchone()[0]  # noqa: E731
    print("Dataset")
    print(f"  tournaments   {q('SELECT COUNT(*) FROM tournaments')}")
    meta = config.format_meta()
    print(f"  {meta['label'] + ' events':<24}{q('SELECT COUNT(*) FROM events')}")
    print(f"  rounds        {q('SELECT COUNT(*) FROM rounds')}")
    print(f"  matches       {q('SELECT COUNT(*) FROM matches')}")
    print(f"  ballots       {q('SELECT COUNT(*) FROM ballots')}")
    print(f"  debaters      {q('SELECT COUNT(*) FROM debaters')}")
    print(f"  named         {q('SELECT COUNT(*) FROM debaters WHERE last_name IS NOT NULL')}")
    print(f"  {meta['side_abbr'][0].lower() + ' win rate':<24}"
          f"{q('SELECT ROUND(AVG(gov_score),4) FROM matches')}")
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

    _params_path().write_text(json.dumps(asdict(best), indent=1), encoding="utf-8")
    print(f"\nSaved tuned parameters -> {_params_path()}")

    final = evaluate.evaluate_final(matches, best, test_start,
                                    min_games=args.min_games,
                                    division=_division(args), ctx=ectx)
    (_reports() / "evaluation.json").write_text(json.dumps(final, indent=1), encoding="utf-8")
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
    (_reports() / "evaluation.json").write_text(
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
    if args.fmt != config.DEFAULT_FORMAT:
        # The NPDL rankings workbooks are a parliamentary-debate artefact and
        # list only parli tournaments. Run against another format's database
        # they would match nothing and delete everything.
        sys.exit(
            f"`scope` is defined by the NPDL rankings workbooks, which cover "
            f"parliamentary debate only. There is no equivalent published "
            f"authority for {config.format_meta(args.fmt)['label']}, so this "
            f"command does not apply to --format {args.fmt}."
        )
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
    dbp = config.db_path()
    print(f"\nDatabase ready: {dbp}")
    print(f'  try:  sqlite3 {dbp} "SELECT name, school, elo, rounds'
          ' FROM v_debaters ORDER BY elo DESC LIMIT 20"')


def cmd_points(args):
    """Materialise npdl_points / npdl_season_points (roadmap 2.11)."""
    if args.fmt != config.DEFAULT_FORMAT:
        sys.exit("`points` implements the NPDL's own rules, which are a "
                 f"parliamentary-debate artefact; it does not apply to --format {args.fmt}.")
    from . import npdl_points_db
    conn = db.connect()
    facts = npdl_points_db.materialise(conn)
    unscored = facts.pop("unscored")
    for k, v in facts.items():
        print(f"  {k:28} {v}")
    print(f"\nunscored: {len(unscored)} entries could not be classified")
    by_reason: dict[str, int] = {}
    for u in unscored:
        by_reason[u["reason"]] = by_reason.get(u["reason"], 0) + 1
    for reason, n in sorted(by_reason.items(), key=lambda kv: -kv[1]):
        print(f"  {n:6}  {reason}")


def cmd_serve(args):
    """Serve the built page on localhost.

    Opening a 20 MB file over file:// is fine, but a local server makes it
    shareable on the LAN and removes any size ceiling, so the page can carry the
    full dataset instead of a trimmed one.
    """
    import functools, http.server, socketserver, webbrowser
    out = _reports() / "debate-elo.html"
    if not out.exists():
        cmd_page(args)
    handler = functools.partial(http.server.SimpleHTTPRequestHandler,
                                directory=str(_reports()))
    socketserver.TCPServer.allow_reuse_address = True
    with socketserver.TCPServer(("", args.port), handler) as httpd:
        url = f"http://localhost:{args.port}/debate-elo.html"
        print(f"serving {_reports()} at {url}\nctrl-c to stop")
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
    out = _reports() / "debate-elo.html"
    tool = ROOT / "tools" / "make_page.py"
    subprocess.run([_sys.executable, str(tool), path, str(out)], check=True)
    print(f"\nOpen it directly - no server needed:\n  {out}")


def cmd_site(args):
    """Build the liquid-glass site straight from the live database.

    Same first step as ``page``: re-export the bundle from the current
    connection, so the site is built from what the engine holds now rather than
    from whatever ``data/bundle.json`` happened to be left over. Then hand it to
    site/build.py, which regenerates the data files and assembles the output
    directory - ``site/dist`` for parli, ``site/dist-<fmt>`` for everything
    else, so building another format never overwrites what deploy.sh reads.
    """
    import subprocess, sys as _sys
    conn = db.connect()
    bundle_path = bundle_mod.write(conn, _load_params())
    size = os.path.getsize(bundle_path) / 1e6
    print(f"bundle  {bundle_path}  ({size:.2f} MB)")
    out = _site_dist(args.fmt)
    build = ROOT / "site" / "build.py"
    cmd = [_sys.executable, str(build), "--bundle", str(bundle_path), "--dist", str(out)]
    if args.shell_only:
        cmd.append("--shell-only")
    subprocess.run(cmd, check=True)
    print(f"\nServe it:\n  python3 -m http.server 8731 --directory {out}")
    if args.fmt == config.DEFAULT_FORMAT:
        print(f"Publish it:\n  ./site/deploy.sh")
    else:
        print(f"({config.format_meta()['label']} is not deployed; "
              f"site/deploy.sh always publishes site/dist.)")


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
    (_reports() / f"profile_{prof['person_id']}.json").write_text(
        json.dumps(prof, indent=1), encoding="utf-8")


def main(argv=None):
    ap = argparse.ArgumentParser(prog="npdl_elo", description=__doc__)
    ap.add_argument("-v", "--verbose", action="store_true")
    # One flag redirects the whole pipeline: database, tuned parameters and
    # reports all follow it. The four formats are rated as four independent
    # pools and are never merged, so every command runs against exactly one.
    ap.add_argument(
        "--format", default=config.DEFAULT_FORMAT, choices=sorted(config.FORMATS),
        dest="fmt",
        help=f"which debate format to operate on (default: %(default)s). "
             f"Shipped: {', '.join(config.RATED_FORMATS)}. The college circuits "
             f"(apda, npda) are classified but not rated - too few tournaments "
             f"on Tabroom - and can still be built for inspection.")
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
    p.add_argument("--shards", type=int, default=0,
                   help="ingest across N processes and merge (ingest is"
                        " embarrassingly parallel; identity resolution still"
                        " runs once, globally)")
    p.add_argument("--from-cache", action="store_true", dest="from_cache",
                   help="discover from every cached dump rather than the NPDL"
                        " calendar (parli only; the other formats always do)")
    p.add_argument("--workers", type=int, default=WORKERS,
                   help="concurrent download workers (global rate limit is unchanged)")
    p.set_defaults(func=cmd_build)

    p = sub.add_parser(
        "crawl",
        help="download every tournament dump in an id range (shared by all formats)")
    p.add_argument("--start", type=int, default=1)
    p.add_argument("--stop", type=int, default=None,
                   help=f"last id (default {ID_CEILING})")
    p.add_argument("--workers", type=int, default=WORKERS)
    p.add_argument("--refresh", action="store_true")
    p.set_defaults(func=cmd_crawl)

    p = sub.add_parser(
        "classify",
        help="build the classification manifest (one cache parse, all formats)")
    p.add_argument("--force", action="store_true",
                   help="reclassify everything, ignoring the stored manifest")
    p.set_defaults(func=cmd_classify)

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

    p = sub.add_parser("points", help="materialise NPDL points (roadmap 2.11)")
    p.set_defaults(func=cmd_points)

    p = sub.add_parser("page", help="build the standalone search page (one HTML file)")
    p.set_defaults(func=cmd_page)

    p = sub.add_parser("site", help="build the liquid-glass site from the live database")
    p.add_argument("--shell-only", action="store_true",
                   help="rebuild the HTML shell only, leave the data files alone")
    p.set_defaults(func=cmd_site)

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
    # Before any command runs, so every db.connect() and path lookup below
    # resolves against the chosen format.
    config.set_format(args.fmt)
    if args.fmt not in config.RATED_FORMATS:
        # Not an error - these are deliberately still buildable - but nothing
        # they produce ships, and that should never be a surprise.
        print(f"note: {args.fmt} is classified but NOT a rated format "
              f"(too few tournaments on Tabroom). Its output is not published.",
              file=sys.stderr)
    args.func(args)


if __name__ == "__main__":
    main()
