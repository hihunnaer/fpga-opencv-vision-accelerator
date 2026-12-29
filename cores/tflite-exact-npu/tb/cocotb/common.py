"""Shared helpers for the cocotb unit tests (cocotb 2.x, Icarus)."""
import os
import sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from golden import int_ref  # noqa: E402,F401  (reference model: the single source of truth)


def pack(vals, width):
    """Pack a list of (signed) ints into one unsigned int, element 0 in the LSBs."""
    r = 0
    m = (1 << width) - 1
    for i, v in enumerate(vals):
        r |= (int(v) & m) << (i * width)
    return r


def unpack(word, n, width, signed=True):
    out = []
    m = (1 << width) - 1
    for i in range(n):
        v = (int(word) >> (i * width)) & m
        if signed and v >> (width - 1):
            v -= 1 << width
        out.append(v)
    return out


KT_MIN = 8

# array variant under test (env NPU_VARIANT, set by mk/rtl.mk VARIANT=A|B): A = broadcast
# array (latency 4), B = systolic array (latency 16)
VARIANT = os.environ.get("NPU_VARIANT", "A").upper()
ARRAY_LAT = 16 if VARIANT == "B" else 4


def build_schedule(tiles, acts_per_tile, side_per_tile=None):
    """Per-cycle stimulus at array-input timing, identical to the sequencer's schedule:
      prologue: tile-0 rows at cycles 0..7, swap at cycle 8, tile 0 starts at 9;
      tile k occupies T_k = max(n_k, KT_MIN) cycles (last tile: n_k), activations first;
      swap for tile k+1 in the last cycle of tile k (same cycle as its last activation when
      n_k >= KT_MIN); rows of tile k+1 at cycles S_k-1 .. S_k+6 (row 0 shares the clock edge
      with the swap of tile k).
    Returns a list of dicts {act, wl, swap, side}."""
    nt = len(tiles)
    S = [9]
    T = []
    for k in range(nt):
        n = len(acts_per_tile[k])
        T.append(n if k == nt - 1 else max(n, KT_MIN))
        S.append(S[k] + T[k])
    total = S[-1] + 1
    cyc = [dict(act=None, wl=None, swap=False, side=None) for _ in range(total)]
    for r in range(8):
        cyc[r]["wl"] = (r, [int(x) for x in tiles[0][r]])
    cyc[8]["swap"] = True
    for k in range(nt):
        for j, a in enumerate(acts_per_tile[k]):
            cyc[S[k] + j]["act"] = [int(x) for x in a]
            if side_per_tile is not None:
                cyc[S[k] + j]["side"] = side_per_tile[k][j]
        if k + 1 < nt:
            cyc[S[k] + T[k] - 1]["swap"] = True
            for r in range(8):
                c = cyc[S[k] - 1 + r]
                assert c["wl"] is None
                c["wl"] = (r, [int(x) for x in tiles[k + 1][r]])
    return cyc
