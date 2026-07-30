"""Load prelim rounds from the raw Tabroom dumps, preserving byes.

The sqlite `matches` table drops byes and forfeits (they are not results), but
Tabroom counts a bye as a *win* when it builds brackets, so record recovery has
to see them. This reads the cached dumps directly.
"""
import glob
import gzip
import json
import os

CACHE = "data/cache"
ELIM = {"elim", "final", "elimination"}
POWERED = {"highlow", "highhigh"}


def ballot_won(ballot):
    for score in ballot.get("scores") or []:
        if score.get("tag") == "winloss" and score.get("value") is not None:
            try:
                return 1 if float(score["value"]) > 0 else 0
            except (TypeError, ValueError):
                return None
    return None


def _round_seq(rnd):
    try:
        return int(rnd.get("name"))
    except (TypeError, ValueError):
        return 999


def load_dump(path):
    """Yields (tourn_id, event_id, rounds) where rounds is prelims in order.

    Each round: {'id','type','seq','pairs':[(a,b,winner_or_None)],'byes':[entry]}
    `winner` is the entry id that won, or None if the section had no clean
    decision (those sections are still structurally useful as pairings).
    """
    try:
        with gzip.open(path) as fh:
            dump = json.load(fh)
    except Exception:
        return
    tid = dump.get("id")
    for cat in dump.get("categories") or []:
        for ev in cat.get("events") or []:
            rounds = []
            for rnd in sorted(ev.get("rounds") or [], key=_round_seq):
                rtype = (rnd.get("type") or "").lower()
                if rtype in ELIM:
                    continue
                pairs, byes = [], []
                for sec in rnd.get("sections") or []:
                    by_entry = {}
                    for b in sec.get("ballots") or []:
                        if b.get("entry"):
                            by_entry.setdefault(int(b["entry"]), []).append(b)
                    if len(by_entry) == 1:
                        byes.append(next(iter(by_entry)))
                        continue
                    if len(by_entry) != 2:
                        continue
                    a, b_ = sorted(by_entry)
                    wa = [ballot_won(x) for x in by_entry[a]]
                    wb = [ballot_won(x) for x in by_entry[b_]]
                    wa = [x for x in wa if x is not None]
                    wb = [x for x in wb if x is not None]
                    winner = None
                    if wa and wb and len(wa) == len(wb):
                        sa, sb = sum(wa), sum(wb)
                        if abs((sa + sb) - len(wa)) < 1e-6 and sa != sb:
                            winner = a if sa > sb else b_
                    pairs.append((a, b_, winner))
                if pairs or byes:
                    rounds.append({
                        "id": int(rnd.get("id") or 0),
                        "type": rtype,
                        "seq": _round_seq(rnd),
                        "pairs": pairs,
                        "byes": byes,
                    })
            if len(rounds) >= 3:
                yield tid, int(ev.get("id") or 0), rounds


def all_events(limit=None):
    files = sorted(glob.glob(os.path.join(CACHE, "tourn_*.json.gz")))
    if limit:
        files = files[:limit]
    for f in files:
        yield from load_dump(f)


def true_records(rounds, upto):
    """Wins after `upto` rounds (index), byes counted as wins."""
    w = {}
    for rd in rounds[:upto]:
        for a, b, win in rd["pairs"]:
            w.setdefault(a, 0.0)
            w.setdefault(b, 0.0)
            if win is not None:
                w[win] += 1
        for e in rd["byes"]:
            w[e] = w.get(e, 0.0) + 1
    return w
