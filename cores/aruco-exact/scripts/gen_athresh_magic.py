#!/usr/bin/env python3
"""Reciprocal-multiply constants for ae_athresh (mean = round(S / A), A = k*k).

For every odd k in 3..MAX_K this finds (add, mul, shift) with add = (A-1)//2 and the
smallest shift such that

    ((S + add) * mul) >> shift == (S + (A-1)//2) // A     for EVERY S in 0 .. 255*A

(exhaustive check, not a bound argument), then emits the ROM as a Verilog function into
rtl/ae_athresh.v between the markers
    // BEGIN GENERATED MAGIC (scripts/gen_athresh_magic.py)
    // END GENERATED MAGIC
Usage:
    python3 scripts/gen_athresh_magic.py            # verify + rewrite the region in place
    python3 scripts/gen_athresh_magic.py --check    # verify + fail if the RTL is out of date
"""
import argparse
import os
import sys

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RTL = os.path.join(ROOT, "rtl", "ae_athresh.v")
BEGIN = "// BEGIN GENERATED MAGIC (scripts/gen_athresh_magic.py)"
END = "// END GENERATED MAGIC"


def exact(A, add, mul, sh):
    S = np.arange(0, 255 * A + 1, dtype=np.int64)
    ref = (S + (A - 1) // 2) // A
    got = ((S + add) * mul) >> sh
    return bool(np.array_equal(ref, got))


def find(k):
    A = k * k
    add = (A - 1) // 2
    for sh in range(0, 48):
        mul = -(-(1 << sh) // A)  # ceil(2^sh / A)
        if exact(A, add, mul, sh):
            return add, mul, sh
    raise RuntimeError("no constant for k=%d" % k)


def table(max_k):
    return {k: find(k) for k in range(3, max_k + 1, 2)}


def emit(tab):
    shmin = min(v[2] for v in tab.values())
    shmax = max(v[2] for v in tab.values())
    addw = max(v[0] for v in tab.values()).bit_length()
    mulw = max(v[1] for v in tab.values()).bit_length()
    shw = max(1, (shmax - shmin).bit_length())
    tw = addw + mulw + shw
    lines = [BEGIN,
             "  // ((S + add) * mul) >> sh == (S + (k*k-1)/2) div (k*k), exhaustively checked",
             "  // for all S in 0..255*k*k. ROM holds {add, mul, sh - MG_SHMIN}. Do not edit by hand.",
             "  localparam MG_ADDW  = %d;" % addw,
             "  localparam MG_MULW  = %d;" % mulw,
             "  localparam MG_SHW   = %d;" % shw,
             "  localparam MG_SHMIN = %d;" % shmin,
             "  localparam MG_SHMAX = %d;" % shmax,
             "  function [%d:0] magic_rom;" % (tw - 1),
             "    input [4:0] k;",
             "    begin",
             "      case (k)"]
    for k, (add, mul, sh) in sorted(tab.items()):
        lines.append("        5'd%-2d: magic_rom = {%d'd%d, %d'd%d, %d'd%d};  // A=%d sh=%d"
                     % (k, addw, add, mulw, mul, shw, sh - shmin, k * k, sh))
    lines += ["        default: magic_rom = {%d{1'b0}};" % tw,
              "      endcase",
              "    end",
              "  endfunction",
              "  " + END]
    return "\n".join(lines)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--max-k", type=int, default=23)
    args = ap.parse_args()

    tab = table(args.max_k)
    # independent re-verification of the selected constants + the known-good examples
    for k, (add, mul, sh) in tab.items():
        assert exact(k * k, add, mul, sh), k
    # RTL datapath emulation: product kept mod 2^(SHMAX+8), bits [SHMIN..] registered,
    # 8-bit window at (sh - SHMIN) extracted -> must still equal the exact rounded mean
    shmin = min(v[2] for v in tab.values())
    prw = max(v[2] for v in tab.values()) + 8
    for k, (add, mul, sh) in tab.items():
        A = k * k
        S = np.arange(0, 255 * A + 1, dtype=np.int64)
        kept = (((S + add) * mul) & ((1 << prw) - 1)) >> shmin
        assert np.array_equal((kept >> (sh - shmin)) & 0xFF, (S + (A - 1) // 2) // A), k
    for A, c in ((9, (4, 1821, 14)), (169, (84, 49637, 23)), (529, (264, 31715, 24))):
        assert exact(A, *c), A
    # the common 16-bit form ((S+d)*m)>>16 is not exact for every k -> document it
    bad16 = [k for k in tab if not exact(k * k, (k * k - 1) // 2, -(-(1 << 16) // (k * k)), 16)]
    for k, (add, mul, sh) in sorted(tab.items()):
        print("k=%2d A=%3d add=%3d mul=%6d sh=%2d  (S+add)*mul < 2^%d"
              % (k, k * k, add, mul, sh, ((255 * k * k + add) * mul).bit_length()))
    print("16-bit form ((S+d)*ceil(2^16/A))>>16 fails for k =", bad16)
    print("all %d windows verified exhaustively (exact formula and RTL 8-bit slice datapath)" % len(tab))

    text = open(RTL).read()
    i, j = text.find(BEGIN), text.find(END)
    if i < 0 or j < 0:
        sys.exit("markers not found in " + RTL)
    # region starts at the line containing BEGIN (keep its indentation prefix)
    ls = text.rfind("\n", 0, i) + 1
    new = text[:ls] + "  " + emit(tab).lstrip() + text[j + len(END):]
    if args.check:
        if new != text:
            sys.exit("rtl/ae_athresh.v magic ROM is out of date: run scripts/gen_athresh_magic.py")
        print("rtl/ae_athresh.v magic ROM up to date")
    elif new != text:
        open(RTL, "w").write(new)
        print("rewrote magic ROM in", RTL)


if __name__ == "__main__":
    main()
