"""Parse a full-integer .tflite flatbuffer into integer layer dicts.

Uses the flatbuffer schema module that ships with TensorFlow 2.22
(tensorflow.lite.python.schema_py_generated). Refuses anything outside the frozen
op set {CONV_2D 3x3 s1, CONV_2D 1x1 s1 (v1.4), DEPTHWISE_CONV_2D 3x3 s1 depth_multiplier 1
(v1.4), ADD same-shape residual (v1.4), MAX_POOL_2D 2x2 s2 VALID, RESHAPE, FULLY_CONNECTED} or
outside the integer contract (docs/spec.md section 1) with a clear error.

v1.4: the graph may branch once per ADD: every op reads the previous op's output, except ADD,
whose second operand may be any earlier activation tensor (the residual / skip tensor).
"""
from __future__ import annotations

import numpy as np


class UnsupportedModel(Exception):
    pass


def _req(cond, msg):
    if not cond:
        raise UnsupportedModel(msg)


def quantize_multiplier(real: float):
    import math
    _req(real > 0.0, f"non-positive effective scale {real}")
    q, sh = math.frexp(real)
    m = int(math.floor(q * (1 << 31) + 0.5))
    if m == (1 << 31):
        m //= 2
        sh += 1
    return m, sh


def parse_tflite(path_or_bytes):
    from tensorflow.lite.python import schema_py_generated as S

    buf = path_or_bytes
    if isinstance(path_or_bytes, str):
        with open(path_or_bytes, "rb") as f:
            buf = f.read()
    model = S.ModelT.InitFromPackedBuf(bytearray(buf), 0)
    _req(len(model.subgraphs) == 1, "exactly one subgraph supported")
    g = model.subgraphs[0]
    opcodes = []
    for oc in model.operatorCodes:
        code = max(int(oc.builtinCode), int(oc.deprecatedBuiltinCode))
        opcodes.append(code)
    OP = S.BuiltinOperator

    def tensor(i):
        t = g.tensors[i]
        q = t.quantization
        scale = np.asarray(q.scale if q is not None and q.scale is not None else [], np.float32)
        zp = np.asarray(q.zeroPoint if q is not None and q.zeroPoint is not None else [], np.int64)
        data = None
        b = model.buffers[t.buffer]
        if b is not None and b.data is not None and len(b.data) > 0:
            raw = np.asarray(b.data, np.uint8).tobytes()
            dt = {S.TensorType.INT8: np.int8, S.TensorType.INT32: np.int32,
                  S.TensorType.UINT8: np.uint8}.get(t.type)
            _req(dt is not None, f"tensor {i}: unsupported constant type {t.type}")
            data = np.frombuffer(raw, dt).reshape(list(t.shape))
        return dict(index=i, shape=list(t.shape), type=t.type, scale=scale, zp=zp, data=data,
                    name=t.name.decode() if isinstance(t.name, bytes) else t.name)

    _req(len(g.inputs) == 1 and len(g.outputs) == 1, "single input/output expected")
    tin = tensor(g.inputs[0])
    _req(tin["type"] == S.TensorType.INT8, "input tensor must be int8")
    _req(tin["shape"] == [1, 28, 28, 1] or (len(tin["shape"]) == 4 and tin["shape"][0] == 1 and tin["shape"][3] == 1),
         f"input must be [1,H,W,1], got {tin['shape']}")
    _req(int(tin["zp"][0]) == -128 and abs(float(tin["scale"][0]) - 1 / 255) < 1e-9,
         "input quantization must be scale 1/255, zero point -128 (int8 = uint8 - 128)")

    layers = []
    cur = tin  # current activation tensor
    H, W, C = tin["shape"][1], tin["shape"][2], tin["shape"][3]
    shapes = {tin["index"]: (H, W, C)}       # produced activation tensors -> (H, W, C)
    alias = {}                               # RESHAPE output -> its input tensor
    A = S.ActivationFunctionType
    for op in g.operators:
        code = opcodes[op.opcodeIndex]
        ins = [tensor(i) for i in op.inputs if i >= 0]
        out = tensor(op.outputs[0])
        if code == OP.ADD:
            _req(len(ins) == 2 and cur["index"] in (ins[0]["index"], ins[1]["index"]),
                 "ADD must take the previous op's output as one operand")
            _req(all(t["index"] in shapes for t in ins), "ADD operands must be earlier activation tensors")
        else:
            _req(ins[0]["index"] == cur["index"], "graph must be a chain (only ADD may read an earlier tensor)")
        s_in, zp_in = float(ins[0]["scale"][0]), int(ins[0]["zp"][0])
        s_out, zp_out = float(out["scale"][0]), int(out["zp"][0])
        _req(out["type"] == S.TensorType.INT8, "all activations must be int8")
        src = alias.get(cur["index"], cur["index"])
        if code == OP.CONV_2D:
            o = op.builtinOptions
            _req(zp_in == -128, f"CONV input zero point must be -128 (got {zp_in})")
            w, b = ins[1], (ins[2] if len(ins) > 2 else None)
            _req(w["data"] is not None and w["data"].shape[1:3] in ((3, 3), (1, 1)), "only 3x3 or 1x1 CONV_2D")
            _req(o.strideH == 1 and o.strideW == 1, "only stride 1")
            _req(o.dilationHFactor in (0, 1) and o.dilationWFactor in (0, 1), "no dilation")
            _req(o.padding in (S.Padding.SAME, S.Padding.VALID), "padding SAME/VALID")
            act = o.fusedActivationFunction
            _req(act in (A.NONE, A.RELU), "only NONE/RELU")
            if w["data"].shape[1:3] == (1, 1):
                L = _mac_layer("PW", ins, out, w, b, s_in, s_out, zp_out, act, S, pad=0, H=H, W=W)
                L["w"] = L["w"].reshape(L["Cout"], -1)
                _req(L["w"].shape[1] == C, "1x1 CONV input channel mismatch")
            else:
                L = _mac_layer("CONV", ins, out, w, b, s_in, s_out, zp_out, act, S,
                               pad=1 if o.padding == S.Padding.SAME else 0, H=H, W=W)
                if o.padding == S.Padding.VALID:
                    H, W = H - 2, W - 2
            layers.append(L)
            C = w["data"].shape[0]
            _req(out["shape"] == [1, H, W, C], f"CONV output shape mismatch {out['shape']}")
        elif code == OP.DEPTHWISE_CONV_2D:
            o = op.builtinOptions
            _req(zp_in == -128, f"DEPTHWISE_CONV_2D input zero point must be -128 (got {zp_in})")
            w, b = ins[1], (ins[2] if len(ins) > 2 else None)
            _req(w["data"] is not None and list(w["data"].shape) == [1, 3, 3, C],
                 f"only 3x3 DEPTHWISE_CONV_2D with depth_multiplier 1 (weights {w['data'] is not None and w['data'].shape})")
            _req(o.depthMultiplier in (0, 1), "depth_multiplier must be 1")
            _req(o.strideH == 1 and o.strideW == 1, "only stride 1")
            _req(o.dilationHFactor in (0, 1) and o.dilationWFactor in (0, 1), "no dilation")
            _req(o.padding in (S.Padding.SAME, S.Padding.VALID), "padding SAME/VALID")
            act = o.fusedActivationFunction
            _req(act in (A.NONE, A.RELU), "only NONE/RELU")
            # per-channel scales are along the last (channel) dimension: transpose to (C, 3, 3)
            wt = dict(w, data=np.transpose(w["data"][0], (2, 0, 1)))
            L = _mac_layer("DW", ins, out, wt, b, s_in, s_out, zp_out, act, S,
                           pad=1 if o.padding == S.Padding.SAME else 0, H=H, W=W)
            L["Cin"] = C
            layers.append(L)
            if o.padding == S.Padding.VALID:
                H, W = H - 2, W - 2
            _req(out["shape"] == [1, H, W, C], f"DEPTHWISE output shape mismatch {out['shape']}")
        elif code == OP.ADD:
            o = op.builtinOptions
            act = o.fusedActivationFunction if o is not None else A.NONE
            _req(act in (A.NONE, A.RELU), "ADD: only NONE/RELU fused activation")
            t1, t2 = ins
            _req(shapes[t1["index"]] == shapes[t2["index"]] == (H, W, C) and out["shape"] == [1, H, W, C],
                 "ADD operands must have identical shapes (no broadcast)")
            _req(len(t1["scale"]) == 1 and len(t2["scale"]) == 1, "ADD: per-tensor quantization only")
            s1, s2 = float(t1["scale"][0]), float(t2["scale"][0])
            twice_max = 2.0 * max(s1, s2)        # TF add.cc: double arithmetic on float scales
            M1, e1 = quantize_multiplier(s1 / twice_max)
            M2, e2 = quantize_multiplier(s2 / twice_max)
            Mo, eo = quantize_multiplier(twice_max / ((1 << 20) * s_out))
            for nm, e in (("input1", e1), ("input2", e2), ("output", eo)):
                _req(-31 <= e <= 0, f"ADD {nm} shift {e} outside [-31, 0]")
            act_min = max(zp_out if act == A.RELU else -128, -128)
            P = dict(off1=-int(t1["zp"][0]), M1=M1, rs1=-e1, off2=-int(t2["zp"][0]), M2=M2, rs2=-e2,
                     Mo=Mo, rso=-eo, zp_out=zp_out, act_min=act_min)
            skip = t2 if t1["index"] == src or t1["index"] == cur["index"] else t1
            layers.append(dict(op="ADD", H=H, W=W, Cin=C, Cout=C, in1=t1["index"], in2=t2["index"],
                               skip=skip["index"], add=P, zp_out=zp_out, act_min=act_min,
                               relu=int(act == A.RELU), out_tensor=out["index"], s_out=s_out))
        elif code == OP.MAX_POOL_2D:
            o = op.builtinOptions
            _req(o.filterHeight == 2 and o.filterWidth == 2 and o.strideH == 2 and o.strideW == 2,
                 "only 2x2/2 MAX_POOL_2D")
            _req(o.padding == S.Padding.VALID, "MAX_POOL_2D must be VALID")
            _req(o.fusedActivationFunction == S.ActivationFunctionType.NONE, "no fused act on pool")
            _req(s_in == s_out and zp_in == zp_out, "pool input/output quantization must be equal")
            layers.append(dict(op="POOL", H=H, W=W, Cin=C, Cout=C, out_tensor=out["index"],
                               zp_out=zp_out, s_out=s_out))
            H, W = H // 2, W // 2
            _req(out["shape"] == [1, H, W, C], f"POOL output shape mismatch {out['shape']}")
        elif code == OP.RESHAPE:
            _req(s_in == s_out and zp_in == zp_out, "reshape must keep quantization")
            _req(int(np.prod(out["shape"])) == H * W * C, "reshape must preserve size")
            # flatten: tensor value order is NHWC -> no op in HWC8 storage
            layers.append(dict(op="RESHAPE", out_tensor=out["index"], H=H, W=W, C=C))
            alias[out["index"]] = src
        elif code == OP.FULLY_CONNECTED:
            o = op.builtinOptions
            _req(zp_in == -128, f"FC input zero point must be -128 (got {zp_in})")
            w, b = ins[1], (ins[2] if len(ins) > 2 else None)
            _req(w["data"] is not None and w["data"].ndim == 2, "FC weights must be constant 2-D")
            _req(w["data"].shape[1] == H * W * C, "FC input size mismatch")
            act = o.fusedActivationFunction
            _req(act in (S.ActivationFunctionType.NONE, S.ActivationFunctionType.RELU), "only NONE/RELU")
            L = _mac_layer("FC", ins, out, w, b, s_in, s_out, zp_out, act, S, pad=0, H=1, W=1)
            L["src_H"], L["src_W"], L["src_C"] = H, W, C
            layers.append(L)
            H, W, C = 1, 1, w["data"].shape[0]
        else:
            name = {v: k for k, v in vars(OP).items() if not k.startswith("_")}.get(code, "?")
            raise UnsupportedModel(f"operator {name} (code {code}) is outside the supported op set "
                                   "{CONV_2D 3x3/1x1, DEPTHWISE_CONV_2D 3x3, ADD, MAX_POOL_2D, RESHAPE, FULLY_CONNECTED}")
        layers[-1]["in"] = src
        shapes[out["index"]] = (H, W, C)
        cur = out
    _req(cur["index"] == g.outputs[0], "last op must produce the model output")
    _req(layers[-1]["op"] == "FC", "model must end in FULLY_CONNECTED")
    return dict(layers=[L for L in layers if L["op"] != "RESHAPE"], all_ops=layers,
                input=dict(index=tin["index"], H=tin["shape"][1], W=tin["shape"][2]),
                output_index=g.outputs[0])


def _mac_layer(kind, ins, out, w, b, s_in, s_out, zp_out, act, S, pad, H, W):
    wd = w["data"].astype(np.int64)
    _req(np.all(w["zp"] == 0), "weights must be symmetric (zero point 0)")
    _req(wd.min() >= -127 and wd.max() <= 127, "weights must lie in [-127, 127]")
    n = wd.shape[0]
    sw = w["scale"].astype(np.float64)
    _req(len(sw) in (1, n), "per-tensor or per-channel weight scales only")
    if len(sw) == 1:
        sw = np.repeat(sw, n)
    bias = b["data"].astype(np.int64) if b is not None and b["data"] is not None else np.zeros(n, np.int64)
    _req(bias.shape == (n,), "bias shape")
    if b is not None and len(b["scale"]):
        bs = b["scale"].astype(np.float64)
        bs = np.repeat(bs, n) if len(bs) == 1 else bs
        _req(np.allclose(bs, np.float64(np.float32(s_in)) * sw, rtol=1e-5), "bias scale must be s_in*s_w")
    Ms, rss = [], []
    for c in range(n):
        real = np.float64(s_in) * np.float64(sw[c]) / np.float64(s_out)
        m, sh = quantize_multiplier(float(real))
        _req(sh <= 0, f"{kind} channel {c}: shift {sh} > 0 is not supported (sh <= 0 required)")
        _req(-sh <= 31, "shift too large")
        Ms.append(m)
        rss.append(-sh)
    act_min = zp_out if act == S.ActivationFunctionType.RELU else -128
    act_min = max(act_min, -128)
    L = dict(op=kind, H=H, W=W, Cin=int(wd.shape[-1]), Cout=n, pad=pad, w=wd, bias=bias,
             M=np.asarray(Ms, np.int64), rs=np.asarray(rss, np.int64), zp_out=zp_out,
             act_min=act_min, relu=int(act == S.ActivationFunctionType.RELU),
             out_tensor=out["index"], s_in=s_in, s_out=s_out, s_w=sw)
    return L
