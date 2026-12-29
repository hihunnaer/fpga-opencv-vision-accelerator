"""v2.2 stretch 1: LOGISTIC and TANH by the table method, >= 1000 random cases each against BUILTIN_REF.

A one-op int8 model of each op is converted once from keras (Activation sigmoid / tanh). Each case rewrites the
input quantization (random scale incl. extremes, random zero point) and the shape, reads the 256-entry table out
of BUILTIN_REF (golden/tflite_oneop.read_lut, the same mechanism as HARD_SWISH / GELU) and checks the table lookup
against BUILTIN_REF on a random tensor. TFLite fixes the output quantization of int8 LOGISTIC (1/256, -128) and
TANH (1/128, 0), so only the input side is randomized. Writes reports/lut_ops_stretch.json; exit 1 on a mismatch.
"""
import json
import os
import sys
import warnings

os.environ.setdefault("TF_CPP_MIN_LOG_LEVEL", "3")
warnings.filterwarnings("ignore")
import numpy as np  # noqa: E402
import tensorflow as tf  # noqa: E402
import keras  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from golden.mbv3_ops import io, rewrite, rscale, rzp  # noqa: E402
from golden import mbv3_ops  # noqa: E402
from golden.tflite_oneop import interpreter, read_lut, run  # noqa: E402


def one_op(act):
    keras.utils.set_random_seed(0)
    inp = keras.Input((4, 4, 8), batch_size=1)
    m = keras.Model(inp, keras.layers.Activation(act)(inp))
    rep = np.random.default_rng(0).normal(0, 2, (64, 4, 4, 8)).astype(np.float32)
    c = tf.lite.TFLiteConverter.from_keras_model(m)
    c.optimizations = [tf.lite.Optimize.DEFAULT]
    c.representative_dataset = lambda: ([rep[i:i + 1]] for i in range(len(rep)))
    c.target_spec.supported_ops = [tf.lite.OpsSet.TFLITE_BUILTINS_INT8]
    c.inference_input_type = tf.int8
    c.inference_output_type = tf.int8
    return c.convert()


def main():
    n = int(sys.argv[1]) if len(sys.argv) > 1 else 1000
    rng = np.random.default_rng(23)
    mbv3_ops.rng = rng
    res = {}
    for name, act in (("LOGISTIC", "sigmoid"), ("TANH", "tanh")):
        base = one_op(act)
        ins, outs = io(base)
        cases = bad = el = refused = k = 0
        while cases < n and k < 3 * n:
            k += 1
            ext = k % 4 == 0
            H, W, C = int(rng.integers(1, 9)), int(rng.integers(1, 9)), int(rng.integers(1, 33))
            blob = rewrite(base, {ins[0]: (rscale(ext), rzp(ext))}, {ins[0]: [1, H, W, C], outs[0]: [1, H, W, C]})
            try:
                lut = read_lut(blob, 0)
                x = rng.integers(-128, 128, (1, H, W, C))
                ref = run(interpreter(blob), [x]).reshape(-1)
            except Exception:  # noqa: BLE001  (TFLite Prepare refuses some quantizations)
                refused += 1
                continue
            cases += 1
            el += ref.size
            bad += int(np.count_nonzero(lut[x.reshape(-1) + 128] != ref))
        res[name] = dict(cases=cases, elements=el, mismatches=bad, refused_by_tflite=refused)
        print(f"{name}: {cases} cases, {el} elements, {bad} mismatches, {refused} refused by TFLite")
    ok = all(r["cases"] >= n and r["mismatches"] == 0 for r in res.values())
    json.dump(dict(results=res, all_exact=ok), open(os.path.join(ROOT, "reports", "lut_ops_stretch.json"), "w"),
              indent=1)
    print("LUT_OPS_STRETCH", "EXACT" if ok else "NOT EXACT")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
