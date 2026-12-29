"""Integer reference model of the TFLite INT8 contract (docs/spec.md section 1).

Pure NumPy int64. Every layer function asserts its dtypes so NumPy-2 weak-scalar
promotion can never silently wrap uint8/int8 arithmetic. The model is driven only
by the tensors stored in a .tflite file (see `load_tflite`), never by Keras.
"""
from __future__ import annotations

import math
import numpy as np

I64 = np.int64
# v1.4 requantization rounding of the TF 2.22 BUILTIN_REF kernels, measured against REF on every
# intermediate tensor (golden/rounding_ablation.py): 0 = double (SRDHM + RDPOT), 1 = single.
DW_ROUND_MODE = 0
ADD_ROUND_MODE = 0


def _i64(x):
    a = np.asarray(x)
    assert a.dtype.kind in "iu", f"integer array expected, got {a.dtype}"
    return a.astype(I64)


# --------------------------------------------------------------------------- PPU
def quantize_multiplier(real: float):
    """TFLite QuantizeMultiplier: returns (M in [2^30, 2^31), sh) with real ~= M/2^31 * 2^sh."""
    if real == 0.0:
        return 0, 0
    q, sh = math.frexp(real)
    m = int(math.floor(q * (1 << 31) + 0.5))  # TfLiteRound = round half away from zero (q > 0)
    if m == (1 << 31):
        m //= 2
        sh += 1
    assert (1 << 30) <= m < (1 << 31)
    return m, sh


def rdpot(v, e):
    """RoundingDivideByPOT (gemmlowp), v int64 array, e >= 0 int64 array."""
    v = _i64(v)
    e = _i64(e)
    mask = (I64(1) << e) - 1
    rem = v & mask
    thr = (mask >> 1) + (v < 0).astype(I64)
    return (v >> e) + (rem > thr).astype(I64)


def srdhm(x, M):
    """SaturatingRoundingDoublingHighMul for x int32 range, M in [0, 2^31). No overflow case (M>0)."""
    p = _i64(x) * _i64(M)  # |x| < 2^32, M < 2^31 -> |p| < 2^63
    nudge = np.where(p >= 0, I64(1 << 30), I64(1 - (1 << 30)))
    t = p + nudge
    # truncating division toward zero by 2^31
    q = np.where(t >= 0, t >> 31, -((-t) >> 31))
    return q


def requant(x, M, rs, mode):
    """mode 0 = double rounding (CONV_2D), 1 = single rounding (FULLY_CONNECTED). Returns int64 y."""
    x = _i64(x)
    M = _i64(M)
    rs = _i64(rs)
    mode = _i64(mode)
    assert np.all(rs >= 0) and np.all(rs <= 31)
    assert np.all(np.abs(x) < (1 << 32))
    y_double = rdpot(srdhm(x, M), rs)
    p = x * M
    y_single = (p + (I64(1) << (30 + rs))) >> (31 + rs)
    return np.where(mode == 0, y_double, y_single)


def ppu(acc, bias, M, rs, mode, zp_out, act_min):
    """Full PPU: q = clamp(requant(acc+bias) + zp_out, act_min, 127) as int64 (int8 range)."""
    x = _i64(acc) + _i64(bias)
    y = requant(x, M, rs, mode)
    q = np.clip(y + _i64(zp_out), _i64(act_min), I64(127))
    return q


# ------------------------------------------------------------------------ layers
def conv3x3(a, w, bias, M, rs, pad, zp_out, act_min, mode=0, return_acc=False):
    """a: (H, W, Cin) uint8-domain activations (int, 0..255); w: (Cout, 3, 3, Cin) int8 OHWI.
    Returns q (Ho, Wo, Cout) int64 in int8 range."""
    a = _i64(a)
    w = _i64(w)
    assert a.ndim == 3 and w.ndim == 4 and w.shape[1:3] == (3, 3) and w.shape[3] == a.shape[2]
    assert a.min() >= 0 and a.max() <= 255 and np.abs(w).max() <= 127
    H, W, C = a.shape
    if pad:
        ap = np.zeros((H + 2, W + 2, C), I64)
        ap[1:-1, 1:-1] = a
    else:
        ap = a
    Ho, Wo = ap.shape[0] - 2, ap.shape[1] - 2
    assert Ho >= 1 and Wo >= 1
    acc = np.zeros((Ho, Wo, w.shape[0]), I64)
    for ky in range(3):
        for kx in range(3):
            acc += ap[ky:ky + Ho, kx:kx + Wo, :] @ w[:, ky, kx, :].T
    q = ppu(acc, _i64(bias)[None, None, :], _i64(M)[None, None, :], _i64(rs)[None, None, :],
            mode, zp_out, act_min)
    return (q, acc) if return_acc else q


def dwconv3x3(a, w, bias, M, rs, pad, zp_out, act_min, mode=0, return_acc=False):
    """DEPTHWISE_CONV_2D 3x3, depth_multiplier 1, stride 1. a: (H, W, C) uint8 domain;
    w: (C, 3, 3) int8 (TFLite [1, 3, 3, C] transposed). Per-channel requantization."""
    a = _i64(a)
    w = _i64(w)
    assert a.ndim == 3 and w.shape == (a.shape[2], 3, 3)
    assert a.min() >= 0 and a.max() <= 255 and np.abs(w).max() <= 127
    H, W, C = a.shape
    ap = np.zeros((H + 2, W + 2, C), I64) if pad else a
    if pad:
        ap[1:-1, 1:-1] = a
    Ho, Wo = ap.shape[0] - 2, ap.shape[1] - 2
    assert Ho >= 1 and Wo >= 1
    acc = np.zeros((Ho, Wo, C), I64)
    for ky in range(3):
        for kx in range(3):
            acc += ap[ky:ky + Ho, kx:kx + Wo, :] * w[None, None, :, ky, kx]
    q = ppu(acc, _i64(bias)[None, None, :], _i64(M)[None, None, :], _i64(rs)[None, None, :],
            mode, zp_out, act_min)
    return (q, acc) if return_acc else q


def conv1x1(a, w, bias, M, rs, zp_out, act_min, mode=0):
    """CONV_2D 1x1 (pointwise), stride 1. a: (H, W, Cin) uint8 domain; w: (Cout, Cin) int8."""
    a = _i64(a)
    w = _i64(w)
    assert a.ndim == 3 and w.ndim == 2 and w.shape[1] == a.shape[2]
    assert a.min() >= 0 and a.max() <= 255 and np.abs(w).max() <= 127
    acc = a @ w.T
    return ppu(acc, _i64(bias)[None, None, :], _i64(M)[None, None, :], _i64(rs)[None, None, :],
               mode, zp_out, act_min)


ADD_LEFT_SHIFT = 20


def add_scale(x, M, rs, mode):
    """MultiplyByQuantizedMultiplierSmallerThanOneExp (mode 0: SRDHM + RoundingDivideByPOT,
    mode 1: single rounding). No clamp: returns the s32 value."""
    return requant(x, M, rs, mode)


def add(a1, a2, P, mode=0, return_sum=False):
    """ADD (same shapes, no broadcast), TFLite reference int8 arithmetic. a1, a2: uint8 domain
    (a = q + 128); P: dict(off1, M1, rs1, off2, M2, rs2, Mo, rso, zp_out, act_min) with
    off = -zp_in. Returns q (int8 range, int64)."""
    a1 = _i64(a1)
    a2 = _i64(a2)
    assert a1.shape == a2.shape and a1.min() >= 0 and a1.max() <= 255 and a2.min() >= 0 and a2.max() <= 255
    v1 = (a1 - 128) + I64(P["off1"])
    v2 = (a2 - 128) + I64(P["off2"])
    s1 = add_scale(v1 << ADD_LEFT_SHIFT, P["M1"], P["rs1"], mode)
    s2 = add_scale(v2 << ADD_LEFT_SHIFT, P["M2"], P["rs2"], mode)
    raw = s1 + s2
    assert np.all(np.abs(raw) < (1 << 31))
    y = add_scale(raw, P["Mo"], P["rso"], mode)
    q = np.clip(y + I64(P["zp_out"]), I64(P["act_min"]), I64(127))
    return (q, raw) if return_sum else q


def maxpool2(a):
    a = _i64(a)
    H, W, C = a.shape
    Ho, Wo = H // 2, W // 2
    a = a[:2 * Ho, :2 * Wo]
    return a.reshape(Ho, 2, Wo, 2, C).max(axis=(1, 3))


def fc(a, w, bias, M, rs, zp_out, act_min, mode=1, return_acc=False):
    """a: (K,) uint8-domain; w: (N, K) int8."""
    a = _i64(a).reshape(-1)
    w = _i64(w)
    assert w.shape[1] == a.shape[0]
    acc = w @ a
    q = ppu(acc, bias, M, rs, mode, zp_out, act_min)
    return (q, acc) if return_acc else q


def to_u8(q):
    """int8 activation -> uint8 storage domain a = q + 128."""
    return _i64(q) + 128


# ---------------------------------------------------------------- .tflite driver
def load_tflite(path_or_bytes):
    """Parse a .tflite into a list of integer layer dicts (used by both int_ref and the compiler)."""
    from compiler.tflite_parser import parse_tflite  # single source of truth for parsing
    return parse_tflite(path_or_bytes)


def run_model(layers, img_u8, return_all=False):
    """Run the parsed integer model on one HxW uint8 image. Returns int8 logits (int64 array)
    and, optionally, the list of per-layer outputs in the int8 (q) domain (TFLite tensor values)."""
    img = _i64(img_u8)
    assert img.min() >= 0 and img.max() <= 255
    a = img.reshape(img.shape[0], img.shape[1], 1)  # q = pixel - 128 exactly -> a = pixel
    outs = []
    q = None
    env = {}       # tensor index -> uint8-domain value (v1.4: ADD reads an earlier tensor)
    for L in layers:
        if "in" in L and L["in"] in env:
            a = env[L["in"]]
        if L["op"] == "CONV":
            q = conv3x3(a, L["w"], L["bias"], L["M"], L["rs"], L["pad"], L["zp_out"], L["act_min"], 0)
            a = to_u8(q)
        elif L["op"] == "DW":
            q = dwconv3x3(a, L["w"], L["bias"], L["M"], L["rs"], L["pad"], L["zp_out"], L["act_min"],
                          DW_ROUND_MODE)
            a = to_u8(q)
        elif L["op"] == "PW":
            q = conv1x1(a, L["w"], L["bias"], L["M"], L["rs"], L["zp_out"], L["act_min"], 0)
            a = to_u8(q)
        elif L["op"] == "ADD":
            q = add(env[L["in1"]], env[L["in2"]], L["add"], ADD_ROUND_MODE)
            a = to_u8(q)
        elif L["op"] == "POOL":
            a = maxpool2(a)
            q = a - 128
        elif L["op"] == "FC":
            q = fc(a.reshape(-1), L["w"], L["bias"], L["M"], L["rs"], L["zp_out"], L["act_min"], 1)
            a = to_u8(q).reshape(1, 1, -1)  # FC -> FC chains: next FC input zero point is -128 (asserted by parser)
        else:
            raise ValueError(L["op"])
        if "out_tensor" in L:
            env[L["out_tensor"]] = a
        outs.append(q)
    return (q, outs) if return_all else q


def argmax_lowest(logits):
    return int(np.argmax(np.asarray(logits)))


# ============================================================ v2.0: graph ops (Net-ViT)
# All values are in the int8 (q) domain as int64 arrays. Rounding of MultiplyByQuantizedMultiplier per op class,
# measured against BUILTIN_REF (golden/vit_rounding.py): 0 = double (SRDHM + RDPOT), 1 = single.
VIT_ROUND = dict(CONV_2D=0, FULLY_CONNECTED=1,BATCH_MATMUL=0, MUL=0, MEAN=0, ADD=0, SUB=0,
                 DEPTHWISE_CONV_2D=0)   # v2.1 DW (SAME / stride 2): measured in golden/mbv2_rounding.py


def mbqm(x, M, shift, mode=0):
    """MultiplyByQuantizedMultiplier(x, M, shift) with TFLite's exponent convention (shift > 0 = left shift).
    mode 0: SRDHM(x * 2^left, M) then RoundingDivideByPOT(right); mode 1: single rounding (TFLITE_SINGLE_ROUNDING)."""
    x = _i64(x)
    M = _i64(M)
    shift = _i64(shift)
    if mode == 1:
        tot = 31 - shift
        return (x * M + (I64(1) << (tot - 1))) >> tot
    left = np.maximum(shift, 0)
    right = np.maximum(-shift, 0)
    xl = x * (I64(1) << left)
    assert np.all(np.abs(xl) < (1 << 31) + 1), "MultiplyByQuantizedMultiplier: int32 overflow after left shift"
    return rdpot(srdhm(xl, M), right)


def _clamp(y, lo, hi):
    return np.clip(_i64(y), I64(lo), I64(hi))


def _same_pad(x, kh, kw, sh, sw):
    """v2.1: TFLite SAME padding (pad_before = total // 2, the odd pixel after) with value 0 (= zero point after
    the input offset has been subtracted). x: (H, W, C)."""
    H, W = x.shape[:2]
    oh, ow = (H + sh - 1) // sh, (W + sw - 1) // sw
    th, tw = max((oh - 1) * sh + kh - H, 0), max((ow - 1) * sw + kw - W, 0)
    return np.pad(x, ((th // 2, th - th // 2), (tw // 2, tw - tw // 2), (0, 0)))


def g_conv2d(x, P, return_acc=False):
    """CONV_2D, VALID (v2.1: or SAME), any kernel and stride. x: (1, H, W, Cin) q-domain; P from
    compiler/tflite_graph.py."""
    x = _i64(x)[0] - I64(P["zp_in"])
    w = _i64(P["w"])                       # (Cout, kh, kw, Cin)
    Co, kh, kw, Ci = w.shape
    sh, sw = P["stride"]
    if P.get("padding", "VALID") == "SAME":
        x = _same_pad(x, kh, kw, sh, sw)
    H, W = x.shape[:2]
    Ho, Wo = (H - kh) // sh + 1, (W - kw) // sw + 1
    acc = np.zeros((Ho, Wo, Co), I64)
    for ky in range(kh):
        for kx in range(kw):
            acc += x[ky:ky + sh * (Ho - 1) + 1:sh, kx:kx + sw * (Wo - 1) + 1:sw, :] @ w[:, ky, kx, :].T
    acc = acc + _i64(P["bias"])
    y = mbqm(acc, P["M"], P["shift"], VIT_ROUND["CONV_2D"]) + I64(P["zp_out"])
    q = _clamp(y, P["act_min"], P["act_max"])[None]
    return (q, acc) if return_acc else q


def g_dwconv2d(x, P, return_acc=False):
    """v2.1 DEPTHWISE_CONV_2D, depth multiplier 1, any kernel / stride, SAME or VALID. P["w"]: (C, kh, kw)."""
    x = _i64(x)[0] - I64(P["zp_in"])
    w = _i64(P["w"])
    C, kh, kw = w.shape
    sh, sw = P["stride"]
    if P.get("padding", "VALID") == "SAME":
        x = _same_pad(x, kh, kw, sh, sw)
    H, W = x.shape[:2]
    Ho, Wo = (H - kh) // sh + 1, (W - kw) // sw + 1
    acc = np.zeros((Ho, Wo, C), I64)
    for ky in range(kh):
        for kx in range(kw):
            acc += x[ky:ky + sh * (Ho - 1) + 1:sh, kx:kx + sw * (Wo - 1) + 1:sw, :] * w[None, None, :, ky, kx]
    acc = acc + _i64(P["bias"])
    y = mbqm(acc, P["M"], P["shift"], VIT_ROUND["DEPTHWISE_CONV_2D"]) + I64(P["zp_out"])
    q = _clamp(y, P["act_min"], P["act_max"])[None]
    return (q, acc) if return_acc else q


def g_pad(x, P):
    return np.pad(_i64(x), [tuple(int(v) for v in p) for p in P["pads"]], constant_values=int(P["pad_value"]))


def g_fc(x, P, return_acc=False):
    """FULLY_CONNECTED over the last axis (per token when keep_num_dims), arbitrary input zero point."""
    x = _i64(x)
    xs = x.reshape(-1, P["w"].shape[1]) - I64(P["zp_in"])
    acc = xs @ _i64(P["w"]).T + _i64(P["bias"])
    y = mbqm(acc, P["M"], P["shift"], VIT_ROUND["FULLY_CONNECTED"]) + I64(P["zp_out"])
    q = _clamp(y, P["act_min"], P["act_max"])
    return (q, acc) if return_acc else q


def g_batch_matmul(a, b, P, return_acc=False):
    a = _i64(a) - I64(P["zp_a"])
    b = _i64(b) - I64(P["zp_b"])
    if P["adj_x"]:
        a = np.swapaxes(a, -1, -2)
    if P["adj_y"]:
        b = np.swapaxes(b, -1, -2)
    acc = a @ b
    y = mbqm(acc, P["M"], P["shift"], VIT_ROUND["BATCH_MATMUL"]) + I64(P["zp_out"])
    q = _clamp(y, P["act_min"], P["act_max"])
    return (q, acc) if return_acc else q


def g_addsub(a, b, P, sub=False):
    """ADD / SUB, TFLite reference int8 (left_shift 20, MultiplyByQuantizedMultiplierSmallerThanOneExp),
    numpy broadcasting like BroadcastAdd/SubSlow."""
    mode = VIT_ROUND["SUB" if sub else "ADD"]
    v1 = (_i64(a) + I64(P["off1"])) << ADD_LEFT_SHIFT
    v2 = (_i64(b) + I64(P["off2"])) << ADD_LEFT_SHIFT
    s1 = mbqm(v1, P["M1"], P["e1"], mode)
    s2 = mbqm(v2, P["M2"], P["e2"], mode)
    raw = s1 - s2 if sub else s1 + s2
    y = mbqm(raw, P["Mo"], P["eo"], mode) + I64(P["zp_out"])
    return _clamp(y, P["act_min"], P["act_max"])


def g_mul(a, b, P):
    prod = (_i64(a) + I64(P["off1"])) * (_i64(b) + I64(P["off2"]))
    y = mbqm(prod, P["M"], P["shift"], VIT_ROUND["MUL"]) + I64(P["zp_out"])
    return _clamp(y, P["act_min"], P["act_max"])


def mean_multiplier(M, shift, n):
    """reference_ops::QuantizedMeanOrSum: fold 1/n into the output multiplier."""
    s = 63 - (64 - int(n).bit_length()) if n > 0 else 0   # 63 - CountLeadingZeros(n)
    s = min(s, 32, 31 + int(shift))
    return int((int(M) << s) // int(n)), int(shift) - s


def g_mean(x, P):
    x = _i64(x)
    axes = tuple(P["axes"])
    n = int(np.prod([x.shape[a] for a in axes]))
    tot = x.sum(axis=axes, keepdims=P["keep_dims"]) - I64(P["zp_in"]) * I64(n)
    M, sh = mean_multiplier(P["M"], P["shift"], n)
    y = mbqm(tot, M, sh, VIT_ROUND["MEAN"]) + I64(P["zp_out"])
    return _clamp(y, -128, 127)


# ---- gemmlowp fixed point (SOFTMAX reference kernel)
_INT32_MAX = (1 << 31) - 1


def _sat32(v):
    return np.clip(_i64(v), -(1 << 31), _INT32_MAX)


def _fmul(a, b):
    """FixedPoint multiply = SaturatingRoundingDoublingHighMul (int32 raw)."""
    a, b = _i64(a), _i64(b)
    both_min = (a == -(1 << 31)) & (b == -(1 << 31))
    return np.where(both_min, I64(_INT32_MAX), srdhm(a, b))


def _mul_pot(x, e):
    """SaturatingRoundingMultiplyByPOT<e>."""
    x = _i64(x)
    if e >= 0:
        return _sat32(x << e)
    return rdpot(x, np.full_like(x, -e))


def exp_on_negative_values_q5(a):
    """gemmlowp::exp_on_negative_values for FixedPoint<int32, 5> input raw a <= 0; returns FixedPoint<int32,0> raw."""
    a = _i64(a)
    frac_bits, int_bits = 26, 5
    one_quarter = I64(1) << (frac_bits - 2)
    mask = one_quarter - 1
    amq = (a & mask) - one_quarter
    x = _mul_pot(amq, int_bits) + (I64(1) << 28)      # Rescale<0>, then x = a + 1/8
    x2 = _fmul(x, x)
    x3 = _fmul(x2, x)
    x4 = _fmul(x2, x2)
    x4_4 = _mul_pot(x4, -2)
    poly = _mul_pot(_fmul(x4_4 + x3, I64(715827883)) + x2, -1)
    c = I64(1895147668)
    result = c + _fmul(c, x + poly)
    rem = amq - a
    for e, mult in ((-2, 1672461947), (-1, 1302514674), (0, 790015084), (1, 290630308), (2, 39332535),
                    (3, 720401), (4, 242)):
        if int_bits > e:
            bit = (rem >> (frac_bits + e)) & 1
            result = np.where(bit != 0, _fmul(result, I64(mult)), result)
    return np.where(a == 0, I64(_INT32_MAX), result)


def one_over_one_plus_x_for_x_in_0_1(a):
    a = _i64(a)
    s = a + I64(_INT32_MAX)
    half_den = np.where(s >= 0, (s + 1) // 2, -((-s + 1) // 2))
    x = I64(1515870810) + _fmul(half_den, I64(-1010580540))
    one_f2 = I64(1) << 29
    for _ in range(3):
        hdx = _fmul(half_den, x)
        x = x + _mul_pot(_fmul(x, one_f2 - hdx), 2)
    return _mul_pot(x, 1)


def get_reciprocal(sum_q12):
    """tflite GetReciprocal(x, 12, &num_bits_over_unit)."""
    x = _i64(sum_q12)
    assert np.all(x > 0)
    clz = 32 - np.vectorize(lambda v: int(v).bit_length())(x)
    nbo = 12 - clz
    shifted = ((x << clz) & 0xFFFFFFFF) - (I64(1) << 31)
    return one_over_one_plus_x_for_x_in_0_1(shifted), nbo


def softmax_exp_table(P):
    """exp(diff) in Q0.31 for diff = 0..-255 (index -diff): the per-element part of the softmax is a 256-entry
    table of the max-difference. Entries below diff_min are 0 (not accumulated, output -128)."""
    d = -np.arange(256, dtype=I64)
    resc = srdhm(d * (I64(1) << I64(P["in_lshift"])), I64(P["in_mult"]))
    e = exp_on_negative_values_q5(resc)
    return np.where(d >= P["diff_min"], e, I64(0)), d >= P["diff_min"]


def g_softmax(x, P, return_parts=False):
    """SOFTMAX int8 -> int8 (scale 1/256, zp -128), TF reference_ops::Softmax (gemmlowp fixed point), last axis."""
    x = _i64(x)
    exp_tab, valid = softmax_exp_table(P)
    diff = x - x.max(axis=-1, keepdims=True)
    idx = -diff
    e = exp_tab[idx]
    ok = valid[idx]
    s12 = np.where(ok, rdpot(e, np.full_like(e, 12)), I64(0)).sum(axis=-1, keepdims=True)  # Rescale<12>
    assert np.all(s12 < (1 << 31))
    recip, nbo = get_reciprocal(s12)
    y = rdpot(_fmul(recip, e), nbo + 31 - 8) - 128
    q = np.where(ok, np.clip(y, -128, 127), I64(-128))
    return (q, s12) if return_parts else q


def g_lut(x, lut):
    return _i64(lut)[_i64(x) + 128]


def run_graph(G, img_u8, return_env=False):
    """Run a v2.0 graph program (compiler/tflite_graph.py) on one HxW uint8 image. Returns int8 logits (int64)
    and optionally {tensor index: q-domain array in the TFLite tensor shape}."""
    T = G["tensors"]
    img = _i64(img_u8)
    assert img.min() >= 0 and img.max() <= 255
    env = {G["input"]: (img - 128).reshape(T[G["input"]]["shape"])}

    def val(i):
        if i in env:
            return env[i]
        assert T[i]["data"] is not None, f"tensor {i} has no value"
        return _i64(T[i]["data"])

    for P in G["ops"]:
        op = P["op"]
        if op == "CONV_2D":
            y = g_conv2d(val(P["x"]), P)
        elif op == "DEPTHWISE_CONV_2D":
            y = g_dwconv2d(val(P["x"]), P)
        elif op in ("PAD", "PADV2"):
            y = g_pad(val(P["x"]), P)
        elif op == "FULLY_CONNECTED":
            y = g_fc(val(P["x"]), P)
        elif op == "BATCH_MATMUL":
            y = g_batch_matmul(val(P["a"]), val(P["b"]), P)
        elif op in ("ADD", "SUB"):
            y = g_addsub(val(P["a"]), val(P["b"]), P, sub=(op == "SUB"))
        elif op == "MUL":
            y = g_mul(val(P["a"]), val(P["b"]), P)
        elif op == "MEAN":
            y = g_mean(val(P["x"]), P)
        elif op == "SOFTMAX":
            y = g_softmax(val(P["x"]), P)
        elif op in ("GELU", "RSQRT", "HARD_SWISH", "LOGISTIC", "TANH"):   # tables read out of BUILTIN_REF
            y = g_lut(val(P["x"]), P["lut"])
        elif op == "RESHAPE":
            y = val(P["x"])
        elif op == "TRANSPOSE":
            y = np.transpose(val(P["x"]), P["perm"])
        else:
            raise ValueError(op)
        env[P["out"]] = np.asarray(y).reshape(P["out_shape"])
    logits = env[G["output"]].reshape(-1)
    return (logits, env) if return_env else logits
