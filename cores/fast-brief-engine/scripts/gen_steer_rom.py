#!/usr/bin/env python3
"""Generate rtl/orb_steer_rom.svh for rtl/fbe_orb_desc.sv from model/orb_golden.steered_tables().

Deterministic (fixed-seed lane assignment search); the output is committed.

Organisation (see the generated file header and docs in rtl/fbe_orb_desc.sv):
  * The 512 points of the 256 base pairs collapse to NPT unique base points (identical base points stay
    identical after any rotation, so they share one register).
  * Each unique point has a fixed home "slot" = lane*PPL + idx (K lanes, at most PPL points per lane).
    The steered-BRIEF register file is indexed by slot, so the 256 comparators are fixed wiring:
    bit k = rf[SLOT(p_k)] < rf[SLOT(q_k)].
  * 180-degree symmetry: steered_tables()[b+16] == -steered_tables()[b] (checked), so only bins 0..15 are
    stored; for bins 16..31 the engine reads patch column 30-col and row 30-row.
  * Schedule ROM, per half-bin hb = 0..15: NSTEP[hb] steps starting at START[hb].  One step = one smoothed
    patch column read (col = dx+15) + up to K lane writes; lane j field {row(5), idx(5)}, row = 31 -> idle.
    Points of a column are distributed over the steps of that column by lane; a lane's points in one
    column take consecutive steps.  The lane assignment is chosen by simulated annealing (fixed seed) to
    minimise the step counts over all 16 half-bins.
  * Orientation helpers: ORB umax as per-column disk half-height VMAX[|u|], tan constants TAN_Q16.

usage: python3 scripts/gen_steer_rom.py [--lanes 12] [--iters 1500000] [--out rtl/orb_steer_rom.svh]
"""
import argparse
import math
import os
import sys

import numpy as np

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(ROOT, "model"))
import orb_golden as og  # noqa: E402

SA_SEED = 20261206


def unique_points():
    P = og.v2_base_pairs().reshape(-1, 2)                 # (512, 2) dx, dy
    U, inv = np.unique(P, axis=0, return_inverse=True)
    return U, inv.reshape(-1)


def rotated_unique(T, inv, nu):
    """cols[b, u], rows[b, u] in 0..30 for b in 0..31 (patch coordinates dx+15, dy+15)."""
    Tp = T.reshape(32, 512, 2)
    cols = np.full((32, nu), -1, np.int64)
    rows = np.full((32, nu), -1, np.int64)
    for b in range(32):
        cols[b, inv] = Tp[b, :, 0] + 15
        rows[b, inv] = Tp[b, :, 1] + 15
        # consistency: every occurrence of a unique point maps to the same rotated point
        assert np.array_equal(cols[b, inv], Tp[b, :, 0] + 15)
        assert np.array_equal(rows[b, inv], Tp[b, :, 1] + 15)
    assert cols.min() >= 0 and cols.max() <= 30 and rows.min() >= 0 and rows.max() <= 30
    return cols, rows


def anneal(cols16, nu, K, ppl, iters, seed):
    rng = np.random.default_rng(seed)
    lane = np.arange(nu) % K
    rng.shuffle(lane)
    cnt = np.zeros((16, 31, K), np.int64)
    for b in range(16):
        np.add.at(cnt[b], (cols16[b], lane), 1)
    cm = cnt.max(2)
    steps = cm.sum(1)

    def obj(st):
        return int(st.sum()) + 4 * int(st.max())

    cur = obj(steps)
    best, bestlane = cur, lane.copy()
    pairs = rng.integers(nu, size=(iters, 2))
    unif = rng.random(iters)
    for it in range(iters):
        temp = 3.0 * (1.0 - it / iters) + 0.01
        i, k = int(pairs[it, 0]), int(pairs[it, 1])
        a, bl = lane[i], lane[k]
        if a == bl:
            continue
        ci, ck = cols16[:, i], cols16[:, k]
        bb = np.arange(16)
        np.add.at(cnt, (bb, ci, a), -1); np.add.at(cnt, (bb, ci, bl), 1)
        np.add.at(cnt, (bb, ck, bl), -1); np.add.at(cnt, (bb, ck, a), 1)
        old_i, old_k = cm[bb, ci].copy(), cm[bb, ck].copy()
        cm[bb, ci] = cnt[bb, ci].max(1)
        cm[bb, ck] = cnt[bb, ck].max(1)
        st2 = cm.sum(1)
        v = obj(st2)
        if v <= cur or unif[it] < math.exp((cur - v) / temp):
            cur = v
            lane[i], lane[k] = bl, a
            if v < best:
                best, bestlane = v, lane.copy()
        else:
            np.add.at(cnt, (bb, ci, a), 1); np.add.at(cnt, (bb, ci, bl), -1)
            np.add.at(cnt, (bb, ck, bl), 1); np.add.at(cnt, (bb, ck, a), -1)
            cm[bb, ck] = old_k
            cm[bb, ci] = old_i
    lane = bestlane
    # per-lane local index (ascending unique-point id)
    idx = np.zeros(nu, np.int64)
    for j in range(K):
        m = np.flatnonzero(lane == j)
        assert len(m) <= ppl, f"lane {j} has {len(m)} > {ppl} points"
        idx[m] = np.arange(len(m))
    return lane, idx


def build_schedule(cols16, rows16, lane, idx, K):
    """Return list over hb of list of steps; step = (col, [(row, idx) or None]*K)."""
    sched = []
    for b in range(16):
        steps = []
        for c in range(31):
            pts = np.flatnonzero(cols16[b] == c)
            if len(pts) == 0:
                continue
            per = [[int(u) for u in pts if lane[u] == j] for j in range(K)]
            n = max(len(p) for p in per)
            for s in range(n):
                ent = []
                for j in range(K):
                    if s < len(per[j]):
                        u = per[j][s]
                        ent.append((int(rows16[b, u]), int(idx[u])))
                    else:
                        ent.append(None)
                steps.append((c, ent))
        sched.append(steps)
    return sched


def verify(sched, lane, idx, inv, T, K, ppl):
    """Re-play the hardware algorithm for all 32 bins and compare with steered_tables()."""
    slot_of_u = lane * ppl + idx
    for b in range(32):
        hb, flip = b & 15, b >= 16
        pos = {}
        for c, ent in sched[hb]:
            cc = 30 - c if flip else c
            for j, e in enumerate(ent):
                if e is None:
                    continue
                r, l = e
                rr = 30 - r if flip else r
                s = j * ppl + l
                assert s not in pos, "slot written twice"
                pos[s] = (cc - 15, rr - 15)
        for k in range(256):
            pa = pos[int(slot_of_u[inv[2 * k]])]
            pb = pos[int(slot_of_u[inv[2 * k + 1]])]
            assert (pa[0], pa[1], pb[0], pb[1]) == tuple(int(v) for v in T[b, k]), (b, k)


def vmax_table():
    um = og.umax_table()
    V = []
    for a in range(16):
        V.append(max(v for v in range(16) if um[v] >= a))
    # equivalence with the disk definition
    disk = set(og.disk_offsets())
    alt = {(u, v) for u in range(-15, 16) for v in range(-15, 16) if abs(v) <= V[abs(u)]}
    assert disk == alt
    return V


def hexv(v, w):
    return f"{w}'h{v:0{(w + 3) // 4}x}"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--lanes", type=int, default=12)
    ap.add_argument("--iters", type=int, default=1500000)
    ap.add_argument("--out", default=os.path.join(ROOT, "rtl", "orb_steer_rom.svh"))
    a = ap.parse_args()
    K = a.lanes

    T = og.steered_tables()
    for b in range(16):
        assert np.array_equal(T[b + 16], -T[b]), "180-degree symmetry broken"
    U, inv = unique_points()
    nu = len(U)
    ppl = -(-nu // K) + 1                                  # one spare per lane for the annealer
    assert ppl <= 32
    cols, rows = rotated_unique(T, inv, nu)
    lane, idx = anneal(cols[:16], nu, K, ppl, a.iters, SA_SEED)
    ppl = int(np.bincount(lane, minlength=K).max())
    sched = build_schedule(cols[:16], rows[:16], lane, idx, K)
    verify(sched, lane, idx, inv, T, K, ppl)
    V = vmax_table()

    nstep = [len(s) for s in sched]
    start = np.concatenate([[0], np.cumsum(nstep)[:-1]]).astype(int)
    depth = int(sum(nstep))
    RW = 5 + 10 * K
    words = []
    for hb in range(16):
        for c, ent in sched[hb]:
            v = c
            for j, e in enumerate(ent):
                f = (31 << 5) if e is None else ((e[0] << 5) | e[1])
                v |= f << (5 + 10 * j)
            words.append(v)
    slot_of_u = lane * ppl + idx
    SW = max(1, int(K * ppl - 1).bit_length())

    L = []
    L.append("// AUTO-GENERATED by scripts/gen_steer_rom.py from model/orb_golden.steered_tables(). Do not edit.")
    L.append(f"// Steered BRIEF-256 (PATCH 31) schedule ROM for rtl/fbe_orb_desc.sv.  lanes K={K},"
             f" unique points {nu}, {ppl} slots/lane,")
    L.append(f"// steps per half-bin: max {max(nstep)}, mean {np.mean(nstep):.2f}, total (ROM depth) {depth}.")
    L.append("// Bins 16..31 use half-bin b-16 with column 30-col and row 30-row (180-degree symmetry, checked).")
    L.append("// ROM word (ORB_ROM_W bits): [4:0] = patch column (dx+15); lane j at [5+10j +: 10] = {row(dy+15), idx};")
    L.append("//   row == 31 -> lane idle.  Lane j / idx l writes register-file slot j*ORB_PPL + l.")
    L.append("// ORB_PAIR_SLOT entry k at [2*ORB_SW*k +: 2*ORB_SW] = {slot(q_k), slot(p_k)}; bit k = rf[p] < rf[q].")
    L.append(f"localparam integer ORB_K         = {K};")
    L.append(f"localparam integer ORB_PPL       = {ppl};")
    L.append(f"localparam integer ORB_NPT       = {nu};")
    L.append(f"localparam integer ORB_SW        = {SW};")
    L.append(f"localparam integer ORB_ROM_W     = {RW};")
    L.append(f"localparam integer ORB_ROM_DEPTH = {depth};")
    L.append(f"localparam integer ORB_MAX_STEP  = {max(nstep)};")
    L.append(f"localparam [31:0] ORB_TAN1 = 32'd{og.TAN_Q16[0]};   // round(tan(11.25 deg) * 2^16)")
    L.append(f"localparam [31:0] ORB_TAN2 = 32'd{og.TAN_Q16[1]};   // round(tan(22.50 deg) * 2^16)")
    L.append(f"localparam [31:0] ORB_TAN3 = 32'd{og.TAN_Q16[2]};   // round(tan(33.75 deg) * 2^16)")
    L.append("// ORB umax disk: column u covers rows |v| <= ORB_VMAX[4*|u| +: 4]")
    L.append("localparam [63:0] ORB_VMAX = {" + ", ".join(f"4'd{V[a]}" for a in range(15, -1, -1)) + "};")
    L.append("// half-bin start address [10*hb +: 10] and step count [7*hb +: 7]")
    L.append("localparam [159:0] ORB_BIN_START = {" + ", ".join(f"10'd{int(start[h])}" for h in range(15, -1, -1)) + "};")
    L.append("localparam [111:0] ORB_BIN_NSTEP = {" + ", ".join(f"7'd{nstep[h]}" for h in range(15, -1, -1)) + "};")
    ps = []
    for k in range(255, -1, -1):
        ps.append(hexv((int(slot_of_u[inv[2 * k + 1]]) << SW) | int(slot_of_u[inv[2 * k]]), 2 * SW))
    L.append(f"localparam [256*2*ORB_SW-1:0] ORB_PAIR_SLOT = {{")
    for i in range(0, 256, 8):
        L.append("  " + ", ".join(ps[i:i + 8]) + ("," if i + 8 < 256 else ""))
    L.append("};")
    L.append("// slot usage mask (1 = slot holds a point)")
    used = 0
    for s in slot_of_u:
        used |= 1 << int(s)
    L.append(f"localparam [{K * ppl}-1:0] ORB_SLOT_USED = {hexv(used, K * ppl)};")
    L.append("localparam [ORB_ROM_DEPTH*ORB_ROM_W-1:0] ORB_ROM = {")
    ws = [hexv(words[i], RW) for i in range(depth - 1, -1, -1)]
    for i in range(0, depth, 4):
        L.append("  " + ", ".join(ws[i:i + 4]) + ("," if i + 4 < depth else ""))
    L.append("};")
    with open(a.out, "w") as f:
        f.write("\n".join(L) + "\n")
    print(f"wrote {a.out}: K={K} NPT={nu} PPL={ppl} steps/half-bin max {max(nstep)} "
          f"mean {np.mean(nstep):.2f} depth {depth} width {RW}")


if __name__ == "__main__":
    main()
