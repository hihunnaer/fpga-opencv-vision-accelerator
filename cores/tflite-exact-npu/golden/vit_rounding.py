"""v2.0: measure the TF 2.22 BUILTIN_REF integer arithmetic of every Net-ViT op class.

Op-local check: each operator of models/net_vit.tflite is fed the BUILTIN_REF values of its own input tensors
(experimental_preserve_all_tensors) and its int_ref output is compared with REF's output tensor, for both
MultiplyByQuantizedMultiplier rounding variants (0 = double SRDHM + RDPOT, 1 = single). Then every binary/
reduction op is also cut out as a one-op model (golden/tflite_oneop.py) and driven with random full-range int8
inputs. Writes reports/vit_rounding.md / .json. Exit 1 if the adopted modes (int_ref.VIT_ROUND) are not exact.

usage: python golden/vit_rounding.py [n_images] [n_random]
"""
import json
import os
import sys
import warnings

os.environ.setdefault("TF_CPP_MIN_LOG_LEVEL", "3")
warnings.filterwarnings("ignore")
import numpy as np  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import tensorflow as tf  # noqa: E402
from compiler.tflite_graph import parse_graph  # noqa: E402
from golden import int_ref as R  # noqa: E402
from golden import tflite_oneop  # noqa: E402

CLASSES = ["CONV_2D", "FULLY_CONNECTED", "BATCH_MATMUL", "MUL", "MEAN", "ADD", "SUB"]


def op_eval(P, get):
    op = P["op"]
    if op == "CONV_2D":
        return R.g_conv2d(get(P["x"]), P)
    if op == "FULLY_CONNECTED":
        return R.g_fc(get(P["x"]), P)
    if op == "BATCH_MATMUL":
        return R.g_batch_matmul(get(P["a"]), get(P["b"]), P)
    if op in ("ADD", "SUB"):
        return R.g_addsub(get(P["a"]), get(P["b"]), P, sub=op == "SUB")
    if op == "MUL":
        return R.g_mul(get(P["a"]), get(P["b"]), P)
    if op == "MEAN":
        return R.g_mean(get(P["x"]), P)
    if op == "SOFTMAX":
        return R.g_softmax(get(P["x"]), P)
    if op in ("GELU", "RSQRT"):
        return R.g_lut(get(P["x"]), P["lut"])
    if op == "RESHAPE":
        return get(P["x"])
    if op == "TRANSPOSE":
        return np.transpose(get(P["x"]), P["perm"])
    raise ValueError(op)


def main():
    n_img = int(sys.argv[1]) if len(sys.argv) > 1 else 50
    n_rand = int(sys.argv[2]) if len(sys.argv) > 2 else 200
    blob = open(os.path.join(ROOT, "models", "net_vit.tflite"), "rb").read()
    G = parse_graph(blob)
    T = G["tensors"]
    x = np.load(os.path.join(ROOT, "data", "mnist.npz"))["x_test"]
    it = tf.lite.Interpreter(model_content=blob, experimental_preserve_all_tensors=True,
                             experimental_op_resolver_type=tf.lite.experimental.OpResolverType.BUILTIN_REF)
    it.allocate_tensors()
    ii = it.get_input_details()[0]["index"]
    # mismatching elements per (op class, mode), op-local on real images
    res = {}
    saved = dict(R.VIT_ROUND)
    for mode in (0, 1):
        for c in CLASSES:
            R.VIT_ROUND[c] = mode
        bad = {}
        tot = {}
        for i in range(n_img):
            it.set_tensor(ii, (x[i].astype(np.int16) - 128).astype(np.int8)[None, ..., None])
            it.invoke()

            def get(t):
                return T[t]["data"].astype(np.int64) if T[t]["data"] is not None else it.get_tensor(t).astype(np.int64)
            for P in G["ops"]:
                y = np.asarray(op_eval(P, get)).reshape(P["out_shape"])
                ref = it.get_tensor(P["out"]).astype(np.int64)
                bad[P["op"]] = bad.get(P["op"], 0) + int(np.count_nonzero(y != ref))
                tot[P["op"]] = tot.get(P["op"], 0) + ref.size
        res[f"images_mode{mode}"] = dict(bad=bad, elements=tot)
    # random full-range inputs on one-op models
    rng = np.random.default_rng(0)
    for mode in (0, 1):
        for c in CLASSES:
            R.VIT_ROUND[c] = mode
        bad, tot = {}, {}
        for P in G["ops"]:
            if P["op"] in ("RESHAPE", "TRANSPOSE"):
                continue
            it1 = tflite_oneop.interpreter(tflite_oneop.extract(blob, P["idx"]))
            det = it1.get_input_details()
            for r in range(n_rand if P["op"] not in ("CONV_2D",) else 20):
                feeds = [rng.integers(-128, 128, d["shape"]).astype(np.int64) for d in det]
                if r % 4 == 1:   # narrow ranges to exercise small differences / ties
                    feeds = [rng.integers(-3, 4, d["shape"]).astype(np.int64) + rng.integers(-120, 120) for d in det]
                ref = tflite_oneop.run(it1, feeds)
                # map one-op model inputs back to the original tensor indices (same order as non-const op inputs)
                nonconst = []
                for t in P["ins"]:
                    if T[t]["data"] is None and t not in nonconst:
                        nonconst.append(t)
                fmap = dict(zip(nonconst, feeds))

                def get(t):
                    return fmap[t] if t in fmap else T[t]["data"].astype(np.int64)
                y = np.asarray(op_eval(P, get)).reshape(ref.shape)
                bad[P["op"]] = bad.get(P["op"], 0) + int(np.count_nonzero(y != ref))
                tot[P["op"]] = tot.get(P["op"], 0) + ref.size
        res[f"random_mode{mode}"] = dict(bad=bad, elements=tot)
    R.VIT_ROUND.update(saved)
    os.makedirs(os.path.join(ROOT, "reports"), exist_ok=True)
    json.dump(dict(tensorflow=tf.__version__, n_images=n_img, n_random=n_rand, adopted=saved, results=res),
              open(os.path.join(ROOT, "reports", "vit_rounding.json"), "w"), indent=1)
    print(json.dumps(res, indent=1))
    ops = sorted(set(res["images_mode0"]["bad"]) | set(res["random_mode0"]["bad"]))
    with open(os.path.join(ROOT, "reports", "vit_rounding.md"), "w") as f:
        f.write(f"# Net-ViT op arithmetic vs BUILTIN_REF (tensorflow-cpu {tf.__version__})\n\n"
                f"Op-local: every op is fed REF's own input tensors ({n_img} test images), and one-op models cut out of "
                f"the real flatbuffer are driven with random int8 inputs ({n_rand} draws per op, 20 for CONV_2D). "
                "Mismatching output elements per rounding variant of MultiplyByQuantizedMultiplier "
                "(double = SRDHM + RoundingDivideByPOT, single = one 64-bit rounding shift). "
                "SOFTMAX / GELU / RSQRT do not use it (gemmlowp fixed point and interpreter LUTs).\n\n"
                "| op | adopted | images: elements | double | single | random: elements | double | single |\n"
                "|---|---|---|---|---|---|---|---|\n")
        for o in ops:
            g = lambda k, kk: res[k][kk].get(o, "-")  # noqa: E731
            f.write(f"| {o} | {['double', 'single'][saved[o]] if o in saved else 'n/a'} | {g('images_mode0', 'elements')} | "
                    f"{g('images_mode0', 'bad')} | {g('images_mode1', 'bad')} | {g('random_mode0', 'elements')} | "
                    f"{g('random_mode0', 'bad')} | {g('random_mode1', 'bad')} |\n")
    ok = True
    for kind in ("images", "random"):
        for o in ops:
            m = saved.get(o, 0)
            if res[f"{kind}_mode{m}"]["bad"].get(o, 0):
                ok = False
    print("ADOPTED EXACT" if ok else "ADOPTED NOT EXACT")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
