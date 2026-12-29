"""Large-shape one-shot tests (RTL-side coverage of the multi-chunk path: > 1024 output
pixels, exactly 1024, 1025; large POOL). Same directory format as tb/gen_oneshot.py.
usage: python tb/verilator/gen_big_oneshot.py OUTDIR [SEED]"""
import json
import os
import sys

import numpy as np

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tb"))
from compiler.emit import compile_layers, tensor_to_words, write_hex, write_program_dir  # noqa: E402
from golden import int_ref  # noqa: E402
from gen_oneshot import rand_params  # noqa: E402

#        op      H   W  Cin Cout pad
SHAPES = [("CONV", 40, 40, 1, 8, 1),     # 1600 px -> chunks 1024 + 576
          ("CONV", 34, 34, 2, 8, 0),     # 32x32 = 1024 px exactly (chunk end == last pixel)
          ("CONV", 45, 45, 1, 5, 1),     # 2025 px -> 1024 + 1001
          ("CONV", 33, 33, 1, 3, 1),     # 1089 px
          ("CONV", 41, 25, 1, 16, 0),    # 39x23 = 897 px, NT = 2 (single chunk, 2 N-tiles)
          ("CONV", 32, 33, 1, 1, 1),     # 1056 px, Cout 1
          ("CONV", 37, 28, 1, 2, 1),     # 1036 px -> 1024 + 12 (short last chunk, KT_MIN bubbles)
          ("POOL", 44, 44, 8, 8, 0),
          ("POOL", 45, 44, 1, 1, 0)]


def main():
    out = sys.argv[1]
    seed = int(sys.argv[2]) if len(sys.argv) > 2 else 5
    rng = np.random.default_rng(seed)
    for k, (op, H, W, Cin, Cout, pad) in enumerate(SHAPES):
        a = rng.integers(0, 256, (H, W, Cin))
        bank = k % 2
        zp = int(rng.integers(-128, 128))
        relu = k % 2
        act_min = zp if relu else -128
        if op == "CONV":
            w = rng.integers(-127, 128, (Cout, 3, 3, Cin))
            bias, M, rs = rand_params(rng, Cout)
            L = dict(op="CONV", H=H, W=W, Cin=Cin, Cout=Cout, pad=pad, w=w, bias=bias, M=M, rs=rs,
                     zp_out=zp, act_min=act_min, relu=relu)
            exp_t = int_ref.to_u8(int_ref.conv3x3(a, w, bias, M, rs, pad, zp, act_min, 0))
        else:
            L = dict(op="POOL", H=H, W=W, Cin=Cin, Cout=Cin)
            exp_t = int_ref.maxpool2(a)
        P = compile_layers([L], H0=H, W0=W, input_bank="A" if bank == 0 else "B", result_last=False,
                          pack_taps=False)
        d = os.path.join(out, f"test_{k:04d}")
        os.makedirs(d, exist_ok=True)
        meta_layers = write_program_dir(P, d)
        words, mask = tensor_to_words(a)
        w8 = words.reshape(-1, 8).astype(np.int64)
        w8 = np.where(mask.reshape(-1, 8) != 0, w8, rng.integers(0, 256, w8.shape))
        src = [int(sum(int(v) << (8 * i) for i, v in enumerate(row))) for row in w8]
        assert len(src) <= 2048
        write_hex(os.path.join(d, "src.hex"), src, 16)
        eb, em = tensor_to_words(exp_t)
        assert len(eb) // 8 <= 2048
        eb.tofile(os.path.join(d, "dst_expected.bin"))
        em.tofile(os.path.join(d, "dst_mask.bin"))
        meta = dict(src_bank=bank, dst_bank=1 - bank, num_layers=1, src_words=len(src), dst_words=len(eb) // 8,
                    shape=dict(H=H, W=W, Cin=Cin, Cout=Cout, pad=pad), op=op, layers=meta_layers)
        json.dump(meta, open(os.path.join(d, "meta.json"), "w"), indent=1)
    print(f"generated {len(SHAPES)} large one-shot tests in {out}")


if __name__ == "__main__":
    main()
