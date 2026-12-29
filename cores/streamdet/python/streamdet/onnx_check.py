"""External-oracle gate: golden.py integer ops vs onnxruntime ConvInteger / MaxPool.

For N test scenes, every layer gets the golden's own input tensor ('in{i}'), and
  * golden 'acc{i}' (int32 accumulator) must equal ONNX ConvInteger(uint8 x, int8 w, zp=0),
  * golden 'pool{i}' must equal ONNX MaxPool(2x2, stride 2) on uint8 'act{i}',
  * variant B (subset): ConvInteger(uint8 x, uint8 w+8, w_zero_point=8) must equal 'acc{i}'.
Independent formulations: maxpool vs cv2.dilate, requant vs pure-Python integers / Fractions.

Section R (review round 1, finding 7): requant + ReLU + saturation in ONNX integer ops, exactly:
  ConvInteger -> Cast(int64) -> Add(bias) -> Mul(M0) -> Add(2^(s-1) + 2^62) -> Cast(uint64)
  -> BitShift(RIGHT, s) -> Cast(int64) -> Sub(2^(62-s)) -> Clip(lo, hi) -> Cast(uint8 | int16)
  [-> MaxPool 2x2]
ONNX has no arithmetic right shift and integer Div truncates toward zero, so floor(t / 2^s) is
formed with an offset: t + 2^62 >= 0 for |t| < 2^47 and 2^62 is a multiple of 2^s (s <= 47),
hence floor((t + 2^(s-1)) / 2^s) = ((t + 2^(s-1) + 2^62) >>u s) - 2^(62-s) exactly.
  R1 per layer: golden input tensor -> ONNX layer -> compare with golden act{i} / pool{i}
  R2 end to end: one ONNX graph image -> int16 head (all 5 layers chained inside ONNX, golden
     only supplies the image) -> compare every head value with golden.run_network
  R3 synthetic: random / extreme / tie accumulators through the ONNX requant subgraph
  R4 negative control: one golden M0 lowered by 64 -> ONNX must disagree

  PYTHONPATH=python python3 -m streamdet.onnx_check [--n 200] [--model model/streamdet_int.npz]
"""
from __future__ import annotations

import argparse
import json
import os
import time
from fractions import Fraction

import cv2
import numpy as np
import onnx
import onnxruntime as ort
from onnx import TensorProto, helper, numpy_helper

from . import data as D
from . import golden


def _sess(graph):
    m = helper.make_model(graph, opset_imports=[helper.make_opsetid("", 13)])
    m.ir_version = 8
    onnx.checker.check_model(m)
    so = ort.SessionOptions()
    so.graph_optimization_level = ort.GraphOptimizationLevel.ORT_DISABLE_ALL
    so.intra_op_num_threads = 1
    return ort.InferenceSession(m.SerializeToString(), so, providers=["CPUExecutionProvider"])


def conv_session(w: np.ndarray, variant: str):
    cout, cin, k, _ = w.shape
    p = k // 2
    if variant == "s8":
        W = numpy_helper.from_array(w.astype(np.int8), "W")
        wzp = numpy_helper.from_array(np.array(0, np.int8), "wzp")
    else:  # u8 weights offset by +8, zero point 8
        W = numpy_helper.from_array((w.astype(np.int16) + 8).astype(np.uint8), "W")
        wzp = numpy_helper.from_array(np.array(8, np.uint8), "wzp")
    xzp = numpy_helper.from_array(np.array(0, np.uint8), "xzp")
    node = helper.make_node("ConvInteger", ["X", "W", "xzp", "wzp"], ["Y"], kernel_shape=[k, k],
                            pads=[p, p, p, p], strides=[1, 1])
    g = helper.make_graph([node], "conv",
                          [helper.make_tensor_value_info("X", TensorProto.UINT8, [1, cin, "H", "W"])],
                          [helper.make_tensor_value_info("Y", TensorProto.INT32, [1, cout, "H", "W"])], [W, xzp, wzp])
    return _sess(g)


def pool_session(c: int):
    node = helper.make_node("MaxPool", ["X"], ["Y"], kernel_shape=[2, 2], strides=[2, 2])
    g = helper.make_graph([node], "pool",
                          [helper.make_tensor_value_info("X", TensorProto.UINT8, [1, c, "H", "W"])],
                          [helper.make_tensor_value_info("Y", TensorProto.UINT8, [1, c, "H2", "W2"])])
    return _sess(g)


OFF = 62


def _q(i, model, shape):
    """per-channel requant constants as int64 / uint64 initializers broadcast over (1, C, 1, 1)."""
    b = np.asarray(model[f"b{i}"], np.int64)
    m = np.asarray(model[f"m{i}"], np.int64)
    s = np.asarray(model[f"s{i}"], np.int64)
    assert np.all((s >= 1) & (s <= 47)) and np.all((m >= 1) & (m <= 65535))
    rnd = (np.int64(1) << (s - 1)) + (np.int64(1) << OFF)
    sub = np.int64(1) << (OFF - s)
    r = lambda a: a.reshape(shape)  # noqa: E731
    return r(b), r(m), r(rnd), r(s.astype(np.uint64)), r(sub)


def requant_nodes(i, model, x_name, kind, prefix):
    """ONNX integer nodes: int32 accumulator x_name -> uint8 / int16 (exact contract §2)."""
    c = len(model[f"b{i}"])
    b, m, rnd, sh, sub = _q(i, model, (1, c, 1, 1))
    lo, hi = (0, 255) if kind == "u8" else (-32768, 32767)
    p = prefix
    inits = [numpy_helper.from_array(b, p + "B"), numpy_helper.from_array(m, p + "M"),
             numpy_helper.from_array(rnd, p + "R"), numpy_helper.from_array(sh, p + "S"),
             numpy_helper.from_array(sub, p + "O"), numpy_helper.from_array(np.array(lo, np.int64), p + "lo"),
             numpy_helper.from_array(np.array(hi, np.int64), p + "hi")]
    out_t = TensorProto.UINT8 if kind == "u8" else TensorProto.INT16
    nodes = [helper.make_node("Cast", [x_name], [p + "a64"], to=TensorProto.INT64),
             helper.make_node("Add", [p + "a64", p + "B"], [p + "ab"]),
             helper.make_node("Mul", [p + "ab", p + "M"], [p + "t"]),
             helper.make_node("Add", [p + "t", p + "R"], [p + "tr"]),
             helper.make_node("Cast", [p + "tr"], [p + "tu"], to=TensorProto.UINT64),
             helper.make_node("BitShift", [p + "tu", p + "S"], [p + "yu"], direction="RIGHT"),
             helper.make_node("Cast", [p + "yu"], [p + "ys"], to=TensorProto.INT64),
             helper.make_node("Sub", [p + "ys", p + "O"], [p + "y"]),
             helper.make_node("Clip", [p + "y", p + "lo", p + "hi"], [p + "yc"]),
             helper.make_node("Cast", [p + "yc"], [p + "out"], to=out_t)]
    return nodes, inits, p + "out", out_t


def layer_nodes(i, model, x_name, prefix, with_pool=True):
    name, cin, cout, k, pool, kind = golden.layers_of(model)[i - 1]
    w = model[f"w{i}"]
    p = prefix
    inits = [numpy_helper.from_array(w.astype(np.int8), p + "W"), numpy_helper.from_array(np.array(0, np.uint8), p + "xzp"),
             numpy_helper.from_array(np.array(0, np.int8), p + "wzp")]
    nodes = [helper.make_node("ConvInteger", [x_name, p + "W", p + "xzp", p + "wzp"], [p + "acc"],
                              kernel_shape=[k, k], pads=[k // 2] * 4, strides=[1, 1])]
    n2, i2, out, out_t = requant_nodes(i, model, p + "acc", kind, p + "q_")
    nodes += n2; inits += i2
    if pool and with_pool:
        nodes.append(helper.make_node("MaxPool", [out], [p + "pool"], kernel_shape=[2, 2], strides=[2, 2]))
        out = p + "pool"
    return nodes, inits, out, out_t, cout


def layer_session(i, model):
    """R1: one layer (conv + requant/ReLU/saturation, outputs act and, if pooled, pool)."""
    cin = golden.layers_of(model)[i - 1][1]
    nodes, inits, out, out_t, cout = layer_nodes(i, model, "X", f"l{i}_", with_pool=False)
    outs = [helper.make_tensor_value_info(out, out_t, [1, cout, "H", "W"])]
    if golden.layers_of(model)[i - 1][4]:
        nodes.append(helper.make_node("MaxPool", [out], ["P"], kernel_shape=[2, 2], strides=[2, 2]))
        outs.append(helper.make_tensor_value_info("P", out_t, [1, cout, "H2", "W2"]))
    g = helper.make_graph(nodes, f"layer{i}", [helper.make_tensor_value_info("X", TensorProto.UINT8, [1, cin, "H", "W"])],
                          outs, inits)
    return _sess(g)


def network_session(model):
    """R2: the whole network as one ONNX integer graph, image (uint8) -> head (int16)."""
    nodes, inits, x = [], [], "IMG"
    for i in range(1, 6):
        n, ii, x, out_t, cout = layer_nodes(i, model, x, f"n{i}_")
        nodes += n; inits += ii
    nodes.append(helper.make_node("Identity", [x], ["HEAD"]))
    g = helper.make_graph(nodes, "streamdet_int", [helper.make_tensor_value_info("IMG", TensorProto.UINT8, [1, 1, "H", "W"])],
                          [helper.make_tensor_value_info("HEAD", TensorProto.INT16,
                                                         [1, golden.layers_of(model)[-1][2], "Hg", "Wg"])], inits)
    return _sess(g)


def requant_session(i, model):
    """R3: requant subgraph alone, int32 accumulators (1, C, 1, N) -> uint8 / int16."""
    c, kind = len(model[f"b{i}"]), golden.layers_of(model)[i - 1][5]
    nodes, inits, out, out_t = requant_nodes(i, model, "A", kind, "r_")
    g = helper.make_graph(nodes, "requant", [helper.make_tensor_value_info("A", TensorProto.INT32, [1, c, 1, "N"])],
                          [helper.make_tensor_value_info(out, out_t, [1, c, 1, "N"])], inits)
    return _sess(g)


def onnx_requant_section(model, imgs, rng, n_e2e):
    t0 = time.time()
    res = {}
    lay = [layer_session(i, model) for i in range(1, 6)]
    net = network_session(model)
    rq = [requant_session(i, model) for i in range(1, 6)]
    for i in range(1, 6):
        res[f"L{i}"] = dict(act_mismatch=0, act_elems=0, pool_mismatch=0, pool_elems=0,
                            act_saturated_hi=0, act_clamped_lo=0, synth_mismatch=0, synth_checked=0)
    e2e = dict(scenes=0, head_mismatch=0, head_elems=0)
    for n, img in enumerate(imgs):
        head, tr = golden.run_network(img, model, trace=True)
        for i in range(1, 6):
            r = res[f"L{i}"]
            o = lay[i - 1].run(None, {"X": u8(tr[f"in{i}"])})
            act = tr[f"act{i}"]
            r["act_mismatch"] += int(np.sum(o[0][0].astype(np.int64) != act)); r["act_elems"] += act.size
            kind = golden.layers_of(model)[i - 1][5]
            hi, lo = (255, 0) if kind == "u8" else (32767, -32768)
            r["act_saturated_hi"] += int(np.sum(act == hi)); r["act_clamped_lo"] += int(np.sum(act == lo))
            if len(o) > 1:
                r["pool_mismatch"] += int(np.sum(o[1][0].astype(np.int64) != tr[f"pool{i}"])); r["pool_elems"] += o[1][0].size
        if n < n_e2e:
            h = net.run(None, {"IMG": img.astype(np.uint8)[None, None]})[0][0].astype(np.int64)
            e2e["scenes"] += 1
            e2e["head_mismatch"] += int(np.sum(h != head)); e2e["head_elems"] += head.size
    # R3: synthetic accumulators: uniform over the int32 range the hardware can see (|acc| < 2^20
    # plus bias), values that hit exact .5 ties for every channel, and saturation in both directions
    for i in range(1, 6):
        r = res[f"L{i}"]
        kind = golden.layers_of(model)[i - 1][5]
        c = len(model[f"b{i}"])
        b, m, s = (np.asarray(model[k + str(i)], np.int64) for k in ("b", "m", "s"))
        cols = [rng.integers(-(1 << 20), 1 << 20, size=(c, 4000)),
                rng.integers(-3000, 3000, size=(c, 2000)),
                np.array([[-(1 << 20), (1 << 20) - 1, 0, -1, 1]] * c)]
        # exact ties: (acc + b) * m = odd * 2^(s-1). With m = mo * 2^v (mo odd) this needs
        # acc + b = j * 2^(s-1-v) for odd j (v <= s-1); every such acc with |acc| < 2^20 is a tie.
        ties = np.zeros((c, 64), np.int64)
        for ch in range(c):
            mm, ss, bb = int(m[ch]), int(s[ch]), int(b[ch])
            v = (mm & -mm).bit_length() - 1
            found = []
            if v <= ss - 1:
                step = 1 << (ss - 1 - v)
                j0 = (-bb) // step
                for j in range(j0 - 200, j0 + 200):
                    if j % 2 and abs(j * step - bb) < (1 << 20):
                        found.append(j * step - bb)
            found = found[:64]
            ties[ch, :len(found)] = found
            ties[ch, len(found):] = rng.integers(-5000, 5000, size=64 - len(found))
        cols.append(ties)
        A = np.concatenate(cols, axis=1)
        want = golden.requant(A, b, m, s, kind)
        got = rq[i - 1].run(None, {"A": A.astype(np.int32)[None, :, None, :]})[0][0, :, 0, :].astype(np.int64)
        r["synth_mismatch"] = int(np.sum(got != want)); r["synth_checked"] = int(A.size)
        r["synth_exact_ties"] = int(sum(1 for ch in range(c) for a in ties[ch]
                                        if ((int(a) + int(b[ch])) * int(m[ch])) % (1 << int(s[ch])) == (1 << int(s[ch] - 1))))
    # R4: negative control -- golden with one M0 changed by +1 must disagree with ONNX
    bad = {k: v.copy() for k, v in model.items()}
    bad["m2"] = bad["m2"].astype(np.int64); bad["m2"][3] = max(1, bad["m2"][3] - 64)
    _, trb = golden.run_network(imgs[0], bad, trace=True)
    neg = int(np.sum(lay[1].run(None, {"X": u8(trb["in2"])})[0][0].astype(np.int64) != trb["act2"]))
    total = sum(v["act_mismatch"] + v["pool_mismatch"] + v["synth_mismatch"] for v in res.values()) + e2e["head_mismatch"]
    return dict(layers=res, end_to_end=e2e, negative_control=dict(
        description="golden M0 of L2 channel 3 lowered by 64, ONNX keeps the true value", mismatches_detected=neg,
        detected=neg > 0), total_mismatches=total, seconds=round(time.time() - t0, 1))


def u8(x):
    assert x.min() >= 0 and x.max() <= 255
    return x.astype(np.uint8)[None]


def requant_python(acc, bias, m0, s, kind):
    t = (int(acc) + int(bias)) * int(m0)
    y = (t + (1 << (int(s) - 1))) >> int(s)  # Python >> is floor for negatives
    lo, hi = (0, 255) if kind == "u8" else (-32768, 32767)
    return min(hi, max(lo, y))


def requant_fraction(acc, bias, m0, s, kind):
    v = Fraction((int(acc) + int(bias)) * int(m0), 2 ** int(s)) + Fraction(1, 2)
    y = v.numerator // v.denominator  # floor(x + 1/2) = round half up
    lo, hi = (0, 255) if kind == "u8" else (-32768, 32767)
    return min(hi, max(lo, y))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=200)
    ap.add_argument("--nb", type=int, default=40, help="scenes for the uint8-weight variant")
    ap.add_argument("--model", default="model/streamdet_int.npz")
    ap.add_argument("--report", default="reports/onnx_crosscheck")
    ap.add_argument("--ne2e", type=int, default=200, help="scenes for the end-to-end ONNX network (section R2)")
    a = ap.parse_args()
    t0 = time.time()
    model = golden.load_model(a.model)
    imgs = D.load("test")["images"][:a.n]
    L = golden.layers_of(model)
    conv_a = [conv_session(model[f"w{i}"], "s8") for i in range(1, 6)]
    conv_b = [conv_session(model[f"w{i}"], "u8") for i in range(1, 6)]
    pools = {i: pool_session(L[i - 1][2]) for i in range(1, 6) if L[i - 1][4]}
    res = {f"L{i}": dict(acc_mismatch=0, acc_elems=0, accB_mismatch=0, accB_elems=0,
                         pool_mismatch=0, pool_elems=0, pool_cv2_mismatch=0,
                         requant_py_mismatch=0, requant_frac_mismatch=0, requant_checked=0,
                         acc_absmax=0) for i in range(1, 6)}
    rng = np.random.default_rng(7)
    for n, img in enumerate(imgs):
        head, tr = golden.run_network(img, model, trace=True)
        for i in range(1, 6):
            r = res[f"L{i}"]
            x = u8(tr[f"in{i}"])
            acc = tr[f"acc{i}"]
            r["acc_absmax"] = max(r["acc_absmax"], int(np.abs(acc).max()))
            y = conv_a[i - 1].run(None, {"X": x})[0][0]
            r["acc_mismatch"] += int(np.sum(y.astype(np.int64) != acc)); r["acc_elems"] += acc.size
            if n < a.nb:
                yb = conv_b[i - 1].run(None, {"X": x})[0][0]
                r["accB_mismatch"] += int(np.sum(yb.astype(np.int64) != acc)); r["accB_elems"] += acc.size
            if i in pools:
                act = tr[f"act{i}"]
                yp = pools[i].run(None, {"X": u8(act)})[0][0]
                r["pool_mismatch"] += int(np.sum(yp.astype(np.int64) != tr[f"pool{i}"])); r["pool_elems"] += yp.size
                if n < a.nb:  # independent: cv2.dilate (2x2 max with anchor at top-left) + subsample
                    k = np.ones((2, 2), np.uint8)
                    for c in range(act.shape[0]):
                        dil = cv2.dilate(act[c].astype(np.uint8), k, anchor=(0, 0),
                                         borderType=cv2.BORDER_CONSTANT, borderValue=0)
                        r["pool_cv2_mismatch"] += int(np.sum(dil[::2, ::2].astype(np.int64) != tr[f"pool{i}"][c]))
            if n < 10:  # requant on a random sample of real accumulators, pure Python ints / Fractions
                kind = L[i - 1][5]
                flat = acc.reshape(acc.shape[0], -1)
                for _ in range(200):
                    c = int(rng.integers(0, acc.shape[0])); j = int(rng.integers(0, flat.shape[1]))
                    b, m0, s = model[f"b{i}"][c], model[f"m{i}"][c], model[f"s{i}"][c]
                    g = int(tr[f"act{i}"][c].reshape(-1)[j])
                    r["requant_py_mismatch"] += int(requant_python(flat[c, j], b, m0, s, kind) != g)
                    r["requant_frac_mismatch"] += int(requant_fraction(flat[c, j], b, m0, s, kind) != g)
                    r["requant_checked"] += 1
    # requant on random extreme values (incl. exact .5 ties and negative values)
    synth = dict(checked=0, mismatch=0)
    for _ in range(20000):
        kind = "u8" if rng.random() < 0.5 else "s16"
        s = int(rng.integers(1, 48)); m0 = int(rng.integers(1, 65536))
        acc = int(rng.integers(-(1 << 20), 1 << 20)); b = int(rng.integers(-(1 << 24), 1 << 24))
        if rng.random() < 0.2:  # force a tie: (acc+b)*m0 = (2k+1)*2^(s-1)
            m0 = 1 << max(0, min(15, s - 1)); acc = int(rng.integers(-5000, 5000)); b = 0
        g = int(golden.requant(np.array([[acc]]), [b], [m0], [s], kind)[0, 0])
        synth["checked"] += 1
        synth["mismatch"] += int(g != requant_python(acc, b, m0, s, kind)) + int(g != requant_fraction(acc, b, m0, s, kind))
    # negative control: the oracle must catch a single corrupted weight (L3, +1 LSB) on one scene
    bad = {k: v.copy() for k, v in model.items()}
    w3 = bad["w3"]; w3[5, 3, 1, 1] = w3[5, 3, 1, 1] + (1 if w3[5, 3, 1, 1] < 7 else -1)
    _, trb = golden.run_network(imgs[0], bad, trace=True)
    _, trg = golden.run_network(imgs[0], model, trace=True)
    ctrl = int(np.sum(conv_a[2].run(None, {"X": u8(trb["in3"])})[0][0].astype(np.int64) != trb["acc3"]))
    neg = dict(description="w3[5,3,1,1] changed by 1 LSB in the golden model only; ONNX keeps the true weight",
               mismatches_detected=ctrl, detected=ctrl > 0)
    rsec = onnx_requant_section(model, imgs, np.random.default_rng(11), a.ne2e)
    total = sum(v["acc_mismatch"] + v["accB_mismatch"] + v["pool_mismatch"] + v["pool_cv2_mismatch"]
                + v["requant_py_mismatch"] + v["requant_frac_mismatch"] for v in res.values()) + synth["mismatch"]
    total += rsec["total_mismatches"]
    out = dict(model=a.model, n_scenes=len(imgs), n_scenes_variantB=min(a.nb, len(imgs)),
               onnxruntime=ort.__version__, onnx=onnx.__version__, opset=13, layers=res,
               requant_synthetic=synth, negative_control=neg, onnx_requant=rsec, total_mismatches=total,
               passed=total == 0,
               seconds=round(time.time() - t0, 1))
    os.makedirs(os.path.dirname(a.report), exist_ok=True)
    # wall-clock seconds are printed, not stored in the tracked report (review round 2, N9)
    secs = (out.pop("seconds"), rsec.pop("seconds"))
    with open(a.report + ".json", "w") as f:
        json.dump(out, f, indent=1)
    lines = ["# ONNX cross-check (external oracle)", "",
             f"Model `{a.model}`, {len(imgs)} test scenes (variant B / cv2 / requant subsets: first "
             f"{min(a.nb, len(imgs))} / {min(a.nb, len(imgs))} / 10 scenes). onnxruntime {ort.__version__}, "
             f"onnx {onnx.__version__}, opset 13, graph optimisations disabled.", "",
             "* A: `ConvInteger(uint8 x, int8 w, x_zp=0, w_zp=0)` vs golden `acc{i}` (golden input tensor fed per layer)",
             "* B: `ConvInteger(uint8 x, uint8 w+8, w_zp=8)` vs golden `acc{i}`",
             "* Pool: `MaxPool(2x2, s2)` on uint8 vs golden `pool{i}`; cv2: `cv2.dilate` 2x2 + subsample",
             "* Requant: golden.requant vs pure-Python int `(t + 2^(s-1)) >> s` and exact `Fraction` round-half-up", "",
             "| layer | A mism / elems | B mism / elems | pool mism / elems | cv2 pool mism | requant py / frac mism (checked) | max abs acc |",
             "|---|---|---|---|---|---|---|"]
    for k, v in res.items():
        pe = f"{v['pool_mismatch']} / {v['pool_elems']}" if v["pool_elems"] else "n/a"
        pc = str(v["pool_cv2_mismatch"]) if v["pool_elems"] else "n/a"
        lines.append(f"| {k} | {v['acc_mismatch']} / {v['acc_elems']} | {v['accB_mismatch']} / {v['accB_elems']} | "
                     f"{pe} | {pc} | {v['requant_py_mismatch']} / {v['requant_frac_mismatch']} ({v['requant_checked']}) | "
                     f"{v['acc_absmax']} |")
    lines += ["", f"Synthetic requant (random acc/bias/M0/shift incl. forced .5 ties, both clamp kinds): "
              f"{synth['mismatch']} mismatches in {synth['checked']} cases.", "",
              f"Negative control (one golden weight of L3 corrupted by 1 LSB, ONNX unchanged): "
              f"{ctrl} accumulator mismatches detected -> oracle is sensitive: {'yes' if ctrl > 0 else 'NO'}.", ""]
    e2e, rn = rsec["end_to_end"], rsec["negative_control"]
    lines += ["## Requant / ReLU / saturation in ONNX (section R)", "",
              "Integer ONNX ops only (opset 13): `ConvInteger -> Cast(int64) -> Add(bias) -> Mul(M0) -> "
              "Add(2^(s-1) + 2^62) -> Cast(uint64) -> BitShift(RIGHT, s) -> Cast(int64) -> Sub(2^(62-s)) -> "
              "Clip(lo, hi) -> Cast(uint8 | int16)`, then `MaxPool`. ONNX has no arithmetic right shift "
              "(BitShift is unsigned-only) and integer `Div` truncates toward zero, so the floor of the "
              "round-half-up shift is formed exactly with an offset: |t| < 2^47 so t + 2^62 >= 0, and 2^62 is "
              "a multiple of 2^s (s <= 47). No float op is involved anywhere.", "",
              "* R1: per layer, golden input tensor -> ONNX conv+requant(+pool) vs golden `act{i}` / `pool{i}`",
              f"* R2: the whole network as **one ONNX graph** (image -> int16 head; golden supplies only the image), "
              f"{e2e['scenes']} scenes: **{e2e['head_mismatch']} mismatches in {e2e['head_elems']} head values**",
              "* R3: the requant subgraph alone on synthetic accumulators (uniform |acc| < 2^20, small values, extremes, "
              "and exact .5 ties constructed per channel) vs `golden.requant`",
              f"* R4: negative control (golden M0 of L2 ch 3 lowered by 64, ONNX unchanged): {rn['mismatches_detected']} "
              f"act mismatches -> sensitive: {'yes' if rn['detected'] else 'NO'}", "",
              "| layer | R1 act mism / elems | R1 pool mism / elems | saturated at hi / clamped at lo (golden act) | R3 synth mism / checked (exact ties) |",
              "|---|---|---|---|---|"]
    for k, v in rsec["layers"].items():
        pe = f"{v['pool_mismatch']} / {v['pool_elems']}" if v["pool_elems"] else "n/a"
        lines.append(f"| {k} | {v['act_mismatch']} / {v['act_elems']} | {pe} | {v['act_saturated_hi']} / {v['act_clamped_lo']} | "
                     f"{v['synth_mismatch']} / {v['synth_checked']} ({v['synth_exact_ties']}) |")
    lines += ["", f"**Total mismatches: {total} -> {'PASS' if total == 0 else 'FAIL'}**", ""]
    with open(a.report + ".md", "w") as f:
        f.write("\n".join(lines))
    print("\n".join(lines))
    print(f"onnx_check: {secs[0]} s total (requant section {secs[1]} s)")
    if total or not neg["detected"] or not rsec["negative_control"]["detected"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
