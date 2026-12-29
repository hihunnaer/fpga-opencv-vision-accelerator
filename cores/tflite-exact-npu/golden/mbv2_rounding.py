"""v2.1: measure the TF 2.22 BUILTIN_REF integer arithmetic of every MobileNetV2 op class.

Same method as golden/vit_rounding.py: op-local (each op fed REF's own input tensors on real images, via
experimental_preserve_all_tensors) and one-op models cut out of the real flatbuffer driven with random int8
inputs, for both MultiplyByQuantizedMultiplier variants (0 = double SRDHM + RDPOT, 1 = single). The op classes
are CONV_2D (stem 3x3/2 SAME with 3 channels, 1x1 expand / project / head), DEPTHWISE_CONV_2D (3x3 stride 1 and
2, SAME), ADD, MEAN (global pool) and FULLY_CONNECTED; RELU6 clamping is part of the conv outputs.
Writes reports/mbv2_rounding.md / .json; exit 1 if the adopted modes (int_ref.VIT_ROUND) are not exact.

usage: python golden/mbv2_rounding.py [n_images] [n_random] [model]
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
from golden.vit_rounding import op_eval as vit_op_eval  # noqa: E402

CLASSES = ["CONV_2D", "DEPTHWISE_CONV_2D", "FULLY_CONNECTED", "MEAN", "ADD"]


def op_eval(P, get):
    if P["op"] == "DEPTHWISE_CONV_2D":
        return R.g_dwconv2d(get(P["x"]), P)
    if P["op"] in ("PAD", "PADV2"):
        return R.g_pad(get(P["x"]), P)
    return vit_op_eval(P, get)


def opkey(P):
    if P["op"] in ("CONV_2D", "DEPTHWISE_CONV_2D"):
        return f"{P['op']} k{P['w'].shape[1]} s{P['stride'][0]}"
    return P["op"]


def main():
    n_img = int(sys.argv[1]) if len(sys.argv) > 1 else 20
    n_rand = int(sys.argv[2]) if len(sys.argv) > 2 else 20
    model = sys.argv[3] if len(sys.argv) > 3 else os.path.join(ROOT, "models", "net_mbv2.tflite")
    blob = open(model, "rb").read()
    G = parse_graph(blob, v21=True)
    T = G["tensors"]
    x = np.load(os.path.join(ROOT, "data", "shapes.npz"))["x_test"]
    it = tf.lite.Interpreter(model_content=blob, experimental_preserve_all_tensors=True,
                             experimental_op_resolver_type=tf.lite.experimental.OpResolverType.BUILTIN_REF)
    it.allocate_tensors()
    ii = it.get_input_details()[0]["index"]
    res = {}
    saved = dict(R.VIT_ROUND)
    for mode in (0, 1):
        for c in CLASSES:
            R.VIT_ROUND[c] = mode
        bad, tot = {}, {}
        for i in range(n_img):
            it.set_tensor(ii, (x[i].astype(np.int16) - 128).astype(np.int8)[None])
            it.invoke()

            def get(t):
                return T[t]["data"].astype(np.int64) if T[t]["data"] is not None else it.get_tensor(t).astype(np.int64)
            for P in G["ops"]:
                y = np.asarray(op_eval(P, get)).reshape(P["out_shape"])
                ref = it.get_tensor(P["out"]).astype(np.int64)
                k = opkey(P)
                bad[k] = bad.get(k, 0) + int(np.count_nonzero(y != ref))
                tot[k] = tot.get(k, 0) + ref.size
        res[f"images_mode{mode}"] = dict(bad=bad, elements=tot)
    rng = np.random.default_rng(0)
    for mode in (0, 1):
        for c in CLASSES:
            R.VIT_ROUND[c] = mode
        bad, tot = {}, {}
        for P in G["ops"]:
            if P["op"] in ("RESHAPE",):
                continue
            it1 = tflite_oneop.interpreter(tflite_oneop.extract(blob, P["idx"]))
            det = it1.get_input_details()
            for r in range(n_rand):
                feeds = [rng.integers(-128, 128, d["shape"]).astype(np.int64) for d in det]
                if r % 4 == 1:
                    feeds = [rng.integers(-3, 4, d["shape"]).astype(np.int64) + rng.integers(-120, 120) for d in det]
                ref = tflite_oneop.run(it1, feeds)
                nonconst = []
                for t in P["ins"]:
                    if T[t]["data"] is None and t not in nonconst:
                        nonconst.append(t)
                fmap = dict(zip(nonconst, feeds))

                def get(t):
                    return fmap[t] if t in fmap else T[t]["data"].astype(np.int64)
                y = np.asarray(op_eval(P, get)).reshape(ref.shape)
                k = opkey(P)
                bad[k] = bad.get(k, 0) + int(np.count_nonzero(y != ref))
                tot[k] = tot.get(k, 0) + ref.size
        res[f"random_mode{mode}"] = dict(bad=bad, elements=tot)
    R.VIT_ROUND.update(saved)
    os.makedirs(os.path.join(ROOT, "reports"), exist_ok=True)
    json.dump(dict(tensorflow=tf.__version__, n_images=n_img, n_random=n_rand, adopted=saved, results=res,
                   model=os.path.relpath(model, ROOT)),
              open(os.path.join(ROOT, "reports", "mbv2_rounding.json"), "w"), indent=1)
    ops = sorted(set(res["images_mode0"]["bad"]) | set(res["random_mode0"]["bad"]))
    with open(os.path.join(ROOT, "reports", "mbv2_rounding.md"), "w") as f:
        f.write(f"# MobileNetV2 op arithmetic vs BUILTIN_REF (tensorflow-cpu {tf.__version__})\n\n"
                f"Op-local on {n_img} test images (each op fed REF's own inputs) and one-op models cut out of "
                f"`{os.path.relpath(model, ROOT)}` driven with random int8 inputs ({n_rand} draws per op). Mismatching "
                "output elements per MultiplyByQuantizedMultiplier rounding (double = SRDHM + RoundingDivideByPOT, "
                "single = one 64-bit rounding shift). Fused RELU6 clamps are included in the conv outputs.\n\n"
                "| op class | adopted | images: elements | double | single | random: elements | double | single |\n"
                "|---|---|---|---|---|---|---|---|\n")
        for o in ops:
            g = lambda k, kk: res[k][kk].get(o, "-")  # noqa: E731
            base = o.split(" ")[0]
            f.write(f"| {o} | {['double', 'single'][saved[base]] if base in saved else 'n/a'} | "
                    f"{g('images_mode0', 'elements')} | {g('images_mode0', 'bad')} | {g('images_mode1', 'bad')} | "
                    f"{g('random_mode0', 'elements')} | {g('random_mode0', 'bad')} | {g('random_mode1', 'bad')} |\n")
    ok = True
    for kind in ("images", "random"):
        for o in ops:
            m = saved.get(o.split(" ")[0], 0)
            if res[f"{kind}_mode{m}"]["bad"].get(o, 0):
                ok = False
                print("NOT EXACT:", kind, o, res[f"{kind}_mode{m}"]["bad"][o])
    jp = os.path.join(ROOT, "reports", "mbv2_rounding.json")
    j = json.load(open(jp))
    j["adopted_exact"] = ok
    json.dump(j, open(jp, "w"), indent=1)
    print(json.dumps(res))
    print("ADOPTED EXACT" if ok else "ADOPTED NOT EXACT")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
