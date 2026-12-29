"""v1.4: measure which rounding TF 2.22 BUILTIN_REF uses for int8 ADD (and DEPTHWISE_CONV_2D).

ADD: random two-input Keras models (Add, optional fused ReLU) with random input/output ranges,
converted with the models/train.py converter settings; every (q1, q2) int8 pair (65,536
elements per model) is run through BUILTIN_REF and compared with golden/int_ref.add in
mode 0 (double rounding: SRDHM + RoundingDivideByPOT, MultiplyByQuantizedMultiplierSmallerThanOneExp)
and mode 1 (single rounding). DEPTHWISE: random 1-layer DW models, 20 random images each,
mode 0 vs 1. Writes reports/add_dw_rounding.md and exits 1 unless the contract mode (int_ref.
ADD_ROUND_MODE / DW_ROUND_MODE) has 0 mismatches.
"""
import os
import sys
import warnings

os.environ.setdefault("TF_CPP_MIN_LOG_LEVEL", "3")
warnings.filterwarnings("ignore")
import numpy as np  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import keras  # noqa: E402
import tensorflow as tf  # noqa: E402
from compiler.tflite_parser import parse_tflite, quantize_multiplier  # noqa: E402
from golden import int_ref  # noqa: E402

R = tf.lite.experimental.OpResolverType


def convert(model, rep):
    c = tf.lite.TFLiteConverter.from_keras_model(model)
    c.optimizations = [tf.lite.Optimize.DEFAULT]
    c.representative_dataset = rep
    c.target_spec.supported_ops = [tf.lite.OpsSet.TFLITE_BUILTINS_INT8]
    c.inference_input_type = tf.int8
    c.inference_output_type = tf.int8
    return c.convert()


def add_case(rng, k):
    r1, r2 = float(np.exp(rng.uniform(-3, 3))), float(np.exp(rng.uniform(-3, 3)))
    o1, o2 = rng.uniform(-1, 1) * r1, rng.uniform(-1, 1) * r2
    a = keras.Input((256, 256, 1), batch_size=1)
    b = keras.Input((256, 256, 1), batch_size=1)
    y = keras.layers.Add()([a, b])
    if k % 2:
        y = keras.layers.ReLU()(y)
    m = keras.Model([a, b], y)

    def rep():
        for _ in range(8):
            yield [(o1 + r1 * rng.uniform(-1, 1, (1, 256, 256, 1))).astype(np.float32),
                   (o2 + r2 * rng.uniform(-1, 1, (1, 256, 256, 1))).astype(np.float32)]
    blob = convert(m, rep)
    it = tf.lite.Interpreter(model_content=blob, experimental_op_resolver_type=R.BUILTIN_REF)
    it.allocate_tensors()
    ins = it.get_input_details()
    od = it.get_output_details()[0]
    q1 = np.repeat(np.arange(-128, 128), 256).reshape(1, 256, 256, 1).astype(np.int8)
    q2 = np.tile(np.arange(-128, 128), 256).reshape(1, 256, 256, 1).astype(np.int8)
    # the Keras input order may differ from the tflite order: feed by shape order of details
    it.set_tensor(ins[0]["index"], q1)
    it.set_tensor(ins[1]["index"], q2)
    it.invoke()
    ref = it.get_tensor(od["index"]).astype(np.int64)
    (s1,), (z1,) = ins[0]["quantization_parameters"]["scales"], ins[0]["quantization_parameters"]["zero_points"]
    (s2,), (z2,) = ins[1]["quantization_parameters"]["scales"], ins[1]["quantization_parameters"]["zero_points"]
    (so,), (zo,) = od["quantization_parameters"]["scales"], od["quantization_parameters"]["zero_points"]
    # TFLite op input order (input1, input2) from the graph
    from tensorflow.lite.python import schema_py_generated as S
    g = S.ModelT.InitFromPackedBuf(bytearray(blob), 0).subgraphs[0]
    add_op = [op for op in g.operators if len(op.inputs) == 2][0]
    order = list(add_op.inputs)
    det = {d["index"]: (d, v) for d, v in ((ins[0], q1), (ins[1], q2))}
    (d1, v1), (d2, v2) = det[order[0]], det[order[1]]
    s1, z1 = float(np.float32(d1["quantization_parameters"]["scales"][0])), int(d1["quantization_parameters"]["zero_points"][0])
    s2, z2 = float(np.float32(d2["quantization_parameters"]["scales"][0])), int(d2["quantization_parameters"]["zero_points"][0])
    so, zo = float(np.float32(so)), int(zo)
    tm = 2.0 * max(s1, s2)
    M1, e1 = quantize_multiplier(s1 / tm)
    M2, e2 = quantize_multiplier(s2 / tm)
    Mo, eo = quantize_multiplier(tm / ((1 << 20) * so))
    P = dict(off1=-z1, M1=M1, rs1=-e1, off2=-z2, M2=M2, rs2=-e2, Mo=Mo, rso=-eo, zp_out=zo,
             act_min=max(zo, -128) if k % 2 else -128)
    a1 = v1.astype(np.int64) + 128
    a2 = v2.astype(np.int64) + 128
    bad = [int(np.count_nonzero(int_ref.add(a1, a2, P, mode) != ref)) for mode in (0, 1)]
    return dict(k=k, s1=s1, s2=s2, so=so, z1=z1, z2=z2, zo=zo, relu=k % 2, rso=-eo, n=int(ref.size),
                bad_double=bad[0], bad_single=bad[1])


def dw_case(rng, k):
    H, W, C = int(rng.integers(3, 15)), int(rng.integers(3, 15)), int(rng.integers(1, 20))
    pad = "same" if k % 2 else "valid"
    inp = keras.Input((H, W, 1), batch_size=1)
    x = keras.layers.Conv2D(C, 3, padding="same", activation="relu",
                            bias_initializer=keras.initializers.RandomNormal(stddev=0.3))(inp)
    x = keras.layers.DepthwiseConv2D(3, padding=pad, activation="relu",
                                     bias_initializer=keras.initializers.RandomNormal(stddev=0.3))(x)
    x = keras.layers.Flatten()(x)
    m = keras.Model(inp, keras.layers.Dense(4)(x))

    def rep():
        yield [np.zeros((1, H, W, 1), np.float32)]
        yield [np.ones((1, H, W, 1), np.float32)]
        for _ in range(16):
            yield [rng.uniform(0, 1, (1, H, W, 1)).astype(np.float32)]
    blob = convert(m, rep)
    layers = parse_tflite(blob)["layers"]
    it = tf.lite.Interpreter(model_content=blob, experimental_op_resolver_type=R.BUILTIN_REF,
                             experimental_preserve_all_tensors=True)
    it.allocate_tensors()
    ii = it.get_input_details()[0]["index"]
    dwl = [L for L in layers if L["op"] == "DW"][0]
    bad = [0, 0]
    n = 0
    for _ in range(20):
        img = rng.integers(0, 256, (H, W))
        it.set_tensor(ii, (img - 128).astype(np.int8)[None, ..., None])
        it.invoke()
        a = int_ref.to_u8(int_ref.conv3x3(img[..., None], layers[0]["w"], layers[0]["bias"], layers[0]["M"],
                                          layers[0]["rs"], layers[0]["pad"], layers[0]["zp_out"], layers[0]["act_min"]))
        ref = it.get_tensor(dwl["out_tensor"]).astype(np.int64)[0]
        for mode in (0, 1):
            q = int_ref.dwconv3x3(a, dwl["w"], dwl["bias"], dwl["M"], dwl["rs"], dwl["pad"], dwl["zp_out"],
                                  dwl["act_min"], mode)
            bad[mode] += int(np.count_nonzero(q != ref))
        n += ref.size
    return dict(k=k, H=H, W=W, C=C, pad=pad, n=n, bad_double=bad[0], bad_single=bad[1])


def main():
    rng = np.random.default_rng(14)
    keras.utils.set_random_seed(14)
    adds = [add_case(rng, k) for k in range(12)]
    dws = [dw_case(rng, k) for k in range(8)]
    os.makedirs(os.path.join(ROOT, "reports"), exist_ok=True)
    with open(os.path.join(ROOT, "reports", "add_dw_rounding.md"), "w") as f:
        f.write(f"# ADD / DEPTHWISE_CONV_2D rounding vs TFLite BUILTIN_REF (tensorflow-cpu {tf.__version__})\n\n")
        f.write("Mismatching int8 outputs of golden/int_ref with double rounding (SRDHM + RoundingDivideByPOT) "
                "and with single rounding.\n\n## ADD (every int8 pair (q1, q2), 65,536 elements per model)\n\n")
        f.write("| model | s1 | s2 | s_out | zp1 | zp2 | zp_out | ReLU | output rs | double | single |\n|---|---|---|---|---|---|---|---|---|---|---|\n")
        for r in adds:
            f.write(f"| {r['k']} | {r['s1']:.4g} | {r['s2']:.4g} | {r['so']:.4g} | {r['z1']} | {r['z2']} | {r['zo']} | "
                    f"{r['relu']} | {r['rso']} | {r['bad_double']} / {r['n']} | {r['bad_single']} / {r['n']} |\n")
        f.write("\n## DEPTHWISE_CONV_2D 3x3 (20 random images per model)\n\n| model | H x W x C | pad | double | single |\n|---|---|---|---|---|\n")
        for r in dws:
            f.write(f"| {r['k']} | {r['H']}x{r['W']}x{r['C']} | {r['pad']} | {r['bad_double']} / {r['n']} | {r['bad_single']} / {r['n']} |\n")
        ta = [sum(r[k] for r in adds) for k in ("bad_double", "bad_single")]
        td = [sum(r[k] for r in dws) for k in ("bad_double", "bad_single")]
        f.write(f"\nTotal ADD: double {ta[0]}, single {ta[1]}. Total DW: double {td[0]}, single {td[1]}.\n")
    print("ADD double/single", ta, "DW double/single", td)
    ok = ta[int_ref.ADD_ROUND_MODE] == 0 and td[int_ref.DW_ROUND_MODE] == 0
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
