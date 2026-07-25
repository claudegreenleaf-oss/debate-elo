"""Trim a copy of the bundle to fit a hosted size cap.

The local page carries everything. A shareable copy has to fit inside a 16 MB
ceiling, so this drops the long tail nobody browses: round history for debaters
with very few rounds, and the thinnest partnership and season rows.
"""
import json, sys
src, dst, cap = sys.argv[1], sys.argv[2], float(sys.argv[3])
d = json.load(open(src))
ix = {k: i for i, k in enumerate(d["debaters"]["fields"])}
keep = {r[ix["person_id"]] for r in d["debaters"]["rows"] if (r[ix["rounds"]] or 0) >= 6}
d["history"] = {k: v for k, v in d["history"].items() if int(k) in keep}
d["season_ranks"]["rows"] = [r for r in d["season_ranks"]["rows"] if r[5] >= 6]
d["teams"]["rows"] = [r for r in d["teams"]["rows"] if r[7] >= 4]
d["trimmed"] = True
json.dump(d, open(dst, "w"), separators=(",", ":"))
print(f"shareable bundle: {len(d['history']):,} debaters keep full history")
