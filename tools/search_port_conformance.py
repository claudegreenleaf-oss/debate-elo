"""Does the JS port fold and alias exactly what npdl_elo/search.py does?

The scorer can be read side by side, but the DATA half of the port — `fold`,
`short`, `aliases`, `acronyms` — is 36,076 strings and 140,243 alias forms
rebuilt in a different language, and a single ordering slip in `fold` would
silently stop exact matching on the rows it touches (HANDOFF §6: that is how
the debater stored with U+00B4 became unfindable). So both sides are dumped and
compared entity by entity.

`ctx` is deliberately NOT compared: the port leaves the season fan-out out and
has no source for the tournaments a judge sat at. Those are the documented
deviations, and they are listed by `site/search.js`.

    python3 tools/search_port_conformance.py > /tmp/py_index.json
    node tools/search_port_conformance.js /tmp/py_index.json site/dist/data/bundle-core.js
"""
from __future__ import annotations

import json
import sys

sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parent))

from _paths import connect                                   # noqa: E402

from npdl_elo import search                                  # noqa: E402

KINDS = ("debater", "school", "tournament", "judge")


def main() -> None:
    index = search.build(connect())
    F = {n: i for i, n in enumerate(index["fields"])}
    out: dict[str, dict[str, list[str]]] = {k: {} for k in KINDS}
    for r in index["rows"]:
        kind = r[F["kind"]]
        if kind not in KINDS:
            continue
        out[kind][str(r[F["ref"]])] = [r[F["fold"]], r[F["aka"]]]
    json.dump(out, sys.stdout)


if __name__ == "__main__":
    main()
