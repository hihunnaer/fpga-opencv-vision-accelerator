"""Random-architecture model zoo: widen the 'RTL == TFLite REF' claim beyond the two trained nets.

For each seed: build a random Keras CNN inside the frozen op set (CONV3x3 SAME/VALID + ReLU,
MAXPOOL 2x2 incl. odd sizes, FLATTEN, 1-2 DENSE, 2..16 classes), random weights with random
non-zero biases (and some layers with tiny weights -> large shifts / huge int32 biases),
non-square inputs 6..28 px; convert with the SAME converter settings as models/train.py;
then check on 200 random full-range images:
    int_ref == BUILTIN_REF (logits + every intermediate tensor)
    tiled executor == int_ref  (via compiler.build_program)
and write build/zoo/<name>/ program dirs for the RTL run (tb/verilator/npu_sim --prog).
Models the compiler refuses (e.g. a converter-chosen shift sh > 0) are counted, not hidden.

usage: python golden/model_zoo.py [N_MODELS=10]
"""
import json
import os
import subprocess
import sys
import warnings

os.environ.setdefault("TF_CPP_MIN_LOG_LEVEL", "3")
warnings.filterwarnings("ignore")
import numpy as np  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import keras  # noqa: E402
import tensorflow as tf  # noqa: E402
from compiler.tflite_parser import UnsupportedModel, parse_tflite  # noqa: E402
from compiler.emit import CompileError, compile_layers  # noqa: E402
from golden import int_ref  # noqa: E402

R = tf.lite.experimental.OpResolverType
OUT = os.path.join(ROOT, "build", "zoo")
N_IMG = 200


def random_model(rng):
    H, W = int(rng.integers(6, 29)), int(rng.integers(6, 29))
    inp = keras.Input((H, W, 1), batch_size=1)
    x = inp
    h, w = H, W
    desc = [f"in {H}x{W}"]
    n_conv = int(rng.integers(1, 4))
    for i in range(n_conv):
        pad = "valid" if (rng.random() < 0.35 and h >= 5 and w >= 5) else "same"
        c = int(rng.integers(1, 33))
        conv = keras.layers.Conv2D(c, 3, padding=pad, activation="relu",
                                   bias_initializer=keras.initializers.RandomNormal(stddev=0.3))
        x = conv(x)
        if pad == "valid":
            h, w = h - 2, w - 2
        desc.append(f"conv{c}{'v' if pad == 'valid' else 's'}")
        if rng.random() < 0.7 and h >= 2 and w >= 2:
            x = keras.layers.MaxPooling2D(2)(x)
            h, w = h // 2, w // 2
            desc.append("pool")
    x = keras.layers.Flatten()(x)
    if rng.random() < 0.3:
        hid = int(rng.integers(4, 33))
        x = keras.layers.Dense(hid, activation="relu",
                               bias_initializer=keras.initializers.RandomNormal(stddev=0.3))(x)
        desc.append(f"fc{hid}r")
    ncls = int(rng.integers(2, 17))
    x = keras.layers.Dense(ncls, bias_initializer=keras.initializers.RandomNormal(stddev=0.3))(x)
    desc.append(f"fc{ncls}")
    m = keras.Model(inp, x)
    if rng.random() < 0.3:  # tiny weights in one layer -> large rs, relatively huge int32 bias
        L = [l for l in m.layers if l.get_weights()][int(rng.integers(0, n_conv))]
        wts = L.get_weights()
        L.set_weights([wts[0] * 1e-2] + wts[1:])
        desc.append("tiny-w")
    return m, (H, W), " ".join(desc)


def convert(m, shape, rng):
    conv = tf.lite.TFLiteConverter.from_keras_model(m)
    conv.optimizations = [tf.lite.Optimize.DEFAULT]
    rep = rng.integers(0, 256, (200,) + shape + (1,)).astype(np.float32) / 255.0
    rep[0], rep[1] = 0.0, 1.0

    def ds():
        for i in range(len(rep)):
            yield [rep[i:i + 1]]

    conv.representative_dataset = ds
    conv.target_spec.supported_ops = [tf.lite.OpsSet.TFLITE_BUILTINS_INT8]
    conv.inference_input_type = tf.int8
    conv.inference_output_type = tf.int8
    return conv.convert()


def images(rng, shape, n):
    x = rng.integers(0, 256, (n,) + shape).astype(np.uint8)
    x[0] = 0
    x[1] = 255
    for i in range(2, n, 5):  # smooth blobs, not only noise
        yy, xx = np.mgrid[0:shape[0], 0:shape[1]]
        cy, cx = rng.uniform(0, shape[0]), rng.uniform(0, shape[1])
        x[i] = np.clip(255 * np.exp(-((yy - cy) ** 2 + (xx - cx) ** 2) / rng.uniform(4, 40)), 0, 255).astype(np.uint8)
    return x


def main():
    n_models = int(sys.argv[1]) if len(sys.argv) > 1 else 10
    os.makedirs(OUT, exist_ok=True)
    rows, refused = [], []
    seed = 100
    while len(rows) < n_models and seed < 100 + 4 * n_models:
        seed += 1
        rng = np.random.default_rng(seed)
        keras.utils.set_random_seed(seed)
        m, shape, desc = random_model(rng)
        blob = convert(m, shape, rng)
        name = f"zoo_{seed}"
        try:
            prog = parse_tflite(blob)
            compile_layers(prog["layers"])
        except (UnsupportedModel, CompileError) as e:
            refused.append(dict(name=name, arch=desc, reason=str(e)))
            continue
        d = os.path.join(OUT, name)
        os.makedirs(d, exist_ok=True)
        open(os.path.join(d, "model.tflite"), "wb").write(blob)
        x = images(rng, shape, N_IMG)
        it = tf.lite.Interpreter(model_content=blob, experimental_op_resolver_type=R.BUILTIN_REF,
                                 experimental_preserve_all_tensors=True)
        it.allocate_tensors()
        ii, oi = it.get_input_details()[0]["index"], it.get_output_details()[0]["index"]
        layers = prog["layers"]
        ref = np.zeros((N_IMG, layers[-1]["Cout"]), np.int64)
        bad_logit = bad_inter = n_inter = 0
        for i in range(N_IMG):
            it.set_tensor(ii, (x[i].astype(np.int16) - 128).astype(np.int8)[None, ..., None])
            it.invoke()
            ref[i] = it.get_tensor(oi)[0]
            q, outs = int_ref.run_model(layers, x[i], return_all=True)
            bad_logit += int(np.count_nonzero(q != ref[i]))
            for L, t in zip(layers, outs):
                tt = it.get_tensor(L["out_tensor"]).astype(np.int64).reshape(t.shape)
                bad_inter += int(np.count_nonzero(tt != t))
                n_inter += 1
        np.save(os.path.join(d, "ref.npy"), ref)
        np.savez(os.path.join(d, "data.npz"), x_test=x, y_test=ref.argmax(1))
        r = subprocess.run([sys.executable, "-m", "compiler.build_program", os.path.join(d, "model.tflite"),
                            os.path.join(d, "data.npz"), os.path.join(d, "prog"), "--readback", "10"],
                           cwd=ROOT, capture_output=True, text=True)
        tiled = json.loads(r.stdout.strip().splitlines()[-1]) if r.stdout.strip() else {}
        rs = sorted({int(v) for L in layers if L["op"] != "POOL" for v in L["rs"]})
        rows.append(dict(name=name, arch=desc, layers=len(layers), classes=int(layers[-1]["Cout"]),
                         images=N_IMG, logits=int(ref.size), intref_vs_ref=bad_logit,
                         inter_tensors=n_inter, inter_mismatch=bad_inter,
                         tiled_vs_intref=tiled.get("tiled_vs_intref_logit_mismatch", -1) + tiled.get("inter_mismatch", 0),
                         rs_range=[min(rs), max(rs)],
                         max_abs_bias=int(max(np.abs(L["bias"]).max() for L in layers if L["op"] != "POOL"))))
        print(rows[-1], flush=True)
    json.dump(dict(models=rows, refused=refused), open(os.path.join(OUT, "zoo.json"), "w"), indent=1)
    bad = sum(r["intref_vs_ref"] + r["inter_mismatch"] + (r["tiled_vs_intref"] != 0) for r in rows)
    print(f"zoo: {len(rows)} models, {len(refused)} refused, golden mismatches {bad}")
    sys.exit(1 if bad or not rows else 0)


if __name__ == "__main__":
    main()
