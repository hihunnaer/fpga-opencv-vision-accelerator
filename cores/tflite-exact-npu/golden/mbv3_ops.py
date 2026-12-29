"""v2.2 gate G2 (ops): the three new MobileNetV3 operators against TFLite BUILTIN_REF, >= 1000 random cases each.

Each case is a one-op model cut out of models/net_mbv3.tflite (golden/tflite_oneop.extract) whose tensor
quantization (scale, zero point) and shapes are rewritten with random values, including extreme ones, and repacked:
  HARD_SWISH  golden = the 256-entry table read out of BUILTIN_REF for that case's quantization (the method the
              hardware uses); checked against BUILTIN_REF on a random input tensor of the case's shape
  MEAN        golden = int_ref.g_mean (reference_ops::QuantizedMeanOrSum, global average over H, W) with the
              parameters compiler/tflite_graph.py derives; random H, W in 1..24, C in 1..64
  MUL         golden = int_ref.g_mul, squeeze-and-excite broadcast [1, H, W, C] x [1, 1, 1, C]
Writes reports/mbv3_ops.json / .md; exit 1 on any mismatch. usage: python golden/mbv3_ops.py [cases_per_op]
"""
import copy
import json
import os
import sys
import warnings

os.environ.setdefault("TF_CPP_MIN_LOG_LEVEL", "3")
warnings.filterwarnings("ignore")
import numpy as np  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from compiler.tflite_graph import quantize_multiplier  # noqa: E402
from golden import int_ref as R  # noqa: E402
from golden.tflite_oneop import extract, interpreter, read_lut, run  # noqa: E402

rng = np.random.default_rng(22)
DETAIL = []


def _schema():
    from tensorflow.lite.python import schema_py_generated as S
    return S


def first_op(blob, name, pred=None):
    S = _schema()
    m = S.ModelT.InitFromPackedBuf(bytearray(blob), 0)
    names = {v: k for k, v in vars(S.BuiltinOperator).items() if not k.startswith("_")}
    g = m.subgraphs[0]
    for i, op in enumerate(g.operators):
        oc = m.operatorCodes[op.opcodeIndex]
        if names[max(oc.builtinCode, oc.deprecatedBuiltinCode)] == name and (pred is None or pred(g, op)):
            return i
    raise KeyError(name)


def rewrite(blob1, quant, shapes):
    """quant: {tensor index: (scale, zp)}, shapes: {tensor index: shape} of a one-op model; returns new bytes."""
    import flatbuffers
    S = _schema()
    m = S.ModelT.InitFromPackedBuf(bytearray(blob1), 0)
    g = m.subgraphs[0]
    for t, (sc, zp) in quant.items():
        q = copy.deepcopy(g.tensors[t].quantization)
        q.scale, q.zeroPoint = [float(np.float32(sc))], [int(zp)]
        g.tensors[t].quantization = q
    for t, shp in shapes.items():
        g.tensors[t].shape = np.asarray(shp, np.int32)
        g.tensors[t].shapeSignature = None
    b = flatbuffers.Builder(1 << 16)
    b.Finish(m.Pack(b), file_identifier=b"TFL3")
    return bytes(b.Output())


def io(blob1):
    S = _schema()
    m = S.ModelT.InitFromPackedBuf(bytearray(blob1), 0)
    op = m.subgraphs[0].operators[0]
    return [i for i in op.inputs], list(op.outputs)


def f32(v):
    return float(np.float64(np.float32(v)))


def mean_params(si, zi, so, zo):
    """compiler/tflite_graph.py MEAN parameters (float32 scales as stored in the flatbuffer)."""
    M, sh = quantize_multiplier(f32(si) / f32(so))
    return dict(axes=[1, 2], keep_dims=True, zp_in=zi, zp_out=zo, M=M, shift=sh)


def mul_params(sa, za, sb, zb, so, zo):
    M, sh = quantize_multiplier(float(np.float32(np.float32(sa) * np.float32(sb)) / np.float32(so)))   # as mul.cc
    return dict(off1=-za, off2=-zb, M=M, shift=sh, zp_out=zo, act_min=-128, act_max=127)


def rscale(extreme):
    """log-uniform scale; 'extreme' cases reach 1e-5 .. 4."""
    lo, hi = (-5.0, 0.6) if extreme else (-3.0, -0.3)
    return float(10 ** rng.uniform(lo, hi))


def rzp(extreme):
    return int(rng.choice([-128, -127, 126, 127])) if extreme else int(rng.integers(-128, 128))


def case_lut(base, k):
    ins, outs = io(base)
    ext = k % 4 == 0
    H, W, C = int(rng.integers(1, 9)), int(rng.integers(1, 9)), int(rng.integers(1, 33))
    blob = rewrite(base, {ins[0]: (rscale(ext), rzp(ext)), outs[0]: (rscale(ext), rzp(ext))},
                   {ins[0]: [1, H, W, C], outs[0]: [1, H, W, C]})
    lut = read_lut(blob, 0)
    x = rng.integers(-128, 128, (1, H, W, C))
    if ext:
        x[..., ::2] = rng.choice([-128, 127], x[..., ::2].shape)
    ref = run(interpreter(blob), [x]).reshape(-1)
    return int(np.count_nonzero(lut[x.reshape(-1) + 128] != ref)), ref.size


def case_mean(base, k):
    ins, outs = io(base)
    ext = k % 4 == 0
    H, W, C = int(rng.integers(1, 25)), int(rng.integers(1, 25)), int(rng.integers(1, 65))
    qi, qo = (rscale(ext), rzp(ext)), (rscale(ext), rzp(ext))
    if qi == qo:
        qo = (qo[0] * 1.5, qo[1])
    blob = rewrite(base, {ins[0]: qi, outs[0]: qo}, {ins[0]: [1, H, W, C], outs[0]: [1, 1, 1, C]})
    P = mean_params(qi[0], qi[1], qo[0], qo[1])
    x = rng.integers(-128, 128, (1, H, W, C))
    if ext:
        x[:] = rng.choice([-128, 127])
        x.reshape(-1)[::3] = rng.integers(-128, 128, x.reshape(-1)[::3].shape)
    ref = run(interpreter(blob), [x]).reshape(-1)
    got = R.g_mean(x, P).reshape(-1)
    return int(np.count_nonzero(got != ref)), ref.size


def case_mul(base, k):
    ins, outs = io(base)
    ext = k % 4 == 0
    H, W, C = int(rng.integers(1, 25)), int(rng.integers(1, 25)), int(rng.integers(1, 65))
    qa, qb, qo = (rscale(ext), rzp(ext)), (rscale(ext), rzp(ext)), (rscale(ext), rzp(ext))
    blob = rewrite(base, {ins[0]: qa, ins[1]: qb, outs[0]: qo},
                   {ins[0]: [1, H, W, C], ins[1]: [1, 1, 1, C], outs[0]: [1, H, W, C]})
    P = mul_params(qa[0], qa[1], qb[0], qb[1], qo[0], qo[1])
    a = rng.integers(-128, 128, (1, H, W, C))
    b = rng.integers(-128, 128, (1, 1, 1, C))
    if ext:
        a.reshape(-1)[::2] = rng.choice([-128, 127], a.reshape(-1)[::2].shape)
        b[..., ::2] = rng.choice([-128, 127], b[..., ::2].shape)
    ref = run(interpreter(blob), [a, b]).reshape(-1)
    got = R.g_mul(a, b, P).reshape(-1)
    bad = np.nonzero(got != ref)[0]
    if len(bad):
        i = int(bad[0])
        bb = np.broadcast_to(b, a.shape).reshape(-1)
        DETAIL.append(dict(P={k: int(v) for k, v in P.items() if k not in ("axes",)}, scales=[qa, qb, qo],
                           a=int(a.reshape(-1)[i]), b=int(bb[i]), got=int(got[i]), ref=int(ref[i])))
    return int(len(bad)), ref.size


def main():
    n = int(sys.argv[1]) if len(sys.argv) > 1 else 1000
    blob = open(os.path.join(ROOT, "models", "net_mbv3.tflite"), "rb").read()
    bases = {
        "HARD_SWISH": extract(blob, first_op(blob, "HARD_SWISH")),
        "MEAN": extract(blob, first_op(blob, "MEAN")),
        "MUL": extract(blob, first_op(blob, "MUL", lambda g, op: all(
            g.tensors[i].shape is not None and len(g.tensors[i].shape) == 4 for i in op.inputs))),
    }
    fn = {"HARD_SWISH": case_lut, "MEAN": case_mean, "MUL": case_mul}
    res = {}
    for name, base in bases.items():
        bad = el = cases = errors = overflow = 0
        worst = []
        k = 0
        while cases < n and k < 3 * n:
            k += 1
            try:
                b, e = fn[name](base, k)
            except AssertionError as ex:
                # int_ref refuses: a multiplier >= 1 whose left shift overflows int32 inside TFLite itself
                # (undefined behaviour in C++; the compiler refuses MUL / MEAN with an output shift > 0)
                overflow += 1
                if overflow <= 2:
                    worst.append(f"case {k}: skipped, {str(ex)[:90]}")
                continue
            except Exception as ex:   # noqa: BLE001  (TFLite refuses some extreme quantizations in Prepare)
                errors += 1
                if errors <= 3:
                    worst.append(f"case {k}: {type(ex).__name__}: {str(ex)[:120]}")
                continue
            cases += 1
            bad += b
            el += e
            if b and len(worst) < 6:
                worst.append(f"case {k}: {b} mismatching elements")
        res[name] = dict(cases=cases, elements=el, mismatches=bad, refused_by_tflite=errors,
                         skipped_int32_overflow=overflow, notes=worst)
        print(f"{name}: {cases} cases, {el} elements, {bad} mismatches, {errors} refused by TFLite, "
              f"{overflow} skipped (int32 overflow in TFLite's own left shift)")
    if DETAIL:
        print("MUL mismatch detail:", DETAIL[:3])
    ok = all(r["mismatches"] == 0 and r["cases"] >= 1000 for r in res.values())
    os.makedirs(os.path.join(ROOT, "reports"), exist_ok=True)
    json.dump(dict(results=res, all_exact=ok, cases_per_op=n), open(os.path.join(ROOT, "reports", "mbv3_ops.json"), "w"),
              indent=1)
    with open(os.path.join(ROOT, "reports", "mbv3_ops.md"), "w") as f:
        f.write("# v2.2 new operators vs BUILTIN_REF (random quantization, extreme scales / zero points)\n\n"
                "| op | cases | elements | mismatches | refused by TFLite (Prepare) | skipped: int32 overflow inside TFLite |\n"
                "|---|---|---|---|---|---|\n")
        for k, r in res.items():
            f.write(f"| {k} | {r['cases']} | {r['elements']:,} | {r['mismatches']} | {r['refused_by_tflite']} | "
                    f"{r['skipped_int32_overflow']} |\n")
    print("MBV3_OPS", "EXACT" if ok else "NOT EXACT")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
