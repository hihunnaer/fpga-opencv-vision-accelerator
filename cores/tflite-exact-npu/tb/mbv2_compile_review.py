"""Regression for the v2.1 adversarial review (bug log M4-M5): synthetic MobileNetV2-style graphs ->
compile_mbv2 -> tiled executor (eager and lazy DMA) vs golden int_ref.run_graph, on every tensor.

* R1: a 3x3 CONV whose weights need several WSRAM chunks must be refused (CompileError), not miscompiled.
* shapes the shipped models do not exercise must be exact: odd sizes with stride 2 (SAME pads 1 / 1),
  VALID padding, multi-band layers, Cin not a multiple of 8, a chunked 1x1 layer.
* R3: the cycle model refuses DRAM latency 0.
usage: python tb/mbv2_compile_review.py      (exit 1 on any failure; prints MBV2_COMPILE_REVIEW PASS)
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import numpy as np  # noqa: E402

from compiler.emit import CompileError  # noqa: E402
from compiler.mbv2_compile import Machine21, compile_mbv2, program_timing  # noqa: E402
from golden import int_ref as R  # noqa: E402

rng = np.random.default_rng(1)
fails = []


def mk(H, W, C0, layers, ncls=4):
    """layers: list of (kind, Cout, stride, padding), kind in CONV3 / DW / PW; then MEAN + FC."""
    T, ops, tid = {}, [], [0]

    def newt(shape, data=None):
        i = tid[0]
        tid[0] += 1
        T[i] = dict(shape=list(shape), data=data)
        return i
    x = tin = newt((1, H, W, C0))
    h, w, c = H, W, C0
    for k, Co, s, pad in layers:
        if k == "DW":
            Co = c
        kk = 1 if k == "PW" else 3
        ho, wo = ((h + s - 1) // s, (w + s - 1) // s) if pad == "SAME" else ((h - kk) // s + 1, (w - kk) // s + 1)
        if k == "DW":
            wt, op = rng.integers(-127, 128, (Co, 3, 3)), "DEPTHWISE_CONV_2D"
        else:
            wt, op = rng.integers(-127, 128, (Co, kk, kk, c)), "CONV_2D"
        o = newt((1, ho, wo, Co))
        ops.append(dict(op=op, idx=len(ops), act_max=127, x=x, stride=(s, s), w=wt, padding=pad, zp_in=-128,
                        bias=rng.integers(-1000, 1000, Co), M=rng.integers(1 << 29, 1 << 30, Co),
                        shift=np.full(Co, -12 if k != "DW" else -8), zp_out=int(rng.integers(-20, 20)),
                        act_min=-128, out=o, out_shape=(1, ho, wo, Co)))
        x, h, w, c = o, ho, wo, Co
    o = newt((1, 1, 1, c))
    ops.append(dict(op="MEAN", idx=len(ops), x=x, axes=[1, 2], keep_dims=True, M=1 << 30, shift=0, zp_in=-128,
                    zp_out=0, out=o, out_shape=(1, 1, 1, c)))
    x = o
    o = newt((1, ncls))
    ops.append(dict(op="FULLY_CONNECTED", idx=len(ops), act_max=127, x=x, w=rng.integers(-127, 128, (ncls, c)),
                    bias=rng.integers(-100, 100, ncls), M=rng.integers(1 << 29, 1 << 30, ncls),
                    shift=np.full(ncls, -10), zp_in=0, zp_out=0, act_min=-128, out=o, out_shape=(1, ncls)))
    return dict(tensors=T, input=tin, output=o, ops=ops)


def exact(name, H, W, C0, layers, n=2):
    G = mk(H, W, C0, layers)
    P = compile_mbv2(G)
    bad = 0
    for _ in range(n):
        img = rng.integers(0, 256, (H, W, C0))
        ref, env = R.run_graph(G, img, return_env=True)
        for lazy in (False, True):
            m = Machine21(P, lazy=lazy)
            m.load_input(img)
            bad += int(np.count_nonzero(np.asarray(m.run()) != ref))
            for t in P.tensors:
                if t in env:
                    v = m.tensor_u8(t).astype(np.int64) - 128
                    bad += int(np.count_nonzero(v != env[t].reshape(v.shape)))
    print(f"{name}: {len(P.descs)} descriptors, {bad} mismatches")
    if bad:
        fails.append(name)
    return P


def refused(name, H, W, C0, layers):
    try:
        compile_mbv2(mk(H, W, C0, layers))
    except CompileError as e:
        print(f"{name}: refused ({e})")
        return
    print(f"{name}: COMPILED (should have been refused)")
    fails.append(name)


refused("R1 chunked 3x3 CONV", 8, 8, 3, [("CONV3", 64, 1, "SAME"), ("CONV3", 64, 1, "SAME")])
exact("stride-2 VALID, odd input", 9, 9, 3, [("CONV3", 16, 2, "VALID"), ("DW", 0, 2, "VALID")])
exact("stride-2 SAME, odd input", 11, 13, 3, [("CONV3", 16, 2, "SAME"), ("DW", 0, 2, "SAME"), ("PW", 12, 1, "VALID")])
exact("stride-2 SAME, even input", 12, 10, 3, [("CONV3", 16, 2, "SAME"), ("DW", 0, 2, "SAME"), ("PW", 20, 1, "VALID")])
exact("multi-band, odd, stride 1 and 2", 63, 61, 3, [("CONV3", 16, 2, "SAME"), ("DW", 0, 1, "SAME"), ("DW", 0, 2, "SAME"),
                                                       ("PW", 24, 1, "VALID"), ("DW", 0, 2, "VALID")], n=1)
P = exact("chunked 1x1 (8 -> 600 -> 40)", 66, 50, 8, [("CONV3", 24, 2, "SAME"), ("DW", 0, 2, "SAME"), ("PW", 600, 1, "VALID"),
                                                      ("PW", 40, 1, "VALID")], n=1)
exact("Cin not a multiple of 8", 10, 10, 5, [("CONV3", 13, 1, "SAME"), ("DW", 0, 2, "SAME"), ("PW", 11, 1, "VALID")])
try:
    program_timing(P, 0, 1)
    print("R3 latency 0: ACCEPTED (should have been refused)")
    fails.append("R3")
except ValueError as e:
    print(f"R3 latency 0: refused ({e})")
print("MBV2_COMPILE_REVIEW", "FAIL " + ", ".join(fails) if fails else "PASS")
sys.exit(1 if fails else 0)
