"""Auto-exposure firmware + integer sensor model (stretch goal "AE").

Shared by the cocotb 3A loop (tb/cocotb/test_3a_loop.py) and its twin
(scripts/ae_loop_twin.py): pure Python integers, deterministic.

Sensor model (exposure changes the *next* RAW frame):
    raw = BL + min(SAT - BL, (s * E + 128) >> 8)
  s : scene signal per pixel in RAW units above black at exposure 1.0
      (int64 array, CFA mosaic), E : exposure, u16 Q8 (256 = 1.0).

AE firmware (from the 64-bin luma histogram of the previous frame):
    m   = round(sum_i h[i] * (4 i + 2) / N)      mean luma (bin centres), N = sum h
    E_t = E * T^2 // m^2                          display gamma ~ 2: luma ~ sqrt(exposure)
    E_t = clamp(E_t, E // 4, 4 E)                 at most 2 stops per frame
    E  += (E_t - E) >> 1                          damped (arithmetic shift)
    E   = clamp(E, E_MIN, E_MAX)
  N == 0 -> keep E.
"""
from __future__ import annotations

import numpy as np

AE_TARGET = 110                 # target mean luma (8-bit, gamma domain; ~18 % gray is 118)
E_MIN, E_MAX = 8, 65535
E_ONE = 256


def ae_mean(hist):
    n = sum(hist)
    if n == 0:
        return None
    s = sum(h * (4 * i + 2) for i, h in enumerate(hist))
    return (2 * s + n) // (2 * n)


def ae_update(hist, e, target=AE_TARGET):
    m = ae_mean(hist)
    if m is None:
        return e
    m = max(m, 1)
    et = e * target * target // (m * m)
    et = max(e // 4, min(4 * e, et))
    e = e + ((et - e) >> 1)
    return max(E_MIN, min(E_MAX, e))


def sensor(s, e, bl, sat=4095):
    """RAW frame from scene signal s (int64, RAW units above black at E = 1.0) at exposure e (Q8)."""
    s = np.asarray(s, dtype=np.int64)
    assert s.min() >= 0
    return (bl + np.minimum(sat - bl, (s * int(e) + 128) >> 8)).astype(np.int64)
