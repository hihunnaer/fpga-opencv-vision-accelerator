#!/usr/bin/env python3
"""Machine-checked part of the live-label bound of cca_core_rc (docs/spec_rc.md section 4).

Lemma (paper argument in docs/spec_rc.md 4.1): while row y is processed, every allocated, not-yet-free label
belongs to one of
  * T(P,Q)  roots inherited from row y-2 whose run touches row y-1 (one per such run of P at most),
  * A(P,Q)  labels allocated in row y-1 (one per run of Q whose first pixel has an empty upper neighbourhood),
  * A(Q,R)  labels allocated in row y,
with P, Q, R = rows y-2, y-1, y (rows outside the frame are empty). So live <= F(P,Q,R) = T + A + A.

This script proves  max over all rows P,Q,R of width W of F(P,Q,R) = floor((3W+1)/4):
  1. exact maximum for every W = 1..WMAX (default 1024) by dynamic programming over columns (the DP enumerates
     all 8^W column sequences implicitly: F is a sum of terms that depend on 3 neighbouring columns + 1 flag);
  2. for ALL W: a potential-function certificate phi over the 128 DP states with exact rational arithmetic:
        gain(s,a) + phi(next(s,a)) <= 3/4 + phi(s)   for every state s and column a,
        phi(s) >= 0 for every state that may end a row, phi(start state) <= 1/4 for every first column,
     which telescopes to F <= 3W/4 + 1/4, i.e. F <= floor((3W+1)/4);
  3. brute force agrees with the DP (cross-check of the DP encoding): every (P,Q,R) triple enumerated for W <= 6;
     for W = 7, 8 every (P,Q) pair with the exact inner maximum over all R of A(Q,R) (the only term of F that
     depends on R), which is the same maximum over all 2^(3W) triples; both forms are compared for W <= 6;
  4. a witness row triple reaching floor((3W+1)/4) is constructed for every W <= WMAX and evaluated
     with the direct (non-DP) definition of F.
Writes reports/live_bound_rc.json; exit 1 on any failure.
"""
import json
import os
import sys
import time
from fractions import Fraction

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
NEG = None   # -infinity


def bound(w):
    return (3 * w + 1) // 4


# ------------------------------------------------------------------ direct definition of F
def runs(row):
    out, x, W = [], 0, len(row)
    while x < W:
        if row[x]:
            s = x
            while x + 1 < W and row[x + 1]:
                x += 1
            out.append((s, x))
        x += 1
    return out


def F_direct(P, Q, R):
    W = len(P)
    g = lambda r, x: r[x] if 0 <= x < W else 0          # noqa: E731
    T = sum(1 for s, e in runs(P) if any(g(Q, k) for k in range(s - 1, e + 2)))
    A = lambda U, L: sum(1 for s, _ in runs(L) if not (g(U, s - 1) or g(U, s) or g(U, s + 1)))  # noqa: E731
    return T + A(P, Q) + A(Q, R)


# ------------------------------------------------------------------ column automaton
# column c = p | q<<1 | r<<2 ; state before column x: (c[x-1], c[x], k) with k = "the P run containing x-1 has
# already been counted as touching Q"; the transition reads a = c[x+1] and scores column x.
def P_(c): return c & 1
def Q_(c): return (c >> 1) & 1
def R_(c): return (c >> 2) & 1


def step(state, a):
    cm, c, k = state
    gain = 0
    if Q_(c) and not Q_(cm) and not (P_(cm) or P_(c) or P_(a)):     # A(P,Q): run of Q starts at x, P empty above
        gain += 1
    if R_(c) and not R_(cm) and not (Q_(cm) or Q_(c) or Q_(a)):     # A(Q,R)
        gain += 1
    if P_(c):
        cont = k if P_(cm) else 0
        touch = Q_(cm) or Q_(c) or Q_(a)
        if touch and not cont:                                       # T(P,Q): first touching column of the run
            gain += 1
        k2 = 1 if (cont or touch) else 0
    else:
        k2 = 0
    return gain, (c, a, k2)


STATES = [(cm, c, k) for cm in range(8) for c in range(8) for k in (0, 1)]


def dp_max(wmax):
    """f[W] = max F over all row triples of width W, for W = 1..wmax (forward DP)."""
    best = {}
    cur = {(0, c0, 0): 0 for c0 in range(8)}        # before column 0: c[-1] = 0
    for W in range(1, wmax + 1):
        # finishing here: column W-1 is scored with a = 0 (outside the frame)
        best[W] = max(v + step(s, 0)[0] for s, v in cur.items())
        nxt = {}
        for s, v in cur.items():
            for a in range(8):
                g, s2 = step(s, a)
                if v + g > nxt.get(s2, -1):
                    nxt[s2] = v + g
        cur = nxt
    return best


def certificate(iters=400):
    """Value iteration with exact fractions: phi_n(s) = max over n-column continuations (last read a = 0) of
    gain - 3/4 per column; phi = sup_n phi_n. Returns phi once it is a fixed point, else None."""
    lam = Fraction(3, 4)
    V = {s: (Fraction(0) if s[1] == 0 else NEG) for s in STATES}   # 0 columns left: c[x] must be outside (0)
    phi = dict(V)
    for n in range(1, iters + 1):
        V2 = {}
        for s in STATES:
            m = NEG
            for a in range(8):
                g, s2 = step(s, a)
                if V[s2] is NEG:
                    continue
                v = g - lam + V[s2]
                if m is NEG or v > m:
                    m = v
            V2[s] = m
        V = V2
        changed = False
        for s in STATES:
            if V[s] is not NEG and (phi[s] is NEG or V[s] > phi[s]):
                phi[s] = V[s]
                changed = True
        if not changed and n > 16:
            return phi, n
    return None, iters


def check_certificate(phi):
    lam = Fraction(3, 4)
    bad = []
    for s in STATES:
        if phi[s] is NEG:
            bad.append(f"phi undefined at {s}")
            continue
        for a in range(8):
            g, s2 = step(s, a)
            if g + phi[s2] > lam + phi[s]:
                bad.append(f"inequality fails at {s} a={a}")
    # a row may end in any state whose current column is outside (0): phi >= 0 there
    ends = [s for s in STATES if s[1] == 0]
    if any(phi[s] < 0 for s in ends):
        bad.append("phi < 0 on an end state")
    starts = [(0, c0, 0) for c0 in range(8)]
    smax = max(phi[s] for s in starts)
    if smax > Fraction(1, 4):
        bad.append(f"phi(start) = {smax} > 1/4")
    return bad, smax


def brute(W):
    best = 0
    N = 1 << W
    rows = [[(v >> x) & 1 for x in range(W)] for v in range(N)]
    for P in rows:
        for Q in rows:
            for R in rows:
                best = max(best, F_direct(P, Q, R))
    return best


def brute_separable(W):
    """max over all (P,Q,R) of F = T(P,Q) + A(P,Q) + A(Q,R): R enters only A(Q,R), so the maximum is
    max over (P,Q) of T(P,Q) + A(P,Q) + max_R A(Q,R), with max_R computed exhaustively per Q (F_direct throughout)."""
    rows = [[(v >> x) & 1 for x in range(W)] for v in range(1 << W)]
    zero = [0] * W
    base = F_direct(zero, zero, zero)
    # A(Q,R) alone = F_direct(0, Q, R) - T(0, Q) - A(0, Q) = F_direct(0,Q,R) - F_direct(0,Q,0)
    aq = [max(F_direct(zero, Q, R) for R in rows) - F_direct(zero, Q, zero) for Q in rows]
    best = 0
    for P in rows:
        for qi, Q in enumerate(rows):
            best = max(best, F_direct(P, Q, zero) + aq[qi] - base)
    return best


def witness(W):
    """Argmax row triple of width W reconstructed from the DP (backtracking), evaluated with F_direct.
    (For W >= 4 it is the period-4 pattern P=1010.., Q=0100.., R=0001.. up to the tail.)"""
    layers = []
    cur = {(0, c0, 0): (0, None, c0) for c0 in range(8)}   # state -> (value, prev state, column)
    for x in range(W):
        layers.append(cur)
        if x == W - 1:
            break
        nxt = {}
        for s, (v, _, _) in cur.items():
            for a in range(8):
                g, s2 = step(s, a)
                if s2 not in nxt or v + g > nxt[s2][0]:
                    nxt[s2] = (v + g, s, a)
        cur = nxt
    last = max(cur, key=lambda s: cur[s][0] + step(s, 0)[0])
    cols, s = [], last
    for x in range(W - 1, -1, -1):
        cols.append(s[1])
        s = layers[x][s][1]
    cols.reverse()
    P = [P_(c) for c in cols]
    Q = [Q_(c) for c in cols]
    R = [R_(c) for c in cols]
    return F_direct(P, Q, R), (P, Q, R)


def main():
    wmax = int(sys.argv[1]) if len(sys.argv) > 1 else 1024
    t0 = time.time()
    fails = []
    f = dp_max(wmax)
    dp_bad = [W for W in range(1, wmax + 1) if f[W] != bound(W)]
    if dp_bad:
        fails.append(f"DP maximum != floor((3W+1)/4) for W in {dp_bad[:10]}")
    phi, n = certificate()
    if phi is None:
        fails.append("value iteration did not reach a fixed point")
        cert_bad, smax = ["no certificate"], None
    else:
        cert_bad, smax = check_certificate(phi)
        fails += cert_bad
    br = {}
    for W in range(1, 9):
        if W <= 6:
            br[W] = brute(W)
            sep = brute_separable(W)
            if sep != br[W]:
                fails.append(f"separable brute force W={W}: {sep} != full triple enumeration {br[W]}")
        else:
            br[W] = brute_separable(W)
        if W <= wmax and br[W] != f[W]:
            fails.append(f"brute force W={W}: {br[W]} != DP {f[W]}")
    wit, wit_rows = {}, {}
    for W in list(range(1, 33)) + [64, 640, 1024]:
        if W > wmax:
            continue
        v, (P, Q, R) = witness(W)
        wit[W] = v
        if W <= 16:
            wit_rows[W] = ["".join(map(str, r)) for r in (P, Q, R)]
        if v != bound(W):
            fails.append(f"witness W={W}: F={v} != {bound(W)}")
    out = dict(claim="max over rows P,Q,R of width W of T(P,Q)+A(P,Q)+A(Q,R) == floor((3W+1)/4)",
               dp_checked_widths=f"1..{wmax}", dp_mismatches=dp_bad[:20],
               certificate=dict(states=len(STATES), value_iterations=n,
                                phi_start_max=str(smax) if smax is not None else None,
                                inequalities_checked=len(STATES) * 8, violations=cert_bad[:10],
                                phi={f"{s}": str(v) for s, v in sorted(phi.items())} if phi else None),
               brute_force=br, witness_F=wit, witness_rows_PQR=wit_rows, bound_examples={w: bound(w) for w in (1, 2, 3, 4, 5, 8, 64, 640, 1024)},
               fails=fails, seconds=round(time.time() - t0, 1), proved_all_W=not fails)
    os.makedirs(os.path.join(ROOT, "reports"), exist_ok=True)
    json.dump(out, open(os.path.join(ROOT, "reports", "live_bound_rc.json"), "w"), indent=1)
    print(f"live bound: DP W=1..{wmax} mismatches={len(dp_bad)}; certificate phi(start)<= {smax} "
          f"({len(cert_bad)} violations, {n} iterations); brute W<=8 {br}; witnesses {wit}; "
          f"{'PROVED' if not fails else 'FAILED'} in {out['seconds']} s")
    for x in fails[:10]:
        print("FAIL:", x)
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
