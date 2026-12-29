"""Gray-world AWB firmware, shared by the cocotb firmware-in-the-loop test and
the Python twin.  Pure integer arithmetic (Python ints, no overflow).

    gR_target = clamp(((SumG * NR) << 8) // (SumR * NG), 256, 4095)   (same for B)
    g += (g_target - g) >> 1          (arithmetic shift; G gain fixed at 256)
    any of SumR, SumG, SumB, NR, NG, NB == 0  -> keep the previous gains

The statistics are taken pre-WB, so the target does not depend on the gains.
"""
from __future__ import annotations

G_FIXED = 256
GAIN_MIN, GAIN_MAX = 256, 4095


def _target(sum_g, n_c, sum_c, n_g):
    t = ((sum_g * n_c) << 8) // (sum_c * n_g)
    return max(GAIN_MIN, min(GAIN_MAX, t))


def targets(stats):
    s, n = stats["SUM"], stats["CNT"]
    if min(s) == 0 or min(n) == 0:
        return None
    return (_target(s[1], n[0], s[0], n[1]), G_FIXED, _target(s[1], n[2], s[2], n[1]))


def awb_update(stats, gains):
    """stats = {'SUM': [R, G, B], 'CNT': [R, G, B]}; gains = [gR, gG, gB] (u4.8)."""
    t = targets(stats)
    if t is None:
        return list(gains)
    gr = gains[0] + ((t[0] - gains[0]) >> 1)
    gb = gains[2] + ((t[2] - gains[2]) >> 1)
    return [gr, G_FIXED, gb]


def fixed_point(stats):
    """The loop's target gains for constant statistics.  NOTE: because of the
    arithmetic `>> 1`, awb_update approaching from below stalls at target - 1
    (t - g = 1 -> step 0); from above it reaches the target exactly.  Checks of
    the converged loop must allow -1 LSB (or iterate awb_update)."""
    t = targets(stats)
    return None if t is None else list(t)
