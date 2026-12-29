"""Cycle-level mirror of rtl/sequencer.sv (Variant A and Variant B arrays).

Variant B (systolic array, rtl/mac_array_b.sv) only changes ARRAY_LAT (4 -> 16) and hence
WRITE_LAT (17 -> 29); P_PRO / KT_MIN are unchanged because every PE of B sees the weight-load /
swap / activation event stream of Variant A time-shifted by r+c cycles. Select with
layer_cycles(d, variant="B") (default "A"); compiler/emit.py passes env NPU_VARIANT.

Walks the same loop nest as the sequencer FSM with the same per-state durations:

  layer  : S_LF0..S_LF3 (F_FETCH cycles), then per block (nt, chunk):
  block  : S_PRO  P_PRO cycles (tile-0 weight rows + 8 PSRAM entries)          -> wload_stall
           S_TILE for kt < KT-1: max(Mc, KT_MIN) cycles; Mc issue cycles       -> mac_active
                                  the rest are bubbles                         -> wload_stall
           S_TILE for kt = KT-1: Mc issue cycles (fused PPU drain)             -> mac_active, ppu
           S_TAIL until the write of the block's last pixel:
                  WRITE_LAT cycles after the last issue
  POOL   : S_POOL 4 issue cycles per output word, S_PTAIL POOL_LAT cycles       -> pool
  empty layers (Ho or Wo <= 0, Cin/Cout = 0): fetch only.

Timing closure: npu_top registers every sequencer output once more (issue stage I), so D_ISSUE is
3 (was 2), WRITE_LAT 17 / 29 (was 16 / 28) and POOL_LAT 4 (was 2;
the pool path also registers the ASRAM read data before the max compare); F_FETCH, P_PRO and KT_MIN are
unchanged because loads, swaps and activations are all delayed by the same cycle.

COLS sweep (output-channel lanes 4 / 8 / 16, env NPU_COLS, rtl -DNPU_COLS): the loop nest has
NT = ceil(Cout / COLS) N-tiles; Variant B's ARRAY_LAT = 8 + COLS (east hops + de-skew span COLS
columns), so WRITE_LAT = 25 / 29 / 37; Variant A's adder tree is per column (ARRAY_LAT 4 for every
COLS). P_PRO stays 8 (COLS 16 reads two PSRAM banks per cycle), KT_MIN stays 8 (8 weight rows),
and output writes never stall (COLS 4: byte-enable half-word writes; COLS 16: even/odd ASRAM
sub-banks take the word pair in one cycle).

v1.4: DW = CONV loop nest with KT = 9 (input group fixed to nt); PW (1x1) = CONV in 1x1 mode
(KT = CGi, same as packed conv1); ADD = prologue 16 + 2 reads per output word + ADD_LAT 17.

PERF_LAYER[l] == layer_cycles(d_l)['total'] exactly (verified by the Verilator harness and
the one-shot tests).
"""
from __future__ import annotations

import os

LAT = {
    "F_FETCH": 4,       # DESC read, latch, decode, W*CGi
    "P_PRO": 8,         # block prologue (8 weight rows of tile 0, 8 PSRAM entries, swap)
    "KT_MIN": 8,        # min cycles per non-last K-tile (8-row shadow weight load)
    "D_ISSUE": 3,       # issue -> array input (issue register + ASRAM read + act register)
    "ARRAY_LAT": 4,     # array input -> psum (product reg + 3 adder-tree levels)
    "ACC_LAT": 2,       # psum -> ACC write / PPU input (ACC read + sum register)
    "PPU_LAT": 8,       # PPU pipeline
    "WRITE_LAT": 17,    # issue -> dst write = D_ISSUE + ARRAY_LAT + ACC_LAT + PPU_LAT
    "POOL_ISSUE": 4,    # reads per pooled output word
    "POOL_LAT": 4,      # last pool read issue -> write: issue reg, ASRAM read, read-data reg, max reg
    "CHUNK": 1024,      # ACC depth (output pixels per chunk)
    "ADD_PRO": 16,      # v1.4 ADD prologue: 16 PSRAM entries (8 PPU lanes + 2 input parameter sets)
    "ADD_ISSUE": 2,     # reads per ADD output word (input1 word, input2 word)
    "ADD_LAT": 17,      # last ADD read issue -> write: issue reg, ASRAM, read-data reg, add unit 6, PPU 8
}
assert LAT["WRITE_LAT"] == LAT["D_ISSUE"] + LAT["ARRAY_LAT"] + LAT["ACC_LAT"] + LAT["PPU_LAT"]

# Variant B: weight-stationary systolic array, ARRAY_LAT = 16
#   (row skew r + east hops c + product reg + 8 psum rows + de-skew 7-c = 16 for every PE)
LAT_B = dict(LAT, ARRAY_LAT=16)
LAT_B["WRITE_LAT"] = LAT_B["D_ISSUE"] + LAT_B["ARRAY_LAT"] + LAT_B["ACC_LAT"] + LAT_B["PPU_LAT"]
assert LAT_B["WRITE_LAT"] == 29

VARIANTS = {"A": LAT, "B": LAT_B}


def default_cols() -> int:
    return int(os.environ.get("NPU_COLS", "8"))


def lat_for(variant: str = "A", cols: int = 8) -> dict:
    v = (variant or "A").upper()
    if v not in VARIANTS:
        raise ValueError(f"unknown array variant {variant!r} (expected A or B)")
    if cols not in (4, 8, 16):
        raise ValueError(f"unknown COLS {cols!r} (expected 4, 8 or 16)")
    t = dict(VARIANTS[v])
    if v == "B":
        t["ARRAY_LAT"] = 8 + cols
    t["WRITE_LAT"] = t["D_ISSUE"] + t["ARRAY_LAT"] + t["ACC_LAT"] + t["PPU_LAT"]
    return t


def _cg(c: int) -> int:
    return (int(c) + 7) // 8


def _geom(d: dict):
    op = d["op"]
    H, W = int(d["H"]), int(d["W"])
    if op == "FC":
        return 1, 1, 1, 1
    if op == "POOL":
        return H, W, H // 2, W // 2
    if op == "ADD":
        return H, W, H, W
    if int(d.get("pad", 0)):
        return H, W, H, W
    return H, W, H - 2, W - 2


def layer_cycles(d: dict, variant: str = "A", cols: int | None = None) -> dict:
    cols = default_cols() if cols is None else int(cols)
    LAT = lat_for(variant, cols)  # noqa: N806  (shadows the module-level Variant A table on purpose)
    op = d["op"]
    cin, cout = int(d["Cin"]), int(d.get("Cout", d["Cin"]))
    H, W, Ho, Wo = _geom(d)
    r = dict(total=LAT["F_FETCH"], mac_active=0, wload_stall=0, ppu=0, pool=0)

    if op == "POOL":
        if H < 2 or W < 2 or cin == 0:
            return r
        n_words = Ho * Wo * _cg(cin)
        cyc = 0
        for _ in range(n_words):            # S_POOL
            cyc += LAT["POOL_ISSUE"]
        cyc += LAT["POOL_LAT"]              # S_PTAIL
        r["total"] += cyc
        r["pool"] = cyc
        return r

    if op == "ADD":
        # S_PRO (16 PSRAM reads), S_ADD (2 reads per word), S_PTAIL (ADD_LAT)
        if H == 0 or W == 0 or cin == 0:
            return r
        n_words = H * W * _cg(cin)
        r["total"] += LAT["ADD_PRO"] + LAT["ADD_ISSUE"] * n_words + LAT["ADD_LAT"]
        r["wload_stall"] += LAT["ADD_PRO"]
        return r

    if op not in ("CONV", "FC", "DW"):
        raise ValueError(op)
    if cin == 0 or cout == 0 or Ho <= 0 or Wo <= 0:
        return r

    CGi = _cg(cin)
    # packed taps (conv1, Cin = 1 -> 9 lanes, descriptor bit 10): 1x1 layer, KT = CGi = 2
    # depthwise (v1.4): 9 diagonal K-tiles of the single input group cg = nt
    # v2.2: DW kernel k = 3 or 5 (KT = k*k diagonal tiles)
    KT = int(d.get("k", 3)) ** 2 if op == "DW" else (CGi if (op == "FC" or int(d.get("packed", 0))) else 9 * CGi)
    NT = (cout + cols - 1) // cols                     # N-tiles of COLS output channels
    M = Ho * Wo
    chunks = [min(LAT["CHUNK"], M - m0) for m0 in range(0, M, LAT["CHUNK"])]

    for _nt in range(NT):
        for Mc in chunks:
            r["total"] += LAT["P_PRO"]                     # S_PRO
            r["wload_stall"] += LAT["P_PRO"]
            for kt in range(KT):                           # S_TILE
                if kt < KT - 1:
                    t = max(Mc, LAT["KT_MIN"])
                    r["total"] += t
                    r["mac_active"] += Mc
                    r["wload_stall"] += t - Mc
                else:
                    r["total"] += Mc
                    r["mac_active"] += Mc
                    r["ppu"] += Mc
            r["total"] += LAT["WRITE_LAT"]                 # S_TAIL
    return r


def program_cycles(layers: list, variant: str = "A", cols: int | None = None) -> list:
    return [layer_cycles(d, variant, cols) for d in layers]


if __name__ == "__main__":
    import json
    import sys
    meta = json.load(open(sys.argv[1]))
    var = sys.argv[2] if len(sys.argv) > 2 else "A"
    tot = 0
    for i, d in enumerate(meta["layers"]):
        c = layer_cycles(d, var)
        tot += c["total"]
        print(i, d["op"], d["H"], d["W"], d["Cin"], d.get("Cout"), c)
    print("total", tot)
