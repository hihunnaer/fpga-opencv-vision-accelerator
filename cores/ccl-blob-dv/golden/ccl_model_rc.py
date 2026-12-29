"""Bit/cycle-accurate streaming reference model of the label-recycling core (cca_core_rc, docs/spec_rc.md).

Mirrors the RTL exactly:
  * free-list deque FL (circular, MAX_LABELS entries, pointers rp <= fp <= mark <= wp):
      [rp, fp)   free labels (allocation pops at rp; a completed root is pushed back at rp-1),
      [fp, wp)   pending labels (killed by a union; a label killed in row r is released at the end of row r+1).
    The deque persists across frames (allocation order depends on history); reset/abort re-initialise it
    to 1..CAP in order.
  * labelling, union by smaller root, first-hop compression, feature merge, run flush: as v1 (golden/ccl_model.py)
  * candidate queue: the root found at the start of every run of row y-1 (row prep finds + pixel finds whose raw
    upper label starts a run) is queued during row y; the row-end pass after row y emits every queued root whose
    blob has no pixel in row y (complete), frees it, clears its FT entry (duplicates then see area 0)
  * after the last real row, one virtual background row (internal, not counted as stall) whose row-end pass
    emits every remaining blob; then all pending labels are released and the marker is sent
  * stall costs (spec_rc 3.3): union 4, flush 3, find depth+3, row-end pass 2 + 3/candidate + 5/emitted record,
    row prep 4 + finds. STALL_CYCLES counts only these intrinsic cycles (record back-pressure is excluded).
Pure Python, int arithmetic only.
"""
from __future__ import annotations

import numpy as np

C_UNION = 4
C_FLUSH = 3
C_ROWPREP = 4
C_RE_BASE = 2
C_RE_CAND = 3
C_RE_EMIT = 5


def live_bound(w):
    """Exact maximum number of simultaneously live labels for frames of width w (docs/spec_rc.md 4)."""
    return (3 * int(w) + 1) // 4


def _merge(a, b):
    if a[0] == 0:
        return list(b)
    if b[0] == 0:
        return list(a)
    return [a[0] + b[0], min(a[1], b[1]), max(a[2], b[2]), min(a[3], b[3]), max(a[4], b[4]),
            a[5] + b[5], a[6] + b[6]]


ZERO = [0] * 7


class RCCore:
    """Persistent model of one cca_core_rc instance (state carried from frame to frame)."""

    def __init__(self, max_labels=1024, cap=None):
        self.M = int(max_labels)
        assert self.M & (self.M - 1) == 0, "MAX_LABELS must be a power of two"
        self.cap = self.M - 1 if cap is None else int(cap)
        assert 1 <= self.cap <= self.M - 1
        self.MT = {}
        self.FT = {}
        self.frame_id = 0
        self.reinit()

    # ---------------------------------------------------------------- free list
    def reinit(self):
        self.FL = [0] * self.M
        for i in range(self.cap):
            self.FL[i] = i + 1
        self.rp, self.fp, self.wp, self.mark = 0, self.cap, self.cap, self.cap

    def entries(self):
        return (self.wp - self.rp) % self.M

    def live(self):
        # allocated and not free: live roots + pending (killed, not yet released) labels
        return self.cap - self.n_free()

    def n_free(self):
        return (self.fp - self.rp) % self.M

    # ---------------------------------------------------------------- one frame
    def frame(self, mask, min_area=0, abort_after=None, collect_trace=False):
        """Process one frame. abort_after=n: an abort beat follows the first n pixels (framing error).
        Returns dict(blobs (emission order), blob_count, allocs, peak_live, overflow, aborted, stall_cycles,
        frame_id, emit_rows (row index of the row-end pass that emitted each record; H = virtual row),
        unions, finds, find_depths, max_find_depth, candidates, dup_or_nonroot, ...)."""
        m = np.asarray(mask)
        assert m.ndim == 2
        H, W = m.shape
        rows = [list(map(bool, r)) for r in (m.astype(np.int64) != 0)]
        MT, FT, FL, M = self.MT, self.FT, self.FL, self.M
        LB = [0] * W
        stalls = 0
        overflow = False
        allocs = 0
        peak = self.live()
        blobs, emit_rows = [], []
        nunion = nfind = ncand = nskip = nrecycled = 0
        find_depths = {}
        freed_this_frame = set()
        trace = [] if collect_trace else None
        total = W * H
        n_limit = total if abort_after is None else min(int(abort_after), total)
        accepted = 0
        CQ = []

        def find(r):
            nonlocal nfind
            depth = 0
            p = MT[r]
            cur = r
            while p != cur:
                cur = p
                p = MT[cur]
                depth += 1
            if depth >= 2:
                MT[r] = cur
            nfind += 1
            find_depths[depth] = find_depths.get(depth, 0) + 1
            return cur, depth + 3

        def row_end(y, vrow):
            """Row-end pass after row y (vrow: the virtual row). Returns its cycle cost."""
            nonlocal ncand, nskip
            cost = C_RE_BASE
            for c in CQ:
                cost += C_RE_CAND
                ncand += 1
                f = FT[c]
                if MT[c] == c and f[0] != 0 and (vrow or f[4] != y):
                    if f[0] >= min_area:
                        blobs.append((f[1], f[3], f[2] - f[1] + 1, f[4] - f[3] + 1, f[0], f[5], f[6]))
                        emit_rows.append(y)
                        cost += C_RE_EMIT
                    FT[c] = list(ZERO)
                    self.rp = (self.rp - 1) % M
                    FL[self.rp] = c
                    freed_this_frame.add(c)
                    if trace is not None:
                        trace.append(("free_root", y, c))
                else:
                    nskip += 1
            CQ.clear()
            if vrow:
                self.fp = self.wp
            else:
                self.fp = self.mark
            self.mark = self.wp
            return cost

        def row_prep():
            cost = C_ROWPREP
            rawB = LB[0]
            rawC = LB[1] if W > 1 else 0
            B = 0
            if rawB:
                B, s = find(rawB)
                cost += s
                CQ.append(B)
            if rawC == 0:
                C = 0
            elif rawC == rawB:
                C = B
            else:
                C, s = find(rawC)
                cost += s
                if rawB == 0:
                    CQ.append(C)
            return rawC, B, C, cost

        aborted = False
        y = 0
        row_peak = []          # max live labels during row y (y = H: virtual row), for the per-row lemma check
        row_stall = []         # stall cycles of row y: row prep before it + per-pixel ops + its row-end pass
        for y in range(H + 1):
            vrow = (y == H)
            row_peak.append(self.live())
            st0 = stalls
            if y > 0:
                rawC, B, C, s = row_prep()
                if not vrow:
                    stalls += s
            else:
                rawC = 0
                B = C = 0
            A = D = 0
            run = None
            for x in range(W):
                if not vrow:
                    if accepted == n_limit:          # abort beat instead of the next pixel
                        aborted = True
                        break
                    p = rows[y][x]
                    accepted += 1
                else:
                    p = False
                st = 0
                rawN = LB[x + 2] if x + 2 < W else 0
                lo = hi = 0
                L = 0
                if p:
                    X = D if D else A
                    if D:
                        L = D
                    elif A:
                        L = A
                    elif B:
                        L = B
                    elif C:
                        L = C
                    else:
                        if self.rp == self.fp:
                            overflow = True
                            L = 0
                        else:
                            L = FL[self.rp]
                            self.rp = (self.rp + 1) % M
                            MT[L] = L
                            FT[L] = list(ZERO)
                            allocs += 1
                            if L in freed_this_frame:
                                nrecycled += 1
                            peak = max(peak, self.live())
                            row_peak[-1] = max(row_peak[-1], self.live())
                            if trace is not None:
                                trace.append(("alloc", x, y, L))
                    if X and C and C != X:
                        lo, hi = min(X, C), max(X, C)
                        L = lo
                flush_root = 0
                if L:
                    if run is None:
                        run = [1, x, x, x, y]
                    else:
                        run[0] += 1
                        run[2] = x
                        run[3] += x
                        run[4] += y
                else:
                    if run is not None:
                        flush_root = D
                        run_to_flush = run
                        run = None
                LB[x] = L
                if hi:
                    MT[hi] = lo
                    FT[lo] = _merge(FT[hi], FT[lo])
                    FL[self.wp] = hi
                    self.wp = (self.wp + 1) % M
                    A = lo if A == hi else A
                    B = lo if B == hi else B
                    C = lo if C == hi else C
                    D = lo if D == hi else D
                    st += C_UNION
                    nunion += 1
                    if trace is not None:
                        trace.append(("union", x, y, hi, lo))
                newD = L
                if x == W - 1 and run is not None:
                    flush_root = newD
                    run_to_flush = run
                    run = None
                if flush_root:
                    r = run_to_flush
                    FT[flush_root] = _merge(FT[flush_root], [r[0], r[1], r[2], y, y, r[3], r[4]])
                    st += C_FLUSH
                if x < W - 1:
                    nA, nB, nD = B, C, newD
                    if rawN == 0:
                        nC = 0
                    elif rawN == rawC:
                        nC = nB
                    else:
                        nC, s = find(rawN)
                        st += s
                        if rawC == 0:
                            CQ.append(nC)
                    A, B, C, D = nA, nB, nC, nD
                    rawC = rawN
                else:
                    st += row_end(y, vrow)
                if not vrow and accepted < total:
                    stalls += st
            if not vrow:
                row_stall.append(stalls - st0)
            if aborted:
                break

        if aborted:
            # abort: the core drops the frame state and re-initialises the free list (INIT sweep)
            self.reinit()
        res = dict(blobs=blobs, blob_count=len(blobs), allocs=allocs, peak_live=peak, overflow=overflow,
                   aborted=aborted, stall_cycles=stalls, frame_id=self.frame_id, emit_rows=emit_rows,
                   unions=nunion, finds=nfind, find_depths=find_depths,
                   max_find_depth=max(find_depths, default=0), candidates=ncand, skipped=nskip,
                   recycled_allocs=nrecycled, free_at_end=self.n_free(), entries_at_end=self.entries(),
                   live_at_end=self.live(), H=H, W=W, row_peak=row_peak, row_stall=row_stall)
        if trace is not None:
            res["trace"] = trace
        self.frame_id = (self.frame_id + 1) % 256
        return res


def ccl_stream_rc(mask, max_labels=1024, cap=None, min_area=0):
    """One frame on a freshly reset core (convenience wrapper)."""
    return RCCore(max_labels, cap).frame(mask, min_area=min_area)


def pipeline_rc(core, img, thresh=127, polarity=0, mask_mode=0, morph_en=0, min_area=0):
    from golden import ccl_model as M1
    m = M1.binarize(img, thresh, polarity, mask_mode)
    if morph_en:
        m = M1.morph_open3(m)
    return core.frame(m, min_area=min_area)
