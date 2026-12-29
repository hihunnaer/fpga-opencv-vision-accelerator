"""Regression for the v2.0 adversarial-review findings (bug log V7, V8). Each case is a small hand-built graph:
compile_graph -> tiled executor (VitMachine) -> compare with golden int_ref.run_graph.

V7: an elementwise broadcast the hardware cannot address (src2 modes 1/2 read "word = row, lane 0" or
    "word = channel group") must be refused with CompileError, not compiled to wrong values.
    A legal per-row broadcast (MEAN over channels -> MUL, the LayerNorm pattern) must still compile and match.
V8: SOFTMAX with segment length 72..120 (seg_len field is 6 bits) must be exact.
usage: python tb/vit_compile_review.py      (exit 1 on any failure)
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import numpy as np  # noqa: E402

from compiler.build_vit import read_view  # noqa: E402
from compiler.emit import CompileError  # noqa: E402
from compiler.tflite_graph import quantize_multiplier  # noqa: E402
from compiler.vit_compile import VitMachine, compile_graph  # noqa: E402
from golden import int_ref as R  # noqa: E402

rng = np.random.default_rng(0)
fails = []


def T(shape, data=None):
    return dict(shape=tuple(shape), data=data)


def conv_op(Co, out_hw, stride):
    w = rng.integers(-127, 128, (Co, stride, stride, 1))
    return dict(idx=0, op="CONV_2D", x=0, out=1, out_shape=(1, out_hw, out_hw, Co), w=w,
                bias=np.zeros(Co, np.int64), M=np.full(Co, 1 << 30), shift=np.full(Co, -10), zp_in=-128,
                zp_out=0, act_min=-128, act_max=127, stride=(stride, stride))


def run_exact(name, G):
    out = G["output"]
    P = compile_graph(G)
    hw = G["input_hw"]
    bad = 0
    for _ in range(4):
        img = rng.integers(0, 256, hw)
        _, env = R.run_graph(G, img, return_env=True)
        m = VitMachine(P)
        m.load_image(img)
        m.run()
        got = read_view(m, P, P.views[out]).reshape(env[out].shape)
        bad += int(np.count_nonzero(got != env[out]))
    print(f"{name}: {bad} mismatching elements")
    if bad:
        fails.append(name)


def expect_refused(name, G):
    try:
        compile_graph(G)
    except CompileError as e:
        print(f"{name}: refused ({e})")
        return
    print(f"{name}: COMPILED (should have been refused)")
    fails.append(name)


MUL = dict(M=1 << 30, shift=-6, zp_out=0, act_min=-128, act_max=127)

# V7a: constant [1,1,4,1] broadcast along axis 2 of a [1,4,4,4] view (size == rows, but not per-row)
tens = {0: T((1, 8, 8, 1)), 1: T((1, 2, 2, 16)), 2: T((1, 4, 16)), 3: T((1, 4, 4, 4)),
        4: T((1, 1, 4, 1), rng.integers(-100, 100, (1, 1, 4, 1)).astype(np.int8)), 5: T((1, 4, 4, 4))}
ops = [conv_op(16, 2, 4), dict(idx=1, op="RESHAPE", x=1, out=2, out_shape=(1, 4, 16)),
       dict(idx=2, op="RESHAPE", x=2, out=3, out_shape=(1, 4, 4, 4)),
       dict(idx=3, op="MUL", a=3, b=4, out=5, out_shape=(1, 4, 4, 4), off1=0, off2=-3, **MUL)]
expect_refused("V7a const axis-2 broadcast", dict(tensors=tens, ops=ops, input=0, output=5, input_hw=(8, 8)))


# V7b: MEAN over tokens -> [1,16,1] used as a per-row operand (values packed 8 per word, not one per word)
def mean_mul(axis):
    rshape = (1, 1, 16) if axis == 1 else (1, 16, 1)
    tens = {0: T((1, 16, 16, 1)), 1: T((1, 4, 4, 16)), 2: T((1, 16, 16)), 3: T(rshape), 4: T((1, 16, 1)),
            5: T((1, 16, 16))}
    ops = [conv_op(16, 4, 4), dict(idx=1, op="RESHAPE", x=1, out=2, out_shape=(1, 16, 16)),
           dict(idx=2, op="MEAN", x=2, out=3, out_shape=rshape, axes=[axis], keep_dims=True, zp_in=0, zp_out=0,
                M=1 << 30, shift=0),
           dict(idx=3, op="RESHAPE", x=3, out=4, out_shape=(1, 16, 1)),
           dict(idx=4, op="MUL", a=2, b=4, out=5, out_shape=(1, 16, 16), off1=0, off2=0, **MUL)]
    return dict(tensors=tens, ops=ops, input=0, output=5, input_hw=(16, 16))


expect_refused("V7b token-mean as row operand", mean_mul(1))
# legal per-row broadcast (LayerNorm pattern: MEAN over channels, then MUL) still compiles and is exact
run_exact("V7c channel-mean row broadcast", mean_mul(2))


# V8: SOFTMAX over 64..120 channels (seg_len field is 6 bits; 64 and >= 72 were the broken cases)
def smax(Co):
    tens = {0: T((1, 8, 8, 1)), 1: T((1, 2, 2, Co)), 2: T((1, 4, Co)), 3: T((1, 4, Co))}
    Mi, li = quantize_multiplier(0.05 * (1 << 26))
    ops = [conv_op(Co, 2, 4), dict(idx=1, op="RESHAPE", x=1, out=2, out_shape=(1, 4, Co)),
           dict(idx=2, op="SOFTMAX", x=2, out=3, out_shape=(1, 4, Co), in_mult=Mi, in_lshift=li,
                diff_min=-int(np.floor(31 * (1 << 26) / (1 << li))))]
    return dict(tensors=tens, ops=ops, input=0, output=3, input_hw=(8, 8))


for L in (56, 64, 72, 80, 120):
    run_exact(f"V8 softmax L={L}", smax(L))

print("VIT_COMPILE_REVIEW", "FAIL " + ", ".join(fails) if fails else "PASS")
sys.exit(1 if fails else 0)
