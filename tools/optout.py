"""Add (or remove) an entry in data/optout.txt.

    PYTHONPATH=. python -m tools.optout add 123456 "requested removal, 2026-09-17"
    PYTHONPATH=. python -m tools.optout add "Jane Q. Debater" "requested removal"
    PYTHONPATH=. python -m tools.optout list
    PYTHONPATH=. python -m tools.optout remove 123456

Does not touch the database - the entry is only honoured the next time
``npdl_elo publish`` runs ``npdl_elo.optout.resolve`` / ``scrub_identity``.
This tool only edits the text file, and does the one check that matters
before writing anything: for a name, that it exists and is unambiguous, by
resolving it against the live database (skipped if no database is
configured, e.g. in a fresh checkout - the entry is still written, and the
first real ``publish`` will report an unmatched name as a warning if it
never resolves).
"""
from __future__ import annotations

import argparse
import sys

sys.path.insert(0, ".")

from npdl_elo import db                              # noqa: E402
from npdl_elo.optout import OPTOUT_FILE, HEADER, parse_file  # noqa: E402


def cmd_add(args) -> None:
    if not OPTOUT_FILE.exists():
        OPTOUT_FILE.parent.mkdir(parents=True, exist_ok=True)
        OPTOUT_FILE.write_text(HEADER)

    existing = parse_file(OPTOUT_FILE)
    if any(e.value == args.value for e in existing):
        sys.exit(f"'{args.value}' is already in {OPTOUT_FILE}")

    if not args.value.isdigit():
        try:
            conn = db.connect()
            matches = [r[0] for r in conn.execute(
                "SELECT person_id FROM debaters WHERE display_name=?", (args.value,))]
        except Exception as exc:                       # no database yet - fine
            print(f"note: could not check against the database ({exc}); "
                  "adding the entry anyway")
        else:
            if not matches:
                sys.exit(f"'{args.value}' matches nobody in the database. "
                         "Check the spelling (exact, case-sensitive) or use "
                         "the person_id instead.")
            if len(matches) > 1:
                sys.exit(f"'{args.value}' matches {len(matches)} different "
                         f"people {matches} - use the person_id instead, "
                         "an opt-out by name must be unambiguous.")

    with OPTOUT_FILE.open("a") as f:
        f.write(f"{args.value}\t{args.reason}\n")
    print(f"added: {args.value!r} ({args.reason!r}) to {OPTOUT_FILE}")
    print("takes effect on the next `npdl_elo publish`.")


def cmd_remove(args) -> None:
    if not OPTOUT_FILE.exists():
        sys.exit(f"{OPTOUT_FILE} does not exist")
    lines = OPTOUT_FILE.read_text().splitlines(keepends=True)
    kept = [ln for ln in lines
            if ln.strip().startswith("#") or not ln.strip()
            or ln.split("\t", 1)[0].strip() != args.value]
    if len(kept) == len(lines):
        sys.exit(f"'{args.value}' is not in {OPTOUT_FILE}")
    OPTOUT_FILE.write_text("".join(kept))
    print(f"removed: {args.value!r} from {OPTOUT_FILE}")
    print("this does NOT restore anything already scrubbed by a past publish; "
          "it only stops future publishes from re-honouring the request.")


def cmd_list(_args) -> None:
    entries = parse_file(OPTOUT_FILE)
    if not entries:
        print(f"{OPTOUT_FILE} has no entries")
        return
    for e in entries:
        print(f"  {e.value}\t{e.reason}")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("add", help="add an opt-out entry")
    p.add_argument("value", help="a Tabroom person id, or an exact display name")
    p.add_argument("reason", nargs="?", default="", help="free-text reason")
    p.set_defaults(func=cmd_add)

    p = sub.add_parser("remove", help="remove an opt-out entry")
    p.add_argument("value")
    p.set_defaults(func=cmd_remove)

    p = sub.add_parser("list", help="show current entries")
    p.set_defaults(func=cmd_list)

    args = ap.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
