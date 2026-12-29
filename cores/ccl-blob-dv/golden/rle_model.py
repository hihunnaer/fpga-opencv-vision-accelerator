"""Bit-exact model of the 2 px/clk run-length blob analyzer (rtl/rle/, docs/spec_rle.md).

* `run_entries(mask)`  -- the run FIFO entries of rle_runs.sv (one per beat that completes a run or ends a row).
* `rle_label(mask, ...)` -- cca_rle_core.sv: run-based union-find (same MT / FT / find / union / flush rules as
  the v1 core), exact record stream and order, labels_used, overflow and the per-frame work-cycle count reported
  as STALL_CYCLES (spec_rle.md 4.4), plus the per-entry work costs used by the cycle model.
* `pipeline_cycles(...)` -- cycle model of rle_top for back-to-back input (TVALID always 1, TREADY of the record
  stream always 1): input stall cycles and the cycle of every beat acceptance (spec_rle.md 5).
Pure Python + NumPy. Independent of golden/ccl_model.py except for the shared binarize / OpenCV helpers.
"""
from __future__ import annotations

from collections import deque

import numpy as np

from golden.ccl_model import binarize, opencv_blobs, multiset_equal  # noqa: F401  (re-exported for scripts)


def run_entries(mask):
    """Entries of rle_runs.sv: dicts {rv, s, e, sx, sy, extra, eor, eof} (abort entries are not modelled here)."""
    m = np.asarray(mask).astype(np.int64) != 0
    H, W = m.shape
    WB = (W + 1) // 2
    out = []
    for y in range(H):
        r, rs, rsx, rsy = False, 0, 0, 0
        row = m[y]
        for bx in range(WB):
            x = 2 * bx
            a = bool(row[x])
            b = bool(row[x + 1]) if x + 1 < W else False
            eol = bx == WB - 1
            c1, c2, c3 = r and not a, a and not b, b and eol
            s_a = rs if r else x
            sx_a = (rsx if r else 0) + x
            sy_a = (rsy if r else 0) + y
            s_b = s_a if a else x + 1
            sx_b = (sx_a if a else 0) + x + 1
            sy_b = (sy_a if a else 0) + y
            if c1:
                run = (rs, x - 1, rsx, rsy)
            elif c2:
                run = (s_a, x, sx_a, sy_a)
            else:
                run = (s_b, x + 1, sx_b, sy_b)
            rv = c1 or c2 or c3
            if rv or eol:
                out.append(dict(rv=rv, s=run[0], e=run[1], sx=run[2], sy=run[3], extra=c1 and c3, eor=eol,
                                eof=eol and y == H - 1, beat=y * WB + bx))
            r = b and not eol
            rs, rsx, rsy = s_b, sx_b, sy_b
    return out


def _merge(a, b):
    if a[0] == 0:
        return list(b)
    if b[0] == 0:
        return list(a)
    return [a[0] + b[0], min(a[1], b[1]), max(a[2], b[2]), min(a[3], b[3]), max(a[4], b[4]),
            a[5] + b[5], a[6] + b[6]]


# work-cycle costs of cca_rle_core (states other than IDLE / SWAIT; spec_rle.md 4.4)
C_CMP, C_ADV, C_UNION, C_ALLOC, C_FLUSH, C_EOR, C_EOR_LAST = 1, 2, 4, 1, 3, 2, 1


def rle_label(mask, max_labels=4096, min_area=0):
    """Returns dict: blobs (emission order, (xmin, ymin, w, h, area, sum_x, sum_y)), labels_used, overflow,
    stall_cycles (= work cycles), entries, entry_costs (work cycles of each entry), runs, unions, finds,
    max_find_depth, allocs."""
    m = np.asarray(mask)
    H, W = m.shape
    ents = run_entries(m)
    MT, FT = {}, {}
    next_label = 1
    overflow = False
    prev, cur = [], []
    j = 0
    hv = False
    h = None                 # [s, e, lab]
    h_root, h_rv = 0, False
    y = 0
    work = 0
    costs = []
    st = dict(unions=0, finds=0, max_find_depth=0, runs=0)

    def find(l):
        nonlocal work
        st["finds"] += 1
        path = [l]
        while MT[path[-1]] != path[-1]:
            path.append(MT[path[-1]])
        d = len(path) - 1
        st["max_find_depth"] = max(st["max_find_depth"], d)
        work += d + 3
        if d >= 2:
            MT[l] = path[-1]          # first-hop compression
        return path[-1]

    def advance():
        nonlocal j, hv, h, h_rv, work
        work += C_ADV
        j += 1
        hv = j < len(prev)
        h = list(prev[j]) if hv else None
        h_rv = False

    for ent in ents:
        w0 = work
        runs = []
        if ent["rv"]:
            runs.append((ent["s"], ent["e"], ent["sx"], ent["sy"]))
            if ent["extra"]:
                runs.append((W - 1, W - 1, W - 1, y))
        for (s, e, sx, sy) in runs:
            st["runs"] += 1
            L = 0
            while True:
                work += C_CMP
                if hv and h[1] + 1 < s:
                    advance()
                    continue
                if hv and h[0] <= e + 1:
                    if not h_rv:
                        h_root = find(h[2])
                        h_rv = True
                        continue
                    keep = h[1] > e
                    if L == 0 or L == h_root:
                        L = h_root
                    else:
                        lo, hi = min(L, h_root), max(L, h_root)
                        MT[hi] = lo
                        FT[lo] = _merge(FT[lo], FT[hi])
                        L = lo
                        h_root = lo
                        st["unions"] += 1
                        work += C_UNION
                    if keep:
                        break
                    advance()
                    continue
                break
            feat = [e - s + 1, s, e, y, y, sx, sy]
            if L == 0:
                work += C_ALLOC
                if next_label == max_labels:
                    overflow = True       # run dropped
                else:
                    n = next_label
                    next_label += 1
                    MT[n] = n
                    FT[n] = feat
                    cur.append((s, e, n))
            else:
                work += C_FLUSH
                FT[L] = _merge(FT[L], feat)
                cur.append((s, e, L))
        if ent["eor"]:
            if ent["eof"]:
                work += C_EOR_LAST
            else:
                work += C_EOR
                prev, cur = cur, []
                j = 0
                hv = len(prev) > 0
                h = list(prev[0]) if hv else None
                h_rv = False
                y += 1
        costs.append(work - w0)
    n_used = next_label - 1
    blobs = []
    if not overflow:
        for l in range(1, n_used + 1):
            if MT[l] == l and FT[l][0] >= min_area:
                a, xmn, xmx, ymn, ymx, sx, sy = FT[l]
                blobs.append((xmn, ymn, xmx - xmn + 1, ymx - ymn + 1, a, sx, sy))
    return dict(blobs=blobs, labels_used=n_used, overflow=overflow, stall_cycles=work, entries=len(ents),
                entry_costs=costs, allocs=n_used, **st)


def count_run_labels(mask):
    """Allocations of the run labeller without a capacity limit: runs with no 8-overlapping run in the previous
    row (a direct definition, independent of the labeller loop)."""
    m = np.asarray(mask).astype(np.int64) != 0
    H, W = m.shape
    n = 0
    for y in range(H):
        x = 0
        while x < W:
            if m[y, x]:
                s = x
                while x < W and m[y, x]:
                    x += 1
                e = x - 1
                if y == 0 or not m[y - 1, max(0, s - 1):min(W, e + 2)].any():
                    n += 1
            else:
                x += 1
    return n


def pipeline_cycles(mask, run_aw=9, res=None, max_labels=4096):
    """Cycle model of rle_top for one frame fed back to back (TVALID = 1 from the SOF beat on, the record stream
    never back-pressured, all blocks idle at the start). Simulates, cycle by cycle, exactly the registers that
    decide the input handshake: the skid buffer (axis_skid), the run FIFO pointers and output register
    (fwft_fifo, 2^run_aw RAM entries) and the labeller's busy time (1 pop cycle + the entry's work cycles from
    rle_label). Returns dict(in_stall = cycles with TVALID = 1 and TREADY = 0 after the first beat was accepted,
    span = last accept cycle - first accept cycle, beats, label_cycles = cycles the labeller needs at least).
    Valid for frames without overflow handling differences (the costs come from rle_label)."""
    m = np.asarray(mask)
    H, W = m.shape
    WB = (W + 1) // 2
    NB = WB * H
    if res is None:
        res = rle_label(m, max_labels=max_labels)
    ents = run_entries(m)
    has_ent = {e["beat"]: i for i, e in enumerate(ents)}
    costs = res["entry_costs"]
    D = 1 << run_aw
    # state
    k = 0                      # next input beat to accept
    armed = False              # the SOF beat has been seen once (arm cycle, TREADY = 0)
    sk_mv, sk_md, sk_v, sk_d = False, None, False, None    # skid output register / parked beat (beat index)
    wp = rp = 0
    fq = deque()               # entry indices in the FIFO RAM (FIFO order)
    f_mv, f_md = False, None   # FIFO output register
    busy = 0                   # labeller work cycles left (0 = IDLE)
    first = last = None
    stall = 0
    cyc = 0
    done_entries = 0
    while done_entries < len(ents):
        # fast-forward: while the labeller is busy and the FIFO output register is full, the only state that
        # changes is the busy counter (and the stall count), provided nothing upstream can move either: input
        # blocked (FIFO RAM full, skid output and skid register full) or input finished with an empty skid.
        if busy > 1 and f_mv and ((wp - rp == D and sk_mv and sk_v) or (k >= NB and not sk_mv and not sk_v)):
            n = busy - 1
            busy -= n
            cyc += n
            if k < NB and armed and first is not None:
                stall += n
        cyc += 1
        if cyc > 50 * (NB + 10) + 10 * sum(costs) + 1000:
            raise RuntimeError("cycle model did not converge")
        # ---- combinational
        idle = busy == 0
        pop = f_mv and idle
        rd = (wp != rp) and (not f_mv or pop)
        f_sready = (wp - rp) != D
        ext_acc = sk_mv and f_sready
        push = ext_acc and (sk_md in has_ent)
        sk_sready = not sk_v
        in_valid = k < NB
        if in_valid and not armed:
            in_acc = False
            armed_now = True
        else:
            armed_now = armed
            in_acc = in_valid and sk_sready
            if in_valid and not sk_sready and first is not None:
                stall += 1
        # ---- registers
        if busy:
            busy -= 1
        if pop:
            busy = costs[f_md]
            done_entries += 1
        if push:
            fq.append(has_ent[sk_md])
            wp += 1
        if rd:
            f_md = fq.popleft()
            rp += 1
            f_mv = True
        elif pop:
            f_mv = False
        s_valid = in_valid and armed           # guard forwards the beat while in frame
        if not sk_mv or ext_acc:
            if sk_v:
                sk_mv, sk_md, sk_v = True, sk_d, False
            else:
                sk_mv, sk_md = s_valid, (k if s_valid else None)
        elif s_valid and sk_sready:
            sk_v, sk_d = True, k
        if in_acc:
            if first is None:
                first = cyc
            last = cyc
            k += 1
        armed = armed_now
    return dict(in_stall=stall, span=(last - first) if first is not None else 0, beats=NB,
                label_cycles=len(ents) + sum(costs))
