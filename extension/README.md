# NPDL Parli ratings — Chrome extension

Annotates Tabroom's own pairing and results pages with debater ratings, and
gives one click of depth on whoever you are about to hit.

## Installing it

The snapshot is generated rather than committed, so build it first:

```
.venv/bin/python tools/build_snapshot.py extension/data/snapshot.json
```

Then in Chrome: **⋮ → Extensions → Manage extensions**, turn on **Developer
mode**, choose **Load unpacked**, and pick the `extension/` directory.

## What it does

On a pairing page each entry gets a compact chip with the team's rating and, if
the snapshot carries one, a ± uncertainty. Rooms are marked in the margin by
whether the model thinks they are close or lopsided. Clicking a chip opens a
scouting panel: both debaters, their records split into prelims and elims, best
break, strength of schedule, the forecast for the room, and — once the
extension knows who you are — your head-to-head history against them.

It works entirely offline. That is deliberate: it is most wanted at a
tournament, on venue wifi.

## How it decides who is who

Tabroom identifies entries by a code like `AE Karshner & Rose-Berman` — a
school prefix and surnames. The extension resolves that against the entry codes
in our own database, keyed by season, because codes are reused by different
people year to year. Failing that it falls back to surnames, and it will only
accept a surname that resolves to exactly one person.

Every result carries a confidence. Anything less certain than an exact
season-matched code is drawn differently and says so on hover; anything it
cannot resolve gets no chip at all. **A confident wrong rating is worse than no
rating**, and the code is written that way throughout.

## How it knows who *you* are

It infers it. Your own entry appears in every round you are paired into while
opponents appear once, so the code that keeps recurring across the pages you
look at is you. It needs three sightings before it will believe that. The
options page lets you set it explicitly if it guesses wrong.

## Keeping it current

The bundled snapshot ages. Paste the address of the published `snapshot.json`
into the options page and it refreshes itself once a day, storing the result in
IndexedDB (the snapshot is far past the 10 MB `chrome.storage.local` quota). A
response that does not look like a snapshot is refused rather than allowed to
replace good data.

## Layout

| file | what it is |
|---|---|
| `src/match.js` | entry code → debaters. Pure, and the riskiest part |
| `src/parse.js` | every Tabroom selector, in one place, so a markup change is one repair |
| `src/predict.js` | win probability, mirroring the published engine |
| `src/data.js` | loading the snapshot, bundled or refreshed |
| `src/content.js` | what runs on the page |
| `src/panel.js` | the scouting panel |
| `src/background.js` | the daily refresh |

## Tests

```
node extension/test/run.js
```

Runs the parser against **real saved Tabroom pages** in
`tests/fixtures/tabroom/` and the matcher against the real snapshot, with no
browser and no network. A Tabroom markup change fails here rather than silently
on someone's screen.

## Notes

Requests to Tabroom are courtesy-limited to one every five seconds, per the
site's own guidance. The extension asks for `storage`, `alarms` and host access
to tabroom.com only — no `tabs`, no analytics, nothing that would complicate a
public listing later.
