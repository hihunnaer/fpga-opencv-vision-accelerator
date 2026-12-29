"""Gate: golden/int_ref.py == tf.lite.Interpreter(BUILTIN_REF) on every test image.

Also measures 'TFLite disagrees with itself': AUTO (XNNPACK) and
BUILTIN_WITHOUT_DEFAULT_DELEGATES vs BUILTIN_REF.
Writes build/golden/<net>_{ref,auto,nodel,intref}.npy, reports/tflite_equivalence.md,
reports/tflite_self_disagreement.md and reports/tflite_selfcheck.json. Exit 1 on any mismatch.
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
from compiler.tflite_parser import parse_tflite  # noqa: E402
from compiler.tflite_graph import parse_graph  # noqa: E402
from golden import int_ref  # noqa: E402

NETS = {"m": ("net_m.tflite", "mnist.npz"), "w": ("net_w.tflite", "wafer.npz"), "mw": ("net_mw.tflite", "mnist.npz"),
        "ds": ("net_ds.tflite", "mnist.npz"), "vit": ("net_vit.tflite", "mnist.npz"),
        "mbv2": ("net_mbv2.tflite", "shapes.npz"), "mbv3": ("net_mbv3.tflite", "shapes.npz")}
N_INTER = int(os.environ.get("N_INTER", "50"))
R = tf.lite.experimental.OpResolverType


def interp(blob, resolver, preserve=False):
    it = tf.lite.Interpreter(model_content=blob, experimental_op_resolver_type=resolver,
                             experimental_preserve_all_tensors=preserve)
    it.allocate_tensors()
    return it


def run(it, x_u8):
    ii = it.get_input_details()[0]["index"]
    oi = it.get_output_details()[0]["index"]
    out = np.zeros((len(x_u8), it.get_output_details()[0]["shape"][-1]), np.int64)
    for i in range(len(x_u8)):
        xi = (x_u8[i].astype(np.int16) - 128).astype(np.int8)
        it.set_tensor(ii, xi[None] if xi.ndim == 3 else xi[None, ..., None])   # v2.1: RGB HWC input
        it.invoke()
        out[i] = it.get_tensor(oi)[0]
    return out


def check(net):
    fn, dn = NETS[net]
    blob = open(os.path.join(ROOT, "models", fn), "rb").read()
    d = np.load(os.path.join(ROOT, "data", dn))
    x, y = d["x_test"], d["y_test"]
    graph = net in ("vit", "mbv2", "mbv3")
    if graph:   # v2.0: generic op graph (compiler/tflite_graph.py), every op output is an intermediate
        G = parse_graph(blob, v21=(net in ("mbv2", "mbv3")))
        layers = [dict(out_tensor=P["out"], op=P["op"]) for P in G["ops"]]
    else:
        prog = parse_tflite(blob)
        layers = prog["layers"]
    od = os.path.join(ROOT, "build", "golden")
    os.makedirs(od, exist_ok=True)

    ref = run(interp(blob, R.BUILTIN_REF), x)
    auto = run(interp(blob, R.AUTO), x)
    nodel = run(interp(blob, R.BUILTIN_WITHOUT_DEFAULT_DELEGATES), x)
    if graph:
        mine = np.stack([int_ref.run_graph(G, x[i]) for i in range(len(x))])
    else:
        mine = np.stack([int_ref.run_model(layers, x[i]) for i in range(len(x))])
    for k, v in dict(ref=ref, auto=auto, nodel=nodel, intref=mine).items():
        np.save(os.path.join(od, f"net_{net}_{k}.npy"), v)

    # intermediate tensors on the first N_INTER images
    itp = interp(blob, R.BUILTIN_REF, preserve=True)
    ii = itp.get_input_details()[0]["index"]
    inter_bad = 0
    inter_cmp = 0
    inter_elems = 0
    for i in range(min(N_INTER, len(x))):
        xi = (x[i].astype(np.int16) - 128).astype(np.int8)
        itp.set_tensor(ii, xi[None] if xi.ndim == 3 else xi[None, ..., None])
        itp.invoke()
        if graph:
            _, env = int_ref.run_graph(G, x[i], return_env=True)
            outs = [env[L["out_tensor"]] for L in layers]
        else:
            _, outs = int_ref.run_model(layers, x[i], return_all=True)
        for L, q in zip(layers, outs):
            t = itp.get_tensor(L["out_tensor"]).astype(np.int64).reshape(q.shape)
            inter_bad += int(np.count_nonzero(t != q))
            inter_elems += t.size
            inter_cmp += 1

    am = lambda a: a.argmax(1)  # noqa: E731
    res = dict(
        net=net, n_images=int(len(x)), n_logits=int(ref.size),
        intref_vs_ref_logit_mismatch=int(np.count_nonzero(mine != ref)),
        intref_vs_ref_class_mismatch=int(np.count_nonzero(am(mine) != am(ref))),
        inter_images=int(min(N_INTER, len(x))), inter_tensors=inter_cmp, inter_elements=inter_elems,
        inter_mismatch=inter_bad,
        auto_vs_ref_logits=int(np.count_nonzero(auto != ref)),
        auto_vs_ref_maxabs=int(np.abs(auto - ref).max()),
        auto_vs_ref_argmax=int(np.count_nonzero(am(auto) != am(ref))),
        nodel_vs_ref_logits=int(np.count_nonzero(nodel != ref)),
        nodel_vs_ref_maxabs=int(np.abs(nodel - ref).max()),
        nodel_vs_ref_argmax=int(np.count_nonzero(am(nodel) != am(ref))),
        ref_acc=float(np.mean(am(ref) == y)),
        ties=int(sum(int((r == r.max()).sum() > 1) for r in ref)),
    )
    return res


def main():
    nets = sys.argv[1:] or ["m", "w"]
    results = {n: check(n) for n in nets}
    os.makedirs(os.path.join(ROOT, "reports"), exist_ok=True)
    json.dump(dict(tensorflow=tf.__version__, results=results),
              open(os.path.join(ROOT, "reports", "tflite_selfcheck.json"), "w"), indent=2)
    names = {"m": "Net-M (MNIST)", "w": "Net-W (synthetic wafer)", "mw": "Net-M-wide 16-32-32 (MNIST, stretch)",
             "ds": "Net-DS depthwise-separable + residual ADD (MNIST, v1.4)",
             "vit": "Net-ViT tiny Vision Transformer (MNIST, v2.0)",
             "mbv2": "Net-MBV2 MobileNetV2 0.35 96x96 RGB (synthetic shapes, v2.1)",
             "mbv3": "Net-MBV3 MobileNetV3-Small 0.75 96x96 RGB (synthetic shapes, v2.2)"}
    with open(os.path.join(ROOT, "reports", "tflite_equivalence.md"), "w") as f:
        f.write(f"# int_ref vs TFLite BUILTIN_REF (tensorflow-cpu {tf.__version__})\n\n")
        f.write("| program | test images | logits compared | logit mismatches | class mismatches | intermediate tensors (images) | elements | mismatches | REF top-1 | tied maxima |\n|---|---|---|---|---|---|---|---|---|---|\n")
        for n, r in results.items():
            f.write(f"| {names[n]} | {r['n_images']} | {r['n_logits']} | {r['intref_vs_ref_logit_mismatch']} | "
                    f"{r['intref_vs_ref_class_mismatch']} | {r['inter_tensors']} ({r['inter_images']}) | {r['inter_elements']} | "
                    f"{r['inter_mismatch']} | {100*r['ref_acc']:.2f}% | {r['ties']} |\n")
    with open(os.path.join(ROOT, "reports", "tflite_self_disagreement.md"), "w") as f:
        f.write(f"# TFLite disagrees with itself (tensorflow-cpu {tf.__version__})\n\n")
        f.write("All logits compared against the BUILTIN_REF reference kernels.\n\n")
        f.write("| program | resolver | logits differing | max abs diff (LSB) | argmax changes |\n|---|---|---|---|---|\n")
        for n, r in results.items():
            f.write(f"| {names[n]} | AUTO (XNNPACK) | {r['auto_vs_ref_logits']} / {r['n_logits']} | {r['auto_vs_ref_maxabs']} | {r['auto_vs_ref_argmax']} |\n")
            f.write(f"| {names[n]} | BUILTIN_WITHOUT_DEFAULT_DELEGATES | {r['nodel_vs_ref_logits']} / {r['n_logits']} | {r['nodel_vs_ref_maxabs']} | {r['nodel_vs_ref_argmax']} |\n")
            f.write(f"| {names[n]} | golden/int_ref.py (this repo) | {r['intref_vs_ref_logit_mismatch']} / {r['n_logits']} | 0 | {r['intref_vs_ref_class_mismatch']} |\n")
    print(json.dumps(results, indent=1))
    bad = any(r["intref_vs_ref_logit_mismatch"] or r["inter_mismatch"] for r in results.values())
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
