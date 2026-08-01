"""Ingest one format across many processes, then merge.

`build` is single-threaded because ingest is a loop over tournaments, so a
four-format rebuild used four cores however many the machine had. On a 128-core
box that is most of the machine idle. Ingest is embarrassingly parallel - each
tournament is independent - so the work is split into shards, each ingesting
into its own SQLite file, and the shards are merged afterwards.

**Why the merge is safe.** Every identifier in the schema is a natural Tabroom
id - tourn_id, event_id, entry_id, round_id, ballot_id, person_id - and is
therefore already globally unique and consistent across shards. Two shards that
both see the same debater write the same person_id, so `INSERT OR IGNORE`
converges rather than conflicts.

The single exception is `matches.match_id`, which is AUTOINCREMENT and would
collide. Each shard is given a disjoint id range instead of being renumbered on
merge, so `ballots.match_id` keeps pointing at the right row and nothing has to
be rewritten.

Identity resolution deliberately runs ONCE on the merged database, not per
shard: recovering a name by constraint propagation, merging duplicate accounts
and splitting reused ids are all global questions, and a shard that saw half of
a debater's entries would answer them wrongly.
"""
from __future__ import annotations

import logging
import multiprocessing as mp
import os
import tempfile

from . import config, db, discover, identity, ingest

log = logging.getLogger(__name__)

# Room for 100M matches per shard: far beyond any real format (public forum,
# the largest, has ~690k) and small enough that 128 shards stay inside int64.
MATCH_ID_STRIDE = 100_000_000

# DERIVED from the schema, never hand-maintained. A hand-written list silently
# drops any table added later: `chapters` was added to the schema, populated
# correctly by every shard, and then thrown away by the merge because nobody
# updated the constant. The failure is invisible - the build succeeds and the
# table is simply empty.
SKIP_TABLES = {"meta", "sqlite_sequence"}


def merge_tables(conn) -> list[str]:
    """Every real table in the schema, in an order that respects references."""
    names = [r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table'"
        " AND name NOT LIKE 'sqlite_%'")]
    # Parents before children so foreign keys resolve as rows land.
    order = ["tournaments", "events", "chapters", "students",
             "tournament_students", "debaters", "entries", "entry_debaters",
             "rounds", "matches", "ballots", "speaker_points", "judge_activity"]
    ranked = sorted(n for n in names if n not in SKIP_TABLES)
    return sorted(ranked, key=lambda n: order.index(n) if n in order else 99)


def _shard_worker(args) -> tuple[str, int, int]:
    """Ingest one slice of the tournament list into its own database."""
    fmt, infos, path, index = args
    config.set_format(fmt)
    conn = db.init(path, fmt=fmt)
    # Disjoint match_id range, so ballots.match_id needs no rewriting on merge.
    conn.execute("INSERT OR REPLACE INTO sqlite_sequence (name, seq) VALUES (?,?)",
                 ("matches", index * MATCH_ID_STRIDE))
    conn.commit()
    matches = byes = 0
    for info in infos:
        stats = ingest.ingest_tournament(conn, info, fmt=fmt)
        matches += stats.get("matches", 0)
        byes += stats.get("byes", 0)
    conn.commit()
    conn.close()
    return path, matches, byes


def _merge(target, shard_paths) -> None:
    """Fold every shard into the target database."""
    wanted = merge_tables(target)
    for i, path in enumerate(shard_paths):
        target.execute("ATTACH DATABASE ? AS shard", (path,))
        # Only what the SHARD actually has. The target may carry published
        # tables from a previous run (debater_ratings, season_ratings,
        # data_quality) that no shard ever creates; asking for those raises
        # "no such table: shard.X" and aborts the whole merge.
        have = {r[0] for r in target.execute(
            "SELECT name FROM shard.sqlite_master WHERE type='table'")}
        for table in [t for t in wanted if t in have]:
            # OR IGNORE because shards legitimately overlap on shared rows: the
            # same debater, school roster entry or judge appears in many.
            target.execute(
                f"INSERT OR IGNORE INTO main.{table} SELECT * FROM shard.{table}")
        target.commit()
        target.execute("DETACH DATABASE shard")
    # first_seen / last_seen are per-shard minima and maxima, so they are only
    # right once every shard has been folded in. Recompute from the merged rows.
    target.execute("""
        UPDATE debaters SET
          first_seen = (SELECT MIN(SUBSTR(t.start,1,10)) FROM entry_debaters ed
                        JOIN entries e USING (entry_id)
                        JOIN tournaments t USING (tourn_id)
                        WHERE ed.person_id = debaters.person_id),
          last_seen  = (SELECT MAX(SUBSTR(t.start,1,10)) FROM entry_debaters ed
                        JOIN entries e USING (entry_id)
                        JOIN tournaments t USING (tourn_id)
                        WHERE ed.person_id = debaters.person_id)
        WHERE EXISTS (SELECT 1 FROM entry_debaters ed
                      WHERE ed.person_id = debaters.person_id)""")
    target.commit()


def build_parallel(fmt: str | None = None, workers: int | None = None,
                   from_cache: bool = True) -> dict:
    """Discover, ingest across `workers` processes, merge, then resolve names."""
    fmt = fmt or config.FORMAT
    config.set_format(fmt)
    workers = workers or max(1, (os.cpu_count() or 4))
    label = config.format_meta(fmt)["label"]

    tournaments = discover.discover(fmt=fmt, expand=False, from_cache=from_cache)
    log.info("%s: %d tournaments, %d shards", label, len(tournaments), workers)
    if not tournaments:
        return {"format": fmt, "tournaments": 0, "matches": 0}

    workers = max(1, min(workers, len(tournaments)))
    # Round-robin rather than contiguous blocks: tournament sizes vary by orders
    # of magnitude and contiguous slices leave one worker holding every large one.
    slices = [tournaments[i::workers] for i in range(workers)]
    tmpdir = tempfile.mkdtemp(prefix=f"shard_{fmt}_")
    jobs = [(fmt, sl, os.path.join(tmpdir, f"s{i}.sqlite"), i)
            for i, sl in enumerate(slices) if sl]

    with mp.get_context("fork").Pool(len(jobs)) as pool:
        results = pool.map(_shard_worker, jobs)
    matches = sum(r[1] for r in results)
    byes = sum(r[2] for r in results)
    log.info("%s: %d shards ingested %d matches", label, len(results), matches)

    conn = db.reset(fmt=fmt)
    _merge(conn, [r[0] for r in results])
    for path in (r[0] for r in results):
        try:
            os.unlink(path)
        except OSError:
            pass
    try:
        os.rmdir(tmpdir)
    except OSError:
        pass

    # Global by nature - see the module docstring.
    log.info("resolving debater identities ...")
    totals = {"format": fmt, "tournaments": len(tournaments),
              "matches": matches, "byes": byes, "shards": len(results)}
    totals["roster_links"] = identity.link_entries_from_rosters(conn)
    identity.resolve_all(conn)
    totals["merged_accounts"] = len(identity.merge_duplicate_accounts(conn))
    totals["named"] = identity.resolve_all(conn)
    totals["careers_split"] = identity.split_discontinuous_careers(conn)
    totals["initialled"] = identity.apply_roster_initials(conn)
    conn.close()
    log.info("build complete: %s", totals)
    return totals
