"""Contrast-detect AF firmware (v1.7).

Pure Python integers, deterministic: shared by the twin study
(scripts/af_loop_twin.py) and the RTL firmware-in-the-loop test
(tb/cocotb/test_3a_full.py), which feed it the AF_FV / AF_YS zone values read
over AXI4-Lite.

Focus measure (centre-weighted, brightness-normalised):
    FVn = (sum_z w_z FV_z << 16) // max(1, sum_z w_z YS_z)
  w = 4 for the centre 4 x 2 zones (cols 2..5, rows 2..3), 1 for the zones
  above / below them (rows 1 and 4), 0 elsewhere.  FV is a sum of first
  differences of luma; dividing by the luma sum of the same zones makes it a
  contrast measure, invariant to a global gain (AE exposure change) to first
  order, so AF can run while AE is still moving.

Search (one measurement per frame; the lens move takes effect on the next frame):
  COARSE: from the start position, step COARSE (4) positions toward the far end
          of the range.  A peak is confirmed when the best value stands out from
          the lowest value seen (2 best > 3 lo + 16: far out of focus the curve
          is flat and noisy), is strong (FVn >= 1024 = FV / luma sum >= 1/64: a
          defocused foreground turns semi-transparent at its edges and lets an
          in-focus background through as a weak secondary peak) and a lower
          value (by > 1/16) was measured on both sides of it (or it is at the
          range end).  Without such a peak the coarse scan covers the whole
          range and FINE searches around the global best.  When one side of the range
          is exhausted without a confirmed peak, reverse and continue beyond the
          other edge of the explored interval.
  FINE:   reverse after passing the peak: step 1 from the far side of the coarse
          best (best +- 3) back across it; ends when FVn drops below the fine
          best by > 1/16 after passing it, or at best -+ 3.
  DONE:   move to the best fine position (one more frame there).
3A coupling: FVn (FV / luma sum) is invariant to a small exposure change
(AE steady-state adjustments), but not to the large AE / AWB steps of a
transient (noise contrast changes with exposure).  The 3A firmware therefore
passes valid = stable(prev, cur) (exposure and R/B gains within 1/8 of the
previous frame); an invalid frame holds the lens and is measured again.
"""
from __future__ import annotations

COARSE = 4
DROP_SHIFT = 4                     # "dropped" = fv < best - best >> 4  (6.25 %)
FV_SHIFT = 16                      # FVn = (weighted FV << 16) // weighted luma sum
FV_STRONG = 1024                   # a peak may end the coarse scan early only if FVn >= 1/64 (contrast)
AF_ZW, AF_ZH, AF_CORE = 20, 20, 6
# centre-weighted: the 4 x 4 zones in the middle (cols 2..5, rows 1..4), centre rows x 4
WEIGHTS = [[0] * 8 for _ in range(6)]
for _r in range(1, 5):
    for _c in range(2, 6):
        WEIGHTS[_r][_c] = 4 if _r in (2, 3) else 1


def af_regs(zw=AF_ZW, zh=AF_ZH, core=AF_CORE, x0=0, y0=0):
    return dict(AF_WIN=x0 | (y0 << 16), AF_ZONE=zw | (zh << 12) | (core << 24))


def focus_value(fv, ys, weights=WEIGHTS):
    num = sum(weights[z // 8][z % 8] * fv[z] for z in range(48))
    den = sum(weights[z // 8][z % 8] * ys[z] for z in range(48))
    return (num << FV_SHIFT) // max(1, den)


def focus_value_raw(fv, weights=WEIGHTS):
    return sum(weights[z // 8][z % 8] * fv[z] for z in range(48))


def stable(prev, cur):
    """3A coupling: a frame is a valid AF measurement only when AE and AWB did not move by more
    than 1/8 since the previous frame (exposure, R and B gains).  prev / cur = (e, [gR, gG, gB])."""
    if prev is None:
        return False
    (e0, g0), (e1, g1) = prev, cur
    return (abs(e1 - e0) <= (e0 >> 3) and abs(g1[0] - g0[0]) <= (g0[0] >> 3)
            and abs(g1[2] - g0[2]) <= (g0[2] >> 3))


def _dropped(v, best):
    return v < best - (best >> DROP_SHIFT)


def _prominent(best, lo):
    return 2 * best > 3 * lo + 16           # best >= 1.5 x the lowest value seen (+ floor)


class HillClimb:
    """State machine: call step(fvn) once per frame with the FVn measured at self.pos;
    it returns the lens position for the next frame.  self.done when finished."""

    def __init__(self, n_pos, start):
        self.n = n_pos
        self.pos = self.start = int(start)
        self.state = "COARSE"
        self.dir = 1 if start < n_pos // 2 else -1
        self.meas = {}                    # coarse measurements pos -> FVn
        self.best_pos, self.best = None, -1
        self.n_meas = 0
        self.n_reversals = 0
        self.done = False
        self.trace = []                   # (pos, fvn, state)

    def _clamp(self, p):
        return max(0, min(self.n - 1, p))

    def _confirmed(self):
        """best is a real peak: prominent, and dropped (or the range end) on both sides."""
        lo = min(self.meas.values())
        if self.best < FV_STRONG or not _prominent(self.best, lo):
            return False
        b = self.best_pos
        left = b == 0 or any(p < b and _dropped(v, self.best) for p, v in self.meas.items())
        right = b == self.n - 1 or any(p > b and _dropped(v, self.best) for p, v in self.meas.items())
        return left and right

    def step(self, fvn, valid=True):
        if not valid:                              # AE / AWB transient: hold the lens, measure again
            self.n_wait = getattr(self, "n_wait", 0) + 1
            self.trace.append((self.pos, int(fvn), "WAIT"))
            return self.pos
        self.n_meas += 1
        self.trace.append((self.pos, int(fvn), self.state))
        if self.state == "COARSE":
            self.meas[self.pos] = fvn
            if fvn > self.best:
                self.best, self.best_pos = fvn, self.pos
            if self._confirmed():
                return self._to_fine()             # passed a real peak
            lo_e, hi_e = min(self.meas), max(self.meas)
            nxt = (hi_e if self.dir > 0 else lo_e) + self.dir * COARSE
            if nxt != self._clamp(nxt) and (hi_e if self.dir > 0 else lo_e) != self._clamp(nxt):
                nxt = self._clamp(nxt)             # last coarse step lands on the range end
            if nxt != self._clamp(nxt):
                # this side is fully explored: reverse, continue beyond the other edge
                self.dir = -self.dir
                self.n_reversals += 1
                nxt = (hi_e if self.dir > 0 else lo_e) + self.dir * COARSE
                if nxt != self._clamp(nxt):
                    nxt = self._clamp(nxt)
                    if nxt in self.meas:           # whole range explored
                        return self._to_fine()
            self.pos = nxt
            return self.pos
        if self.state == "FINE":
            if fvn > self.fbest:
                self.fbest, self.fbest_pos = fvn, self.pos
            elif _dropped(fvn, self.fbest) and (self.pos - self.fbest_pos) * self.dir > 0:
                return self._to_done()             # passed the fine peak
            nxt = self.pos + self.dir
            if nxt == self.best_pos:               # already measured in the coarse scan
                nxt += self.dir
            if (nxt - self.fend) * self.dir > 0 or nxt != self._clamp(nxt):
                return self._to_done()
            self.pos = nxt
            return self.pos
        if self.state == "DONE":
            self.done = True
        return self.pos

    def _to_fine(self):
        # reverse after passing the peak: step 1 from the far side of the coarse best back across it
        self.state = "FINE"
        b = self.best_pos
        lo, hi = self._clamp(b - (COARSE - 1)), self._clamp(b + (COARSE - 1))
        d = -1 if self.pos > b else 1              # come back toward (and across) the best
        first, self.fend = (lo, hi) if d > 0 else (hi, lo)
        self.dir = d
        self.fbest, self.fbest_pos = self.best, b
        if first == b:
            first += d
        if first != self._clamp(first) or (first - self.fend) * d > 0:
            return self._to_done()
        self.pos = first
        return self.pos

    def _to_done(self):
        self.state = "DONE"
        self.pos = self.fbest_pos
        return self.pos
