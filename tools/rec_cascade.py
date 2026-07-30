"""The pull-up cascade: given records, which cross-bracket pairs must exist?

Tabroom walks brackets from the top; an odd bracket pulls one entry up from the
next bracket down, which can cascade. If this forward model is right, then for
TRUE records the predicted set of cross-bracket pairings should match what the
tournament actually did -- which is the prerequisite for inverting it.
"""
from collections import Counter


def expected_crossings(w, field):
    """Multiset of (higher_record, lower_record) forced by bracket parity."""
    cnt = Counter(w[i] for i in field if i in w)
    levels = sorted(cnt, reverse=True)
    crossings = Counter()
    taken = 0
    for i, lv in enumerate(levels):
        size = cnt[lv] - taken
        taken = 0
        if size % 2 == 1 and i + 1 < len(levels):
            crossings[(lv, levels[i + 1])] += 1
            taken = 1
    return crossings


def observed_crossings(w, pairs):
    obs = Counter()
    for a, b, _ in pairs:
        if a not in w or b not in w:
            continue
        if w[a] != w[b]:
            obs[(max(w[a], w[b]), min(w[a], w[b]))] += 1
    return obs


if __name__ == "__main__":
    import sys
    sys.path.insert(0, "tools")
    import rec_load

    exact = near = total = 0
    pair_ok = pair_tot = 0
    mismatch_detail = Counter()

    for tid, eid, rounds in rec_load.all_events():
        for i, rd in enumerate(rounds):
            if i == 0 or rd["type"] not in rec_load.POWERED:
                continue
            w = rec_load.true_records(rounds, i)
            field = [e for p in rd["pairs"] for e in p[:2]] + list(rd["byes"])
            field = [e for e in field if e in w]
            if len(field) < 4:
                continue
            exp = expected_crossings(w, field)
            obs = observed_crossings(w, rd["pairs"])
            total += 1
            if exp == obs:
                exact += 1
            if sum(exp.values()) == sum(obs.values()):
                near += 1
            else:
                mismatch_detail[(sum(obs.values()) - sum(exp.values()))] += 1
            # per-pair: is each observed cross-pair at a predicted boundary?
            for k, v in obs.items():
                pair_tot += v
                pair_ok += min(v, exp.get(k, 0))

    print(f"powermatched rounds checked: {total}")
    print(f"  cascade predicts the exact crossing multiset: {100*exact/total:.2f}%")
    print(f"  predicts the right NUMBER of crossings:       {100*near/total:.2f}%")
    print(f"  observed cross-pairs at a predicted boundary: {100*pair_ok/max(pair_tot,1):.2f}%")
    print("\n  (observed - predicted) crossing count, when they disagree:")
    for k in sorted(mismatch_detail)[:12]:
        print(f"     {k:>+3}: {mismatch_detail[k]}")
