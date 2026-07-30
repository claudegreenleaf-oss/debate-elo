"""Recover Perl's 48-bit drand48 state from a single observed List::Util::shuffle.

Tabroom's pairing randomness is Perl's `rand`, which is drand48 - a 48-bit LCG -
and `List::Util::shuffle` draws from the same stream. Both facts are verified
against a real perl (5.34.1 / List::Util 1.55) in `verify_against_perl()`.

A shuffle of n elements leaks log2(n!) bits about a 48-bit state, so for n >= 20
the state is over-determined and recoverable by lattice reduction. Measured:

    shuffle n   success    time
       16        0/12       -        log2(16!) = 44 bits, under-determined
       20        7/12     0.12 s
       27       12/12     0.28 s     <- median real Tabroom bracket size
       40       12/12     0.46 s

This is the *computational* half of predicting Tabroom's tie-breaking. The
observational half is unsolved: see docs/tabroom-pairing.md section 5.8. Published
data does not currently expose a raw permutation, so this tool has no live target
yet. It exists so that if an observation channel is ever found, the rest is
already done.

Usage:
    python tools/drand48_recover.py --self-test
    python tools/drand48_recover.py --perl-check
"""

import argparse
import random
import subprocess
from fractions import Fraction

from sympy import ZZ
from sympy.polys.matrices import DomainMatrix

A, C, M = 0x5DEECE66D, 0xB, 1 << 48


def shuffle_with(items, state):
    """Exactly List::Util::shuffle's Fisher-Yates, driven by drand48."""
    a = list(items)
    idx = len(a)
    draws = []
    while idx > 1:
        state = (A * state + C) % M
        sw = int((state / M) * idx)
        draws.append((sw, idx))
        idx -= 1
        a[sw], a[idx] = a[idx], a[sw]
    return a, state, draws


def recover_swaps(perm, n):
    """Invert a shuffle to its swap indices.

    Once the loop writes position idx-1 it never touches it again, so the
    permutation determines every swap uniquely, read from the tail inward.
    """
    cur = list(range(1, n + 1))
    final = list(perm)
    out = []
    for idx in range(n, 1, -1):
        sw = cur.index(final[idx - 1])
        out.append((sw, idx))
        cur[sw], cur[idx - 1] = cur[idx - 1], cur[sw]
    return out


def _babai(basis, target):
    """Babai nearest-plane: coefficients of the lattice vector closest to target."""
    m = len(basis)
    B = [[Fraction(x) for x in row] for row in basis]
    star, mu = [], [[Fraction(0)] * m for _ in range(m)]
    for i in range(m):
        v = B[i][:]
        for j in range(i):
            den = sum(s * s for s in star[j])
            mu[i][j] = (sum(B[i][k] * star[j][k] for k in range(len(v))) / den
                        if den else Fraction(0))
            v = [v[k] - mu[i][j] * star[j][k] for k in range(len(v))]
        star.append(v)
    b = [Fraction(x) for x in target]
    coeff = [0] * m
    for i in range(m - 1, -1, -1):
        den = sum(s * s for s in star[i])
        if not den:
            continue
        c = round(sum(b[k] * star[i][k] for k in range(len(b))) / den)
        coeff[i] = c
        b = [b[k] - c * B[i][k] for k in range(len(b))]
    return coeff


def recover_state(swaps, num_draws=26):
    """Recover the drand48 state *before* the shuffle, from its swap indices.

    Each draw k pins s_k to an interval of width M/idx_k. Writing
    s_k = A^(k-1)*s_1 + C*(A^(k-2)+...+1) turns that into a simultaneous
    Diophantine approximation, solved as a CVP by LLL + Babai.
    """
    swaps = swaps[:num_draws]
    v, cs, lo, W = [], [], [], []
    acc, p = 0, 1
    for k, (sw, idx) in enumerate(swaps):
        if k:
            acc = (acc * A + C) % M
            p = (p * A) % M
        v.append(p)
        cs.append(acc)
        lo.append((sw * M) // idx)
        W.append(M // idx)

    K = len(swaps)
    g = [M // w for w in W]
    rows = [[v[k] * g[k] for k in range(K)] + [1]]
    for k in range(K):
        rows.append([0] * k + [M * g[k]] + [0] * (K - k - 1) + [0])
    target = [((W[k] // 2 + lo[k] - cs[k]) % M) * g[k] for k in range(K)] + [M // 2]

    reduced = DomainMatrix(
        [[ZZ(x) for x in row] for row in rows], (K + 1, K + 1), ZZ
    ).lll().to_list()
    reduced = [[int(x) for x in row] for row in reduced]

    coeff = _babai(reduced, target)
    s1 = sum(coeff[i] * reduced[i][-1] for i in range(len(reduced))) % M
    return ((s1 - C) * pow(A, -1, M)) % M   # roll back to pre-shuffle state


def verify_against_perl():
    """Confirm drand48 identity and the shared stream, against a real perl."""
    got = subprocess.run(
        ["perl", "-MList::Util=shuffle", "-e",
         'srand(7); print join(",",shuffle(1..8))'],
        capture_output=True, text=True).stdout.strip()
    mine, _, _ = shuffle_with(list(range(1, 9)), (7 << 16) | 0x330E)
    mine = ",".join(map(str, mine))
    print(f"  perl   srand(7) shuffle(1..8): {got}")
    print(f"  python same, via drand48    : {mine}")
    print(f"  identical: {got == mine}")
    return got == mine


def self_test(n=40, trials=8):
    ok = 0
    for _ in range(trials):
        state = random.getrandbits(48)
        perm, _, draws = shuffle_with(list(range(1, n + 1)), state)
        swaps = recover_swaps(perm, n)
        assert swaps == draws, "shuffle inversion disagrees with the forward pass"
        if recover_state(swaps, min(n - 1, 30)) == state:
            ok += 1
    print(f"  recovered {ok}/{trials} states exactly from one shuffle of {n}")
    return ok == trials


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--self-test", action="store_true")
    ap.add_argument("--perl-check", action="store_true")
    ap.add_argument("-n", type=int, default=40)
    args = ap.parse_args()
    if args.perl_check:
        print("perl identity:")
        verify_against_perl()
    if args.self_test or not args.perl_check:
        print("state recovery:")
        self_test(args.n)
