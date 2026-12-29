"""v2.2 gate G1 (non-degeneracy) of models/net_mbv3.tflite on the TFLite BUILTIN_REF interpreter.

A MobileNetV3 quantized from random weights is degenerate (logit scale ~1e-8, the same output for every input),
and bit-exactness on such a model means nothing. On N test images (default 100):
  * distinct_logit_rows / N must be >= 90%
  * for every operator output tensor, the number of distinct int8 values taken over all N images must be >= 32
    (a tensor with fewer than 32 elements per image is judged over all its elements across the N images).
Writes reports/mbv3_health.json / .md (every layer's count); exit 1 if a criterion fails.
usage: python golden/mbv3_health.py [N]
"""
import json
import os
import sys
import warnings

os.environ.setdefault("TF_CPP_MIN_LOG_LEVEL", "3")
warnings.filterwarnings("ignore")
import numpy as np  # noqa: E402
import tensorflow as tf  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from compiler.tflite_graph import parse_graph  # noqa: E402


def main():
    n = int(sys.argv[1]) if len(sys.argv) > 1 else 100
    path = os.path.join(ROOT, "models", "net_mbv3.tflite")
    blob = open(path, "rb").read()
    G = parse_graph(blob, v21=True)
    x = np.load(os.path.join(ROOT, "data", "shapes.npz"))["x_test"][:n]
    it = tf.lite.Interpreter(model_content=blob, experimental_preserve_all_tensors=True,
                             experimental_op_resolver_type=tf.lite.experimental.OpResolverType.BUILTIN_REF)
    it.allocate_tensors()
    ii = it.get_input_details()[0]["index"]
    oi = it.get_output_details()[0]["index"]
    outs = [(P["idx"], P["op"], P["out"]) for P in G["ops"]]
    vals = {t: set() for _, _, t in outs}
    logits = []
    for i in range(n):
        it.set_tensor(ii, (x[i].astype(np.int16) - 128).astype(np.int8)[None])
        it.invoke()
        logits.append(tuple(int(v) for v in it.get_tensor(oi).reshape(-1)))
        for _, _, t in outs:
            vals[t].update(np.unique(it.get_tensor(t)).tolist())
    distinct = len(set(logits)) / n
    layers = [dict(op_index=k, op=op, tensor=int(t), shape=list(G["tensors"][t]["shape"]), distinct_int8=len(vals[t]))
              for k, op, t in outs]
    worst = min(L["distinct_int8"] for L in layers)
    ok = distinct >= 0.9 and worst >= 32
    res = dict(images=n, distinct_logit_rows=len(set(logits)), distinct_logit_fraction=distinct,
               min_distinct_int8_per_tensor=worst, ops=len(layers), passes=ok, layers=layers,
               output_scale=float(G["tensors"][G["output"]]["scale"][0]))
    os.makedirs(os.path.join(ROOT, "reports"), exist_ok=True)
    json.dump(res, open(os.path.join(ROOT, "reports", "mbv3_health.json"), "w"), indent=1)
    with open(os.path.join(ROOT, "reports", "mbv3_health.md"), "w") as f:
        f.write(f"# MobileNetV3-Small non-degeneracy (BUILTIN_REF, {n} test images)\n\n"
                f"* distinct logit vectors: {len(set(logits))} / {n} ({100 * distinct:.1f}%), criterion >= 90%\n"
                f"* fewest distinct int8 values in any operator output over the {n} images: {worst}, criterion >= 32\n"
                f"* output (logit) scale: {res['output_scale']:.4g}\n\n"
                "| op # | op | output shape | distinct int8 values |\n|---|---|---|---|\n")
        for L in layers:
            f.write(f"| {L['op_index']} | {L['op']} | {'x'.join(str(v) for v in L['shape'])} | {L['distinct_int8']} |\n")
    print(json.dumps({k: v for k, v in res.items() if k != "layers"}))
    print("MBV3_HEALTH", "PASS" if ok else "FAIL")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
