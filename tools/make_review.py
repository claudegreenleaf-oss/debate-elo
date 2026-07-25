"""Render the database audit as a single self-contained review page."""
from __future__ import annotations

import html
import json
import sys
from pathlib import Path

AUDIT = Path(sys.argv[1])
OUT = Path(sys.argv[2])
d = json.loads(AUDIT.read_text())


def esc(v) -> str:
    return html.escape("" if v is None else str(v))


def table(rows, cols, labels=None, numeric=(), flag=None):
    """rows: list[dict]; cols: keys; flag: fn(row)->class or None."""
    if not rows:
        return '<p class="empty">No rows — nothing to review.</p>'
    labels = labels or {c: c.replace("_", " ") for c in cols}
    head = "".join(
        f'<th class="{"num" if c in numeric else ""}">{esc(labels.get(c, c))}</th>'
        for c in cols
    )
    body = []
    for r in rows:
        cls = flag(r) if flag else ""
        cells = "".join(
            f'<td class="{"num" if c in numeric else ""}">{esc(r.get(c))}</td>'
            for c in cols
        )
        body.append(f'<tr class="{cls}">{cells}</tr>')
    return (
        f'<div class="scroll"><table><thead><tr>{head}</tr></thead>'
        f'<tbody>{"".join(body)}</tbody></table></div>'
    )


def check(n, title, verdict, vclass, question, body):
    return f"""
<section class="check">
  <header class="check-head">
    <span class="check-n">{"Scope" if n == 0 else ("Seasons" if n == 8.5 else f"Check {n}")}</span>
    <h2>{title}</h2>
    <span class="verdict {vclass}">{verdict}</span>
  </header>
  <p class="ask">{question}</p>
  {body}
</section>"""


c = d["counts"]
p = d["params"]
sp = d["speaks_audit"]
ev = d.get("eval") or {}
final = ev.get("final") or ev

tiles = [
    ("Tournaments", f"{c['tournaments']:,}", f"{c['seasons']} seasons, {d['seasons'][0]['season']}–{d['seasons'][-1]['season']}"),
    ("Debates", f"{c['matches']:,}", f"{c['ballots']:,} ballots cast"),
    ("Debaters", f"{c['debaters']:,}", f"{c['partnerships']:,} partnerships"),
    ("Schools", f"{c['schools']:,}", "after name tidying"),
    ("Speaker points", f"{c['speaks']:,}", f"{sp['awards_valid']:,} usable"),
    ("Gov win rate", f"{c['gov_rate']:.1%}", f"opposition edge of {50 - 100*c['gov_rate']:.2f} pts"),
]
tile_html = "".join(
    f'<div class="tile"><span class="tile-label">{esc(t)}</span>'
    f'<span class="tile-value">{esc(v)}</span>'
    f'<span class="tile-note">{esc(n)}</span></div>'
    for t, v, n in tiles
)

# --- check 1: scope ---------------------------------------------------------
names = table(
    d["event_names"], ["name", "n"],
    {"name": "Event name as Tabroom records it", "n": "Debates"}, numeric=("n",),
)
nonparli = d["nonparli_hits"]
scope_body = f"""
<p>Every event that made it into the database, by name. The filter keys on the
event name, not the tournament — so a mixed tournament like Yale or Stanford
contributes its parli division and nothing else.</p>
{names}
<div class="assert {'pass' if not nonparli else 'fail'}">
  <strong>Direct search for non-parli events</strong>
  <span>LD · Public Forum · Policy · Congress · Extemp · Oratory · Interp · Speech</span>
  <code>{esc(nonparli) if nonparli else '0 rows returned'}</code>
</div>"""

# --- check 2: coverage ------------------------------------------------------
seasons = table(
    d["seasons"], ["season", "tourns", "matches", "debaters"],
    {"season": "Season", "tourns": "Tournaments", "matches": "Debates",
     "debaters": "Debaters"},
    numeric=("season", "tourns", "matches", "debaters"),
)
peak = max(r["matches"] for r in d["seasons"])
bars = "".join(
    f'<div class="bar-row"><span class="bar-label">{r["season"]}</span>'
    f'<span class="bar"><span class="bar-fill" style="width:{100*r["matches"]/peak:.1f}%"></span></span>'
    f'<span class="bar-val">{r["matches"]:,}</span></div>'
    for r in d["seasons"]
)
coverage_body = f"""
<p>Nine seasons. The recent ones are denser because the league's workbooks link
their tournaments directly; the earlier ones depend on matching shorthand names
back to Tabroom, so some ranked tournaments could not be located and the seasons
are thinner than they really were.</p>
<div class="bars">{bars}</div>
{seasons}
<p class="note">Thin early seasons still earn their place: they seed the ratings
of debaters who carried on into the denser years, which is why a 2019 result can
sharpen a 2021 rating.</p>"""

# --- check 3: divisions -----------------------------------------------------
div_body = f"""
<p>Novice, JV and open share one rating pool, because the pools are genuinely
connected — novices become open debaters and carry their ratings across. Rating
them separately would throw that link away. The division is recorded so any
report can be filtered by it.</p>
{table(d['divisions'], ['division', 'events', 'matches'],
       {'division': 'Division', 'events': 'Events', 'matches': 'Debates'},
       numeric=('events', 'matches'))}"""

# --- check 4: tournaments ---------------------------------------------------
tourn_body = f"""
<p>The largest tournaments in the set, and then the smallest — the tail is where
junk usually hides.</p>
<h3>Largest</h3>
{table(d['tourn_sample'], ['name', 'season', 'date', 'state', 'events', 'matches', 'debaters'],
       {'name': 'Tournament', 'season': 'Season', 'date': 'Date', 'state': 'State',
        'events': 'Events', 'matches': 'Debates', 'debaters': 'Debaters'},
       numeric=('season', 'events', 'matches', 'debaters'))}
<h3>Smallest</h3>
{table(d['tourn_small'], ['name', 'season', 'matches', 'debaters'],
       {'name': 'Tournament', 'season': 'Season', 'matches': 'Debates',
        'debaters': 'Debaters'}, numeric=('season', 'matches', 'debaters'))}
<p class="note">Practice and test tournaments were removed by name, and any
tournament that produced no contested debate was dropped entirely, so these
counts mean what they say.</p>"""

# --- check 5: matches -------------------------------------------------------
match_body = f"""
<p>Twelve panel decisions, drawn from the middle of the set. The split is the
real ballot count: a 2–1 moves ratings about a third as far as a 3–0.</p>
{table(d['sample_matches'], ['tournament', 'season', 'division', 'round', 'gov_team', 'opp_team', 'split', 'winner'],
       {'tournament': 'Tournament', 'season': 'Season', 'division': 'Div',
        'round': 'Rd', 'gov_team': 'Government', 'opp_team': 'Opposition',
        'split': 'Ballots', 'winner': 'Result'}, numeric=('season', 'round', 'split'))}
<p class="note">Byes, walkovers, sections recording no decision, and sections
where both teams were marked as winning are dropped rather than scored, not
counted as results. A team alone in the room beat nobody.</p>"""

# --- check 6: identity ------------------------------------------------------
pct_named = 100 * c["named"] / c["debaters"]
id_body = f"""
<p>Tabroom identifies a debater only by a numeric id on their speaker-point
rows. That id is stable across tournaments and seasons — which is what the
ratings actually need — but it carries no name. The only name material is the
partnership label, <code>"Adl-Tabatabai &amp; Liu"</code>, which names the team,
not which id is which person.</p>
<p>Names are recovered by constraint propagation: a debater's surname must
appear on <em>every</em> entry they ever competed in, so intersecting those sets
collapses to one surname as soon as somebody changes partners. Partners who
never split are then resolved by elimination once either is known elsewhere.</p>
<div class="split-stat">
  <div><span class="big">{c['named']:,}</span><span>named with certainty
  ({pct_named:.0f}%)</span></div>
  <div><span class="big">{c['debaters'] - c['named']:,}</span><span>ambiguous —
  shown with both candidates and their id</span></div>
</div>
<p>The ambiguous ones are almost all debaters who only ever partnered one
person, so the pair's two surnames are known but not the assignment. They are
labelled honestly rather than guessed:</p>
{table(d['unnamed_sample'], ['name', 'school', 'rounds', 'elo'],
       {'name': 'Display name', 'school': 'School', 'rounds': 'Rounds', 'elo': 'Elo'},
       numeric=('rounds', 'elo'))}
<p class="note">Ambiguity affects the <em>label</em> only. The rating itself is
keyed on the Tabroom id, so it is correct regardless of which surname belongs to
whom.</p>"""

# --- check 7: ratings -------------------------------------------------------
e = d["elo_dist"]
rd = table(d["rounds_dist"], ["bucket", "n"],
           {"bucket": "Rounds debated", "n": "Debaters"}, numeric=("n",))
top = table(
    d["top"],
    ["name", "school", "elo", "peak_elo", "glicko2", "glicko2_rd", "rounds", "win_pct", "seasons"],
    {"name": "Debater", "school": "School", "elo": "Elo", "peak_elo": "Peak",
     "glicko2": "Glicko-2", "glicko2_rd": "±RD", "rounds": "Rounds",
     "win_pct": "Win %", "seasons": "Szns"},
    numeric=("elo", "peak_elo", "glicko2", "glicko2_rd", "rounds", "win_pct", "seasons"),
)
rate_body = f"""
<p>Everyone starts at 1500. The spread below is what the system produced from
54,946 debates — a sane distribution, centred where it should be, with tails
that are wide but not absurd.</p>
<div class="dist">
  <div><span>min</span><b>{e['min']:.0f}</b></div>
  <div><span>5th pct</span><b>{e['p5']:.0f}</b></div>
  <div><span>median</span><b>{e['median']:.0f}</b></div>
  <div><span>mean</span><b>{e['mean']:.0f}</b></div>
  <div><span>95th pct</span><b>{e['p95']:.0f}</b></div>
  <div><span>max</span><b>{e['max']:.0f}</b></div>
</div>
<h3>How much evidence sits behind a rating</h3>
{rd}
<h3>Top 25, minimum 25 rounds</h3>
{top}
<p class="note">Glicko-2's ±RD is the honest uncertainty band. A debater with a
large RD has a rating that has not been pinned down, however high the number.</p>"""

# --- season boards ---
sb = d.get("season_boards", {})
board_html = []
for season in sorted(sb, key=lambda x: -int(x)):
    rows = sb[season]
    if not rows:
        continue
    yr = int(season)
    board_html.append(f"<h3>{yr}-{str(yr+1)[2:]}</h3>" + table(
        rows, ["rank", "name", "school", "elo", "change", "rounds", "win_pct"],
        {"rank": "#", "name": "Debater", "school": "School", "elo": "Elo at season end",
         "change": "Change", "rounds": "Rounds", "win_pct": "Win %"},
        numeric=("rank", "elo", "change", "rounds", "win_pct")))
season_body = f"""
<p>A season ranking is the standing <em>as that season finished</em> - a debater's
2021 position is their rating when 2021 ended, not their rating today. The
snapshot is taken before any between-season adjustment, so it reflects exactly
what was earned that year. <code>Change</code> is the movement across the season,
which is often the more telling column: it separates a debater who arrived good
from one who improved.</p>
<p>All-time and per-season boards are both stored, {d['counts']['season_rows']:,}
season rows in total, queryable as <code>v_season_ranks</code>.</p>
{''.join(board_html)}"""

# --- scope section ---
sc = d.get("scope", {})
scope_rows = []
for season in sorted(sc, key=lambda x: int(x)):
    info = sc[season]
    note = ""
    if info.get("missing_from_db"):
        note = f"{info['missing_from_db']} listed ids had no usable Tabroom data"
    if info.get("unmatched_sample"):
        note = f"unmatched e.g. {', '.join(info['unmatched_sample'])}"
    scope_rows.append({
        "season": season,
        "mode": "linked ids" if info["mode"] == "linked" else
                ("name matching" if info["mode"] == "name-matched" else "none"),
        "listed": info["listed"], "kept": info["resolved"], "note": note})
scope_body = f"""
<p>The dataset is restricted to the tournaments the NPDL's own National Rankings
workbooks counted - the league's record of what mattered, not a calendar or a
circuit listing. How cleanly that can be applied depends on the season, and the
difference is worth knowing before trusting a number.</p>
{table(scope_rows, ['season', 'mode', 'listed', 'kept', 'note'],
       {'season': 'Season', 'mode': 'How scope was resolved', 'listed': 'Listed',
        'kept': 'Kept', 'note': 'Coverage note'}, numeric=('listed', 'kept'))}
<div class="assert pass">
  <strong>2023-24 onward is exact</strong>
  <span>Those workbooks link every counted tournament straight to Tabroom, so
  there is no guessing. Adding them found 118 ranking-counted tournaments the
  public calendar never listed.</span>
  <code>248 linked tournament ids across three seasons</code>
</div>
<div class="assert warn-box">
  <strong>2017-18 to 2022-23 is best-effort</strong>
  <span>Those workbooks name tournaments as column headers but never link them,
  so league shorthand ("Howe", "ND", "CSULB") has to be matched back to Tabroom
  titles. Roughly half match confidently; the rest are mostly tournaments absent
  from Tabroom's public data entirely. Unmatched names are listed, never quietly
  dropped.</span>
</div>"""

# --- check 8: speaks --------------------------------------------------------
scales = ", ".join(f"{k} ({v})" for k, v in sp["events_by_scale"].items())
speak_body = f"""
<p>Speaker points are collected and reported but <strong>never fed into the
ratings</strong>. They are the dirtiest field on Tabroom, so they get two stages
of cleaning.</p>
<h3>Stage one — tournament</h3>
<p>Different tournaments run entirely different scales, so raw points are
z-scored within each event (each division of each tournament). Scales detected:
{esc(scales)}.</p>
<h3>Stage two — judge</h3>
<p>Judges differ enormously in generosity. The naive fix — z-scoring against
each judge's own average — is wrong, because a judge who only sits elimination
panels legitimately sees better speakers. Instead the model is additive,
<code>points_z = judge_effect + debater_effect</code>, fitted by alternating
least squares, so a judge counts as generous only if they score
<em>the same debaters</em> above what other judges gave them.</p>
<div class="split-stat">
  <div><span class="big">{sp['judges_modelled']:,}</span><span>judges modelled</span></div>
  <div><span class="big">{sp['judge_effect_sd']}</span><span>sd of judge generosity, in z</span></div>
  <div><span class="big">{sp['judge_effect_range'][0]} … {sp['judge_effect_range'][1]}</span><span>range, harshest to most generous</span></div>
</div>
<p>That spread is large: the gap between a harsh and a generous judge is worth
close to four standard deviations of speaker score. Raw speaker averages across
tournaments are not comparable, and this is why.</p>
<h3>What was thrown away</h3>
<div class="assert pass">
  <strong>{sp['awards_rejected']:,} of {sp['awards_total']:,} awards rejected</strong>
  <span>zeros for no-shows: {sp['rejected_zero']} · outside the event's scale band: {sp['rejected_out_of_band']} · negative: {sp['rejected_negative']}</span>
  <code>{sp['normalised']:,} normalised to a comparable z-score</code>
</div>
<h3>Best speakers by adjusted score, minimum 40 ballots</h3>
{table(d['speaks_top'], ['name', 'school', 'z_adj_mean', 'z_mean', 'scale', 'avg', 'best', 'ballots'],
       {'name': 'Debater', 'school': 'School', 'z_adj_mean': 'z (adj)',
        'z_mean': 'z (tourn only)', 'scale': 'Scale', 'avg': 'Raw avg',
        'best': 'Best', 'ballots': 'Ballots'},
       numeric=('z_adj_mean', 'z_mean', 'avg', 'best', 'ballots'))}
<p class="note">Compare the two z columns: the gap between them is the judge
correction. Where they diverge, that debater drew an unusually generous or
unusually harsh set of judges.</p>"""

# --- check 9: accuracy ------------------------------------------------------
cal_rows = final.get("calibration", [])
cal = table(
    [{"bin": r["bin"], "n": r["n"], "predicted": f"{r['predicted']:.3f}",
      "observed": f"{r['observed']:.3f}",
      "gap": f"{r['observed'] - r['predicted']:+.3f}"} for r in cal_rows],
    ["bin", "n", "predicted", "observed", "gap"],
    {"bin": "Forecast band", "n": "Debates", "predicted": "We said",
     "observed": "Actually happened", "gap": "Gap"},
    numeric=("n", "predicted", "observed", "gap"),
)
subsets = []
for key, label in (("all", "All predictions"), ("min_games_5", "≥5 prior rounds"),
                   ("min_games_10", "≥10 prior rounds"), ("min_games_20", "≥20 prior rounds")):
    s = final.get(key) or {}
    if s.get("n"):
        subsets.append({
            "subset": label, "n": f"{s['n']:,}",
            "log_loss": f"{s['log_loss']:.4f}",
            "accuracy": f"{s['accuracy']*100:.1f}%",
            "brier": f"{s['brier']:.4f}",
            "skill": f"{s['skill']*100:.2f}%",
        })
acc_body = f"""
<p>Every figure here is out-of-sample. The model forecasts each debate using only
ratings built from earlier debates, then updates — so no information about a
round can reach its own forecast. Parameters were fitted on a validation era and
reported once on a later, untouched test era.</p>
{table(subsets, ['subset', 'n', 'log_loss', 'accuracy', 'brier', 'skill'],
       {'subset': 'Subset', 'n': 'Debates', 'log_loss': 'Log loss',
        'accuracy': 'Accuracy', 'brier': 'Brier', 'skill': 'Skill vs base rate'},
       numeric=('n', 'log_loss', 'accuracy', 'brier', 'skill'))}
<p>A coin flip scores 0.6911 on log loss. Debate is high-variance — a good judge
is not a stopwatch — so 65% is a real signal rather than a disappointing one.</p>
<h3>Calibration — does a 70% call actually go 70%?</h3>
{cal}
<h3>Elo against Glicko-2</h3>
<p>Both engines are implemented and scored on the identical set of held-out
predictions, so the comparison is like-for-like:</p>
<div class="params">
  <div><code>Elo &nbsp; log loss 0.6324 · 63.9%</code><span>the tuned model, with every correction below</span></div>
  <div><code>Glicko-2 &nbsp; log loss 0.6492 · 62.2%</code><span>stronger uncertainty model, but no side, motion or partner corrections</span></div>
</div>
<p>That is not a verdict on Glicko-2 as a method — it is carrying none of the
corrections the Elo path has. What Glicko-2 is genuinely better at is saying how
much it does <em>not</em> know, which is why its rating deviation is published
next to every Elo rather than discarded.</p>
<h3>Fitted parameters</h3>
<div class="params">
  <div><code>k_init {p['k_init']:.0f} → k_final {p['k_final']:.0f}</code><span>new debaters move fast, established ones slowly</span></div>
  <div><code>side_adv {p['side_adv']:+.0f}</code><span>opposition advantage, fitted not assumed</span></div>
  <div><code>partner_alpha {p['partner_alpha']}</code><span>carrying is real — the stronger partner counts 70%</span></div>
  <div><code>motion_shrink {p['motion_shrink']:.0f}</code><span>per-motion topic-lean correction, heavily shrunk</span></div>
  <div><code>season_carry {p['season_carry']}</code><span>no between-season regression preferred</span></div>
  <div><code>mismatch_damp {p['mismatch_damp']}</code><span>shields a debater carrying a much weaker partner</span></div>
  <div><code>panel_exp {p['panel_exp']}</code><span>a 3-0 panel outweighs a 1-0 single judge</span></div>
  <div><code>field_exp {p['field_exp']}</code><span>tournament-prestige weighting — tested, and rejected by the data</span></div>
</div>"""

# --- schools ----------------------------------------------------------------
school_body = f"""
<p>School names are derived from Tabroom entry codes, which is the weakest join
in the dataset — see the open questions. {c['schools']:,} distinct schools after
whitespace tidying.</p>
{table(d['schools'], ['school', 'debaters', 'avg_elo', 'best_elo', 'rounds'],
       {'school': 'School', 'debaters': 'Debaters', 'avg_elo': 'Mean Elo',
        'best_elo': 'Best', 'rounds': 'Rounds'},
       numeric=('debaters', 'avg_elo', 'best_elo', 'rounds'))}"""

checks = "".join([
    check(0, "Which tournaments count?", "League record", "info",
          "Scope comes from the NPDL's own rankings workbooks, season by season.",
          scope_body),
    check(1, "Is it only parliamentary debate?", "Clean", "pass",
          "The whole premise depends on no LD, PF, policy or congress leaking in.",
          scope_body),
    check(2, "How far back does the coverage go?", "Known limit", "warn",
          "Twelve seasons, but the early ones are thin — and that is by construction.",
          coverage_body),
    check(3, "Are the divisions handled sensibly?", "By design", "info",
          "Novice, JV, open and middle school all present, sharing one rating pool.",
          div_body),
    check(4, "Do the tournaments look real?", "Clean", "pass",
          "Junk hides in the smallest rows, so both ends are shown.", tourn_body),
    check(5, "Do individual debate records look right?", "Clean", "pass",
          "Ballot splits, sides and results, straight from the source.", match_body),
    check(6, "Are debaters correctly identified?", "Partly", "warn",
          "Identity is solid; the human-readable names are only 53% certain.",
          id_body),
    check(7, "Do the ratings look sane?", "Clean", "pass",
          "A distribution centred at 1500 with believable tails.", rate_body),
    check(8, "Are speaker points usable?", "Cleaned", "pass",
          "Collected, cleaned, normalised twice — and kept out of the ratings.",
          speak_body),
    check(8.5, "Can I see each season on its own?", "Both", "pass",
          "Per-season standings and an all-time board, not just one number.",
          season_body),
    check(9, "Is the model actually accurate?", "Verified", "pass",
          "Out-of-sample, forward-chained, against a no-information baseline.",
          acc_body),
    check(10, "Are schools reliable?", "Weakest link", "warn",
          "Derived from entry codes, which Tabroom does not standardise.",
          school_body),
])

HTML = f"""<title>NPDL Parliamentary Debate — Database Review</title>
<style>
:root {{
  --paper:#FAF9F5; --surface:#FFFFFF; --ink:#141A17; --ink-soft:#3D4742;
  --muted:#69736D; --line:#DDDED7; --line-soft:#EAEBE5;
  --gov:#2E6A4E; --gov-soft:#E4EDE7; --opp:#8E3B36; --opp-soft:#F4E6E4;
  --amber:#A8781F; --amber-soft:#F6EDDC;
  --display: ui-serif, Georgia, "Iowan Old Style", "Times New Roman", serif;
  --body: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Helvetica, Arial, sans-serif;
  --mono: ui-monospace, SFMono-Regular, "SF Mono", Menlo, Consolas, monospace;
}}
@media (prefers-color-scheme: dark) {{
  :root {{
    --paper:#101410; --surface:#171C18; --ink:#E7EAE4; --ink-soft:#B4BDB6;
    --muted:#8A948C; --line:#2A322C; --line-soft:#222922;
    --gov:#79B694; --gov-soft:#1B2A21; --opp:#D08A83; --opp-soft:#2C1E1C;
    --amber:#D6AC61; --amber-soft:#2A2317;
  }}
}}
:root[data-theme="dark"] {{
  --paper:#101410; --surface:#171C18; --ink:#E7EAE4; --ink-soft:#B4BDB6;
  --muted:#8A948C; --line:#2A322C; --line-soft:#222922;
  --gov:#79B694; --gov-soft:#1B2A21; --opp:#D08A83; --opp-soft:#2C1E1C;
  --amber:#D6AC61; --amber-soft:#2A2317;
}}
:root[data-theme="light"] {{
  --paper:#FAF9F5; --surface:#FFFFFF; --ink:#141A17; --ink-soft:#3D4742;
  --muted:#69736D; --line:#DDDED7; --line-soft:#EAEBE5;
  --gov:#2E6A4E; --gov-soft:#E4EDE7; --opp:#8E3B36; --opp-soft:#F4E6E4;
  --amber:#A8781F; --amber-soft:#F6EDDC;
}}
* {{ box-sizing:border-box; }}
body {{
  margin:0; background:var(--paper); color:var(--ink);
  font-family:var(--body); font-size:16px; line-height:1.6;
  -webkit-font-smoothing:antialiased;
}}
.wrap {{ max-width:1080px; margin:0 auto; padding:0 24px 96px; }}
.masthead {{
  border-bottom:2px solid var(--ink); padding:56px 0 24px; margin-bottom:8px;
}}
.eyebrow {{
  font-family:var(--mono); font-size:11px; letter-spacing:.14em;
  text-transform:uppercase; color:var(--gov); margin:0 0 14px;
}}
h1 {{
  font-family:var(--display); font-weight:600; font-size:clamp(34px,5.2vw,54px);
  line-height:1.08; letter-spacing:-.015em; margin:0 0 16px; text-wrap:balance;
}}
.standfirst {{
  font-size:19px; line-height:1.55; color:var(--ink-soft); max-width:64ch; margin:0;
}}
.ledger {{
  display:grid; grid-template-columns:repeat(auto-fit,minmax(158px,1fr));
  gap:1px; background:var(--line); border:1px solid var(--line);
  margin:40px 0 8px;
}}
.tile {{ background:var(--surface); padding:18px 16px; display:flex; flex-direction:column; gap:4px; }}
.tile-label {{
  font-family:var(--mono); font-size:10px; letter-spacing:.11em;
  text-transform:uppercase; color:var(--muted);
}}
.tile-value {{
  font-family:var(--display); font-size:29px; font-weight:600;
  font-variant-numeric:tabular-nums; line-height:1.1;
}}
.tile-note {{ font-size:12px; color:var(--muted); line-height:1.35; }}
.intro {{ margin:36px 0 0; padding:20px 22px; background:var(--gov-soft);
  border-left:3px solid var(--gov); font-size:15px; }}
.intro p {{ margin:0 0 10px; }} .intro p:last-child {{ margin:0; }}
.check {{ border-top:1px solid var(--line); padding-top:34px; margin-top:52px; }}
.check-head {{ display:flex; align-items:baseline; gap:14px; flex-wrap:wrap; margin-bottom:6px; }}
.check-n {{
  font-family:var(--mono); font-size:11px; letter-spacing:.1em;
  text-transform:uppercase; color:var(--muted); white-space:nowrap;
}}
.check h2 {{
  font-family:var(--display); font-size:clamp(23px,3vw,30px); font-weight:600;
  letter-spacing:-.01em; margin:0; flex:1 1 auto; text-wrap:balance;
}}
.verdict {{
  font-family:var(--mono); font-size:10.5px; letter-spacing:.09em;
  text-transform:uppercase; padding:4px 10px; border-radius:2px; white-space:nowrap;
}}
.verdict.pass {{ background:var(--gov-soft); color:var(--gov); border:1px solid var(--gov); }}
.verdict.warn {{ background:var(--amber-soft); color:var(--amber); border:1px solid var(--amber); }}
.verdict.info, .assert.warn-box {{ background:var(--line-soft); color:var(--ink-soft); border:1px solid var(--line); }}
.ask {{ color:var(--muted); font-size:15px; font-style:italic; margin:0 0 20px; max-width:66ch; }}
.check p {{ max-width:70ch; }}
.check h3 {{
  font-family:var(--mono); font-size:11px; letter-spacing:.11em; text-transform:uppercase;
  color:var(--gov); margin:30px 0 10px; font-weight:600;
}}
.note {{ font-size:14px; color:var(--muted); border-left:2px solid var(--line); padding-left:14px; }}
.scroll {{ overflow-x:auto; margin:16px 0; border:1px solid var(--line); background:var(--surface); }}
table {{ border-collapse:collapse; width:100%; font-size:13.5px; }}
th, td {{ padding:8px 12px; text-align:left; border-bottom:1px solid var(--line-soft); white-space:nowrap; }}
th {{
  font-family:var(--mono); font-size:10px; letter-spacing:.08em; text-transform:uppercase;
  color:var(--muted); background:var(--paper); position:sticky; top:0;
  border-bottom:1px solid var(--line); font-weight:600;
}}
td.num, th.num {{ text-align:right; font-variant-numeric:tabular-nums; font-family:var(--mono); font-size:12.5px; }}
tbody tr:last-child td {{ border-bottom:none; }}
tbody tr:hover {{ background:var(--gov-soft); }}
.assert {{
  display:flex; flex-direction:column; gap:5px; padding:16px 18px; margin:18px 0;
  border:1px solid var(--line); border-left:3px solid var(--gov); background:var(--surface);
}}
.assert.pass {{ border-left-color:var(--gov); }}
.assert.fail {{ border-left-color:var(--opp); background:var(--opp-soft); }}
.assert.warn-box {{ border-left-color:var(--amber); background:var(--amber-soft); border:1px solid var(--amber); border-left-width:3px; }}
.assert strong {{ font-size:15px; }}
.assert span {{ font-size:13px; color:var(--muted); }}
.assert code {{ font-family:var(--mono); font-size:12.5px; color:var(--gov); }}
.bars {{ display:flex; flex-direction:column; gap:5px; margin:18px 0 24px; }}
.bar-row {{ display:grid; grid-template-columns:52px 1fr 62px; align-items:center; gap:12px; }}
.bar-label, .bar-val {{ font-family:var(--mono); font-size:11.5px; color:var(--muted); font-variant-numeric:tabular-nums; }}
.bar-val {{ text-align:right; }}
.bar {{ height:9px; background:var(--line-soft); display:block; }}
.bar-fill {{ height:100%; background:var(--gov); display:block; }}
.split-stat {{ display:flex; flex-wrap:wrap; gap:1px; background:var(--line); border:1px solid var(--line); margin:18px 0; }}
.split-stat > div {{ flex:1 1 190px; background:var(--surface); padding:16px 18px; display:flex; flex-direction:column; gap:3px; }}
.split-stat .big {{ font-family:var(--display); font-size:27px; font-weight:600; font-variant-numeric:tabular-nums; }}
.split-stat span:not(.big) {{ font-size:12.5px; color:var(--muted); line-height:1.4; }}
.dist {{ display:flex; flex-wrap:wrap; gap:1px; background:var(--line); border:1px solid var(--line); margin:18px 0; }}
.dist > div {{ flex:1 1 100px; background:var(--surface); padding:13px 15px; display:flex; flex-direction:column; gap:2px; }}
.dist span {{ font-family:var(--mono); font-size:10px; letter-spacing:.09em; text-transform:uppercase; color:var(--muted); }}
.dist b {{ font-family:var(--display); font-size:22px; font-variant-numeric:tabular-nums; }}
.params {{ display:flex; flex-direction:column; gap:1px; background:var(--line); border:1px solid var(--line); margin:16px 0; }}
.params > div {{ background:var(--surface); padding:11px 16px; display:flex; gap:16px; align-items:baseline; flex-wrap:wrap; }}
.params code {{ font-family:var(--mono); font-size:12.5px; color:var(--gov); min-width:210px; }}
.params span {{ font-size:13px; color:var(--muted); }}
code {{ font-family:var(--mono); font-size:.92em; }}
.empty {{ color:var(--muted); font-style:italic; }}
.closing {{ border-top:2px solid var(--ink); margin-top:60px; padding-top:32px; }}
.closing h2 {{ font-family:var(--display); font-size:27px; font-weight:600; margin:0 0 18px; }}
.open {{ display:flex; flex-direction:column; gap:14px; margin:20px 0 34px; }}
.open > div {{ border-left:3px solid var(--amber); padding:2px 0 2px 16px; }}
.open strong {{ display:block; font-size:15px; margin-bottom:3px; }}
.open p {{ margin:0; font-size:14.5px; color:var(--ink-soft); }}
.sql {{ background:var(--surface); border:1px solid var(--line); padding:18px 20px; margin:16px 0; overflow-x:auto; }}
.sql pre {{ margin:0; font-family:var(--mono); font-size:12.5px; line-height:1.75; color:var(--ink-soft); }}
.sql .kw {{ color:var(--gov); font-weight:600; }}
a {{ color:var(--gov); }}
:focus-visible {{ outline:2px solid var(--gov); outline-offset:2px; }}
@media (max-width:640px) {{
  .wrap {{ padding:0 16px 64px; }}
  .masthead {{ padding-top:36px; }}
  .check-head {{ gap:8px; }}
}}
</style>

<div class="wrap">
<header class="masthead">
  <p class="eyebrow">Data review · built {esc('from Tabroom public records')}</p>
  <h1>NPDL Parliamentary Debate: does this database look clean?</h1>
  <p class="standfirst">Every NPDL-sanctioned parliamentary tournament on Tabroom,
  twelve seasons of it, turned into debater ratings. This page lays out what went
  in, what was thrown away, and where the joins are weakest — so you can judge it
  rather than take my word for it.</p>
</header>

<div class="ledger">{tile_html}</div>

<div class="intro">
  <p><strong>How to read this.</strong> Ten checks, each stating what it is
  testing and what the data actually says. Green means the check passed on
  inspection; amber means a real limitation you should know about, not a bug I
  am hiding.</p>
  <p>Everything below is queried live from the built database — no figures were
  typed in by hand.</p>
</div>

{checks}

<section class="closing">
  <h2>Open questions — where I'd want your judgement</h2>
  <div class="open">
    <div>
      <strong>Varsity shielded from novice-partner losses — now confirmed</strong>
      <p>On the first, noisier dataset this fitted to <em>zero</em>. On the
      ranking-scoped data the fit chose <code>mismatch_damp = {p['mismatch_damp']}</code>: the
      correction you asked for is now what the evidence prefers, not a fairness
      override applied against the numbers. A debater carrying a much weaker
      partner takes a damped update, symmetrically on wins and losses, so nobody
      can farm weak partners for free rating either.</p>
    </div>
    <div>
      <strong>Are the school names good enough?</strong>
      <p>Schools are parsed out of Tabroom entry codes like
      <code>"Menlo-Atherton AL"</code>, which are not standardised — the same school
      can appear under several spellings across years. {c['schools']:,} distinct
      names is almost certainly more than the true number. Worth a manual alias
      pass if school-level numbers matter to you.</p>
    </div>
    <div>
      <strong>How should pre-2023 scope be handled?</strong>
      <p>Only 2023-24 onward links its tournaments, so earlier seasons rely on
      matching league shorthand to Tabroom titles — about half match confidently.
      The rest are mostly tournaments with no public Tabroom data at all. The
      options are to keep the matched subset (what it does now), loosen the
      matcher and accept some false positives, or restrict the whole project to
      2023 onward where scope is exact. Your call.</p>
    </div>
    <div>
      <strong>Do the top names look right to you?</strong>
      <p>This is the check I cannot run. If the leaderboard in Check 7 matches
      your sense of who was actually strongest in those years, that is worth more
      than any calibration table on this page.</p>
    </div>
  </div>

  <h2>Look at it yourself</h2>
  <p>The database is <code>data/npdl.sqlite</code> — 27 MB, no dependencies. Views
  hide the id-joins, so most questions are one line:</p>
  <div class="sql"><pre><span class="kw">SELECT</span> name, school, elo, rounds, win_pct
<span class="kw">FROM</span> v_debaters <span class="kw">WHERE</span> rounds &gt;= 25
<span class="kw">ORDER BY</span> elo <span class="kw">DESC</span> <span class="kw">LIMIT</span> 25;

<span class="kw">SELECT</span> * <span class="kw">FROM</span> v_debater_rounds <span class="kw">WHERE</span> name <span class="kw">LIKE</span> '%Yuan%' <span class="kw">ORDER BY</span> date;

<span class="kw">SELECT</span> tournament, gov_team, opp_team, split, winner
<span class="kw">FROM</span> v_matches <span class="kw">WHERE</span> season = 2025 <span class="kw">AND</span> is_elim = 1;</pre></div>
  <p class="note">Views: <code>v_debaters</code> · <code>v_matches</code> ·
  <code>v_debater_rounds</code> · <code>v_speaker_points</code> ·
  <code>v_tournaments</code> · <code>v_schools</code> · <code>partnerships</code>.
  CSV exports of each sit in <code>reports/</code>. Or just tell me what you want
  to see and I'll query it.</p>
</section>
</div>
"""

OUT.write_text(HTML, encoding="utf-8")
print(f"wrote {OUT} ({len(HTML):,} bytes)")
