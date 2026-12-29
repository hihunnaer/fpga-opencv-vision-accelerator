"""v2.0: parse a full-integer .tflite into a generic operator graph with integer parameters (Net-ViT).

The CNN programs keep using compiler/tflite_parser.py (a chain-of-layers contract). This parser accepts a DAG of
the ops used by the tiny ViT: CONV_2D (any kernel/stride, VALID), RESHAPE, TRANSPOSE, FULLY_CONNECTED (any input
zero point, per-token / keep_num_dims), BATCH_MATMUL, SOFTMAX, GELU, RSQRT, MEAN, ADD, SUB, MUL (with numpy
broadcasting of constant or [.., 1] operands). Every op's integer parameters are derived here exactly the way the
TF 2.22 kernels' Prepare() functions derive them (double arithmetic on the float32 scales, QuantizeMultiplier).
Single-input elementwise ops (GELU, RSQRT) carry a 256-entry LUT read out of the BUILTIN_REF interpreter
(golden/tflite_oneop.py).
"""
from __future__ import annotations

import math

import numpy as np

from compiler.tflite_parser import UnsupportedModel, _req

# int8 -> int8 elementwise ops whose 256-entry table is read out of the BUILTIN_REF interpreter (one-op model cut
# out of the real flatbuffer, all 256 inputs; golden/tflite_oneop.py). v2.2: HARD_SWISH, LOGISTIC, TANH.
ELEMENTWISE_LUT_OPS = ("GELU", "RSQRT", "HARD_SWISH", "LOGISTIC", "TANH")


def quantize_multiplier(real: float):
    """TFLite QuantizeMultiplier: (M in [2^30, 2^31), exponent) with real = M/2^31 * 2^exponent."""
    if real == 0.0:
        return 0, 0
    q, sh = math.frexp(real)
    m = int(math.floor(q * (1 << 31) + 0.5)) if q > 0 else -int(math.floor(-q * (1 << 31) + 0.5))
    if m == (1 << 31):
        m //= 2
        sh += 1
    if sh < -31:
        sh, m = 0, 0
    return m, sh


def _round_away(x):
    """TfLiteRound: round half away from zero."""
    return int(math.floor(abs(x) + 0.5)) * (1 if x >= 0 else -1)


def same_pads(n_in, k, s):
    """TFLite ComputePaddingHeightWidth for SAME: (out, pad_before, pad_after)."""
    out = (n_in + s - 1) // s
    tot = max((out - 1) * s + k - n_in, 0)
    return out, tot // 2, tot - tot // 2


def parse_graph(path_or_bytes, v21=False):
    """v21=True (MobileNetV2, v2.1) additionally accepts CONV_2D with SAME padding and any stride,
    DEPTHWISE_CONV_2D (depth multiplier 1), fused RELU6, PAD (constant, zero point) and RGB inputs."""
    from tensorflow.lite.python import schema_py_generated as S

    buf = path_or_bytes
    if isinstance(path_or_bytes, str):
        with open(path_or_bytes, "rb") as f:
            buf = f.read()
    buf = bytes(buf)
    model = S.ModelT.InitFromPackedBuf(bytearray(buf), 0)
    _req(len(model.subgraphs) == 1, "exactly one subgraph supported")
    g = model.subgraphs[0]
    names = {v: k for k, v in vars(S.BuiltinOperator).items() if not k.startswith("_")}
    A = S.ActivationFunctionType

    T = {}
    for i, t in enumerate(g.tensors):
        q = t.quantization
        scale = np.asarray(q.scale if q is not None and q.scale is not None else [], np.float32)
        zp = np.asarray(q.zeroPoint if q is not None and q.zeroPoint is not None else [], np.int64)
        data = None
        b = model.buffers[t.buffer]
        if b is not None and b.data is not None and len(b.data) > 0:
            dt = {S.TensorType.INT8: np.int8, S.TensorType.INT32: np.int32}.get(t.type)
            _req(dt is not None, f"tensor {i}: unsupported constant type {t.type}")
            data = np.frombuffer(np.asarray(b.data, np.uint8).tobytes(), dt).reshape(list(t.shape))
        T[i] = dict(index=i, shape=tuple(int(s) for s in t.shape), type=t.type, scale=scale, zp=zp, data=data,
                    name=t.name.decode() if isinstance(t.name, bytes) else t.name)

    def s_(i):
        return float(T[i]["scale"][0])

    def z_(i):
        return int(T[i]["zp"][0])

    def act_range(act, zp_out, s_out):
        if v21 and act == A.RELU6:
            # CalculateActivationRangeQuantized: zp + TfLiteRound(f / scale), float32 arithmetic
            q6 = zp_out + _round_away(float(np.float32(6.0) / np.float32(s_out)))
            return max(-128, zp_out), min(127, q6)
        _req(act in (A.NONE, A.RELU), "only NONE/RELU fused activations")
        return (max(-128, zp_out) if act == A.RELU else -128), 127

    _req(len(g.inputs) == 1 and len(g.outputs) == 1, "single input/output expected")
    tin = T[g.inputs[0]]
    _req(tin["type"] == S.TensorType.INT8 and z_(tin["index"]) == -128 and abs(s_(tin["index"]) - 1 / 255) < 1e-9,
         "input must be int8 with scale 1/255, zero point -128")
    ops = []
    for k, op in enumerate(g.operators):
        oc = model.operatorCodes[op.opcodeIndex]
        name = names.get(max(int(oc.builtinCode), int(oc.deprecatedBuiltinCode)), "?")
        ins = [i for i in op.inputs if i >= 0]
        out = op.outputs[0]
        o = op.builtinOptions
        _req(T[out]["type"] == S.TensorType.INT8, f"op {k} {name}: output must be int8")
        D = dict(idx=k, op=name, ins=ins, out=out, out_shape=T[out]["shape"])
        if name in ("CONV_2D", "FULLY_CONNECTED"):
            x, w = ins[0], ins[1]
            b = ins[2] if len(ins) > 2 else None
            wd = T[w]["data"]
            _req(wd is not None and np.all(T[w]["zp"] == 0), f"{name}: constant symmetric weights required")
            wd = wd.astype(np.int64)
            _req(wd.min() >= -127, f"{name}: weights must lie in [-127, 127]")
            n = wd.shape[0]
            sw = T[w]["scale"].astype(np.float64)
            sw = np.repeat(sw, n) if len(sw) == 1 else sw
            bias = T[b]["data"].astype(np.int64) if b is not None else np.zeros(n, np.int64)
            Ms, sh = zip(*[quantize_multiplier(float(np.float64(s_(x)) * sw[c] / np.float64(s_(out))))
                           for c in range(n)])
            lo, hi = act_range(o.fusedActivationFunction, z_(out), s_(out))
            D.update(w=wd, bias=bias, M=np.asarray(Ms, np.int64), shift=np.asarray(sh, np.int64),
                     zp_in=z_(x), zp_out=z_(out), act_min=lo, act_max=hi, x=x)
            if name == "CONV_2D":
                _req(o.padding == S.Padding.VALID or v21, "v2.0 graph CONV_2D: VALID padding only")
                _req(o.dilationHFactor in (0, 1) and o.dilationWFactor in (0, 1), "no dilation")
                D.update(stride=(o.strideH, o.strideW), padding="SAME" if o.padding == S.Padding.SAME else "VALID")
            else:
                _req(o.weightsFormat == 0, "FC: default weights format only")
        elif name == "DEPTHWISE_CONV_2D" and v21:
            x, w = ins[0], ins[1]
            b = ins[2] if len(ins) > 2 else None
            wd = T[w]["data"]
            _req(wd is not None and np.all(T[w]["zp"] == 0), f"{name}: constant symmetric weights required")
            wd = wd.astype(np.int64)
            _req(wd.ndim == 4 and wd.shape[0] == 1, "DEPTHWISE_CONV_2D: weights [1, kh, kw, C]")
            _req(wd.min() >= -127, f"{name}: weights must lie in [-127, 127]")
            C = wd.shape[3]
            _req(C == T[x]["shape"][3] and int(o.depthMultiplier) in (0, 1), "DEPTHWISE_CONV_2D: depth multiplier 1")
            _req(o.dilationHFactor in (0, 1) and o.dilationWFactor in (0, 1), "no dilation")
            sw = T[w]["scale"].astype(np.float64)
            sw = np.repeat(sw, C) if len(sw) == 1 else sw
            bias = T[b]["data"].astype(np.int64) if b is not None else np.zeros(C, np.int64)
            Ms, sh = zip(*[quantize_multiplier(float(np.float64(s_(x)) * sw[c] / np.float64(s_(out))))
                           for c in range(C)])
            lo, hi = act_range(o.fusedActivationFunction, z_(out), s_(out))
            D.update(w=wd[0].transpose(2, 0, 1), bias=bias, M=np.asarray(Ms, np.int64), shift=np.asarray(sh, np.int64),
                     zp_in=z_(x), zp_out=z_(out), act_min=lo, act_max=hi, x=x, stride=(o.strideH, o.strideW),
                     padding="SAME" if o.padding == S.Padding.SAME else "VALID")
        elif name in ("PAD", "PADV2") and v21:
            x = ins[0]
            _req(s_(x) == s_(out) and z_(x) == z_(out), "PAD must keep quantization")
            pads = np.asarray(T[ins[1]]["data"]).reshape(-1, 2).astype(np.int64)
            val = z_(x)
            if name == "PADV2" and len(ins) > 2:
                val = int(np.asarray(T[ins[2]]["data"]).reshape(-1)[0])
            D.update(x=x, pads=pads, pad_value=val)
        elif name == "BATCH_MATMUL":
            a, b = ins
            _req(T[a]["data"] is None and T[b]["data"] is None, "BATCH_MATMUL of two activations expected")
            M, sh = quantize_multiplier(float(np.float64(s_(a)) * np.float64(s_(b)) / np.float64(s_(out))))
            D.update(a=a, b=b, adj_x=bool(o.adjX), adj_y=bool(o.adjY), zp_a=z_(a), zp_b=z_(b), M=M, shift=sh,
                     zp_out=z_(out), act_min=-128, act_max=127)
        elif name in ("ADD", "SUB"):
            a, b = ins
            act = o.fusedActivationFunction if o is not None else A.NONE
            s1, s2 = s_(a), s_(b)
            twice_max = 2.0 * max(s1, s2)
            M1, e1 = quantize_multiplier(s1 / twice_max)
            M2, e2 = quantize_multiplier(s2 / twice_max)
            Mo, eo = quantize_multiplier(twice_max / ((1 << 20) * s_(out)))
            lo, hi = act_range(act, z_(out), s_(out))
            D.update(a=a, b=b, off1=-z_(a), off2=-z_(b), M1=M1, e1=e1, M2=M2, e2=e2, Mo=Mo, eo=eo,
                     zp_out=z_(out), act_min=lo, act_max=hi)
        elif name == "MUL":
            a, b = ins
            # kernels/mul.cc Prepare evaluates input1_scale * input2_scale / output_scale in float32 and only then
            # widens to double (v2.2: one element in 4.8 M of the random-quantization test differed in float64)
            M, sh = quantize_multiplier(float(np.float32(np.float32(s_(a)) * np.float32(s_(b))) / np.float32(s_(out))))
            lo, hi = act_range(o.fusedActivationFunction, z_(out), s_(out))
            D.update(a=a, b=b, off1=-z_(a), off2=-z_(b), M=M, shift=sh, zp_out=z_(out), act_min=lo, act_max=hi)
        elif name == "MEAN":
            x, ax = ins
            axes = [int(v) % len(T[x]["shape"]) for v in np.asarray(T[ax]["data"]).reshape(-1)]
            _req(not (s_(x) == s_(out) and z_(x) == z_(out)), "MEAN with identical in/out quantization not handled")
            M, sh = quantize_multiplier(float(np.float64(s_(x)) / np.float64(s_(out))))
            D.update(x=x, axes=axes, keep_dims=bool(o.keepDims), zp_in=z_(x), zp_out=z_(out), M=M, shift=sh)
        elif name == "SOFTMAX":
            x = ins[0]
            _req(z_(out) == -128 and abs(s_(out) - 1 / 256) < 1e-12, "SOFTMAX output must be scale 1/256, zp -128")
            beta = float(o.beta)
            real = min(beta * float(np.float32(s_(x))) * (1 << (31 - 5)), float((1 << 31) - 1))
            Mi, li = quantize_multiplier(real)       # QuantizeMultiplierGreaterThanOne
            _req(li >= 0, "softmax input multiplier must be >= 1")
            max_in = 1.0 * ((1 << 5) - 1) * (1 << (31 - 5)) / (1 << li)
            D.update(x=x, in_mult=Mi, in_lshift=li, diff_min=-int(math.floor(max_in)))
        elif name in ELEMENTWISE_LUT_OPS:
            from golden.tflite_oneop import read_lut
            D.update(x=ins[0], lut=read_lut(buf, k))
        elif name == "RESHAPE":
            _req(s_(ins[0]) == s_(out) and z_(ins[0]) == z_(out), "RESHAPE must keep quantization")
            D.update(x=ins[0])
        elif name == "TRANSPOSE":
            _req(s_(ins[0]) == s_(out) and z_(ins[0]) == z_(out), "TRANSPOSE must keep quantization")
            D.update(x=ins[0], perm=[int(v) for v in np.asarray(T[ins[1]]["data"]).reshape(-1)])
        else:
            raise UnsupportedModel(f"operator {name} is outside the v2.0 graph op set")
        ops.append(D)
    _req(ops[-1]["out"] == g.outputs[0], "last op must produce the model output")
    return dict(kind="graph", tensors=T, ops=ops, input=g.inputs[0], output=g.outputs[0],
                input_hw=tin["shape"][1:3], blob=buf)
