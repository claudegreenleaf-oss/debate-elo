"""End-to-end dataset build: discover -> fetch -> ingest -> resolve identities."""
from __future__ import annotations

import json
import logging

from . import config, db, discover, identity, ingest
from .config import WORKERS

log = logging.getLogger(__name__)

MANIFEST_NAME = "tournaments.json"


def build(refresh: bool = False, expand: bool = True, reset: bool = True,
          workers: int = WORKERS, fmt: str | None = None,
          from_cache: bool = False) -> dict:
    fmt = fmt or config.FORMAT
    label = config.format_meta(fmt)["label"]
    log.info("discovering %s tournaments ...", label)
    tournaments = discover.discover(
        refresh=refresh, expand=expand, workers=workers, fmt=fmt,
        from_cache=from_cache)
    config.data_file(MANIFEST_NAME, fmt).write_text(
        json.dumps(tournaments, indent=1), encoding="utf-8")
    log.info("found %d %s tournaments", len(tournaments), label)

    conn = db.reset(fmt=fmt) if reset else db.init(fmt=fmt)
    totals = {"format": fmt, "tournaments": 0, "matches": 0, "byes": 0}
    for i, info in enumerate(tournaments, 1):
        stats = ingest.ingest_tournament(conn, info, fmt=fmt)
        totals["tournaments"] += 1
        totals["matches"] += stats.get("matches", 0)
        totals["byes"] += stats.get("byes", 0)
        log.info(
            "[%d/%d] %s (%s) -> %d matches",
            i, len(tournaments), (info.get("name") or "?")[:50],
            info.get("season"), stats.get("matches", 0),
        )

    log.info("resolving debater identities ...")
    totals["roster_links"] = identity.link_entries_from_rosters(conn)
    identity.resolve_all(conn)
    # Fuse split accounts, then re-resolve: a merge can unlock names that the
    # first pass could not reach.
    totals["merged_accounts"] = len(identity.merge_duplicate_accounts(conn))
    totals["named"] = identity.resolve_all(conn)
    # Tabroom ids get reused, so one id can carry two careers separated by an
    # impossible gap. Split those before naming settles.
    totals["careers_split"] = identity.split_discontinuous_careers(conn)
    totals["initialled"] = identity.apply_roster_initials(conn)
    conn.close()
    log.info("build complete: %s", totals)
    return totals
