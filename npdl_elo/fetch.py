"""Polite, cached HTTP access to Tabroom.

Every remote response is written to disk once and replayed from cache forever
after, so a full rebuild of the rating system costs zero extra requests. Tabroom
has publicly complained about scraper load, so we use the single-request JSON
dump per tournament rather than walking HTML pages, rate-limit ourselves, and
back off on errors.
"""
from __future__ import annotations

import gzip
import json

import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Callable, Iterable

import requests

from .config import CACHE, REQUEST_DELAY, TAB_DUMP, TAB_PAST, USER_AGENT, WORKERS

# orjson parses these dumps about 1.6x faster than the stdlib, and parsing IS
# the ingest bottleneck - profiling a 250-tournament ingest put json.raw_decode
# at 14.6s of 21.0s total, against 1.8s for every SQL statement combined.
# Optional: the stdlib is used when it is absent, with identical results.
try:
    import orjson as _fastjson

    def _loads(data):
        return _fastjson.loads(data)
except ImportError:                                   # pragma: no cover
    def _loads(data):
        if isinstance(data, bytes):
            data = data.decode("utf-8")
        return json.loads(data)


log = logging.getLogger(__name__)

# One session per worker thread: requests.Session is not thread-safe to share.
_local = threading.local()
_throttle = threading.Lock()
_next_slot = 0.0


def _session() -> requests.Session:
    s = getattr(_local, "session", None)
    if s is None:
        s = requests.Session()
        s.headers.update({"User-Agent": USER_AGENT, "Accept-Encoding": "gzip"})
        _local.session = s
    return s


def _wait() -> None:
    """Global token bucket shared by every worker.

    Workers reserve the next slot under the lock and sleep outside it, so N
    threads issue at most 1/REQUEST_DELAY requests per second in total - the
    concurrency hides latency without increasing the load on Tabroom.
    """
    global _next_slot
    with _throttle:
        now = time.monotonic()
        slot = max(now, _next_slot)
        _next_slot = slot + REQUEST_DELAY
    delay = slot - time.monotonic()
    if delay > 0:
        time.sleep(delay)


def _get(url: str, timeout: int = 120, retries: int = 4, hops: int = 3) -> str:
    last: Exception | None = None
    for attempt in range(retries):
        _wait()
        try:
            resp = _session().get(url, timeout=timeout, allow_redirects=False)
            # Tabroom bounces login-gated pages to the login form via 302, but
            # also uses 302 for ordinary URL moves - only the former is fatal.
            if resp.status_code in (301, 302, 303, 307, 308):
                target = resp.headers.get("location", "")
                if "login" in target.lower():
                    raise PermissionError(f"{url} is behind the Tabroom login gate")
                if hops <= 0:
                    raise RuntimeError(f"too many redirects from {url}")
                return _get(
                    requests.compat.urljoin(url, target), timeout, retries, hops - 1
                )
            if resp.status_code == 429 or resp.status_code >= 500:
                raise requests.HTTPError(f"HTTP {resp.status_code}")
            resp.raise_for_status()
            return resp.text
        except PermissionError:
            raise
        except Exception as exc:  # noqa: BLE001 - retry any transport error
            last = exc
            backoff = REQUEST_DELAY * (2**attempt)
            log.warning("fetch failed (%s/%s) %s: %s", attempt + 1, retries, url, exc)
            time.sleep(backoff)
    raise RuntimeError(f"giving up on {url}: {last}")


# --- tournament JSON dumps ---------------------------------------------------

def _dump_path(tourn_id: int) -> Path:
    return CACHE / f"tourn_{tourn_id}.json.gz"


# Ids that Tabroom has no public data for. Sweeping the whole id space means
# asking about ~40,000 ids of which the large majority are private, deleted, or
# belong to another activity entirely, and a miss writes no file - so without
# this every re-run would re-ask all of them. Recording misses is what keeps the
# project's promise that a rebuild costs no additional requests, and it matters
# far more here than it did when discovery only ever visited ids it had reason
# to believe in.
MISS_PATH = CACHE / "misses.txt"
_misses: set[int] | None = None
_miss_lock = threading.Lock()


def _load_misses() -> set[int]:
    global _misses
    if _misses is None:
        got: set[int] = set()
        if MISS_PATH.exists():
            for line in MISS_PATH.read_text(encoding="utf-8").split():
                if line.isdigit():
                    got.add(int(line))
        _misses = got
    return _misses


def _record_miss(tourn_id: int) -> None:
    with _miss_lock:
        seen = _load_misses()
        if tourn_id in seen:
            return
        seen.add(tourn_id)
        with open(MISS_PATH, "a", encoding="utf-8") as fh:
            fh.write(f"{tourn_id}\n")


def known_miss(tourn_id: int) -> bool:
    return tourn_id in _load_misses()


def tournament_dump(tourn_id: int, refresh: bool = False) -> dict | None:
    """Fetch (and cache) the full public JSON for one tournament.

    Returns None when Tabroom has no public data for that id, which is common:
    ids are sequential across every activity, so most are irrelevant or private.
    """
    path = _dump_path(tourn_id)
    if not refresh and not path.exists() and known_miss(tourn_id):
        return None
    if path.exists() and not refresh:
        try:
            with gzip.open(path, "rb") as fh:
                return _loads(fh.read())
        except (OSError, json.JSONDecodeError):
            log.warning("corrupt cache for %s, refetching", tourn_id)
            path.unlink(missing_ok=True)

    try:
        raw = _get(TAB_DUMP.format(tourn_id=tourn_id))
    except PermissionError:
        _record_miss(tourn_id)
        return None
    except RuntimeError as exc:
        log.error("%s", exc)
        return None
    except Exception:
        # A transport failure is not evidence that the id is empty, so it must
        # NOT be recorded as a miss - that would bake a network blip into the
        # cache permanently. Let it propagate to the caller's retry.
        raise

    raw = raw.strip()
    if not raw or not raw.startswith("{"):
        _record_miss(tourn_id)
        return None
    try:
        data = _loads(raw)
    except Exception:                                 # noqa: BLE001
        log.warning("non-JSON body for tourn %s", tourn_id)
        _record_miss(tourn_id)
        return None
    if not isinstance(data, dict) or "categories" not in data:
        _record_miss(tourn_id)
        return None

    with gzip.open(path, "wt", encoding="utf-8") as fh:
        json.dump(data, fh)
    return data


def is_cached(tourn_id: int) -> bool:
    """Have we already settled this id, either way?"""
    return _dump_path(tourn_id).exists() or known_miss(tourn_id)


# --- prior-year enumeration --------------------------------------------------

def past_editions_html(webname: str, refresh: bool = False) -> str | None:
    """HTML of Tabroom's 'past tournaments' page for a tournament series.

    This is the only public way to walk a tournament back through earlier
    seasons: the circuit calendar page only ever shows the current year.
    """
    path = CACHE / f"past_{webname}.html"
    if path.exists() and not refresh:
        return path.read_text(encoding="utf-8")
    try:
        html = _get(TAB_PAST.format(webname=webname), timeout=60)
    except (PermissionError, RuntimeError):
        return None
    path.write_text(html, encoding="utf-8")
    return html


def fetch_text(url: str, cache_key: str, refresh: bool = False) -> str | None:
    """Generic cached GET for the NPDL calendar / circuit pages."""
    path = CACHE / cache_key
    if path.exists() and not refresh:
        return path.read_text(encoding="utf-8")
    try:
        body = _get(url, timeout=60)
    except (PermissionError, RuntimeError) as exc:
        log.error("fetch_text %s: %s", url, exc)
        return None
    path.write_text(body, encoding="utf-8")
    return body


# --- parallel prefetch -------------------------------------------------------

def prefetch(
    tourn_ids: Iterable[int],
    workers: int = WORKERS,
    refresh: bool = False,
    on_done: Callable[[int, int], None] | None = None,
) -> int:
    """Warm the cache for many tournaments at once.

    Downloads are IO-bound and Tabroom takes seconds to assemble each dump, so
    running them concurrently is a large speedup even though the global rate
    limit is unchanged - the workers spend their time waiting, not hammering.
    Returns the number that produced usable data.
    """
    todo = [t for t in dict.fromkeys(tourn_ids) if refresh or not is_cached(t)]
    if not todo:
        return 0
    done = 0
    good = 0
    lock = threading.Lock()

    def one(tid: int) -> bool:
        # A sweep of the whole id space runs for hours, so a transient network
        # failure must cost one id rather than the run. The id is left unsettled
        # - neither cached nor recorded as a miss - so a later pass retries it.
        try:
            return tournament_dump(tid, refresh=refresh) is not None
        except Exception as exc:  # noqa: BLE001 - deliberately broad
            log.warning("tourn %s failed: %s", tid, exc)
            return False

    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        for ok in pool.map(one, todo):
            with lock:
                done += 1
                good += bool(ok)
            if on_done:
                on_done(done, len(todo))
    return good


def prefetch_past(webnames: Iterable[str], workers: int = WORKERS,
                  refresh: bool = False) -> None:
    """Warm the cache for the prior-editions pages of many tournament series."""
    todo = [w for w in dict.fromkeys(webnames) if w]
    if not todo:
        return
    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        list(pool.map(lambda w: past_editions_html(w, refresh=refresh), todo))
