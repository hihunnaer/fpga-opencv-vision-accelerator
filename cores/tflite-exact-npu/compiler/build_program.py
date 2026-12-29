"""Compile a .tflite into a Verilator program directory and verify the compiler with the
tiled executor.

usage: python -m compiler.build_program models/net_m.tflite data/mnist.npz build/prog_m [--readback 50]

Writes wsram/psram/desc hex, meta.json, images.bin, expected.bin (from golden/int_ref.py),
inter/ expected intermediate tensors, and reports the tiled-executor vs int_ref comparison
in <outdir>/tiled_check.json (exit 1 on any mismatch).
"""
import argparse
import json
import os
import sys

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from compiler.emit import compile_layers, tensor_to_words, write_program_dir  # noqa: E402
from compiler.tflite_parser import parse_tflite  # noqa: E402
from compiler.tiled_exec import Machine  # noqa: E402
from golden import int_ref  # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("tflite")
    ap.add_argument("data")
    ap.add_argument("outdir")
    ap.add_argument("--readback", type=int, default=50)
    ap.add_argument("--n", type=int, default=0, help="limit number of images (0 = all)")
    a = ap.parse_args()

    prog = parse_tflite(a.tflite)
    layers = prog["layers"]
    P = compile_layers(layers)
    meta_layers = write_program_dir(P, a.outdir)
    d = np.load(a.data)
    x, y = d["x_test"], d["y_test"]
    if a.n:
        x, y = x[:a.n], y[:a.n]
    H, W = x.shape[1:]
    ncls = int(layers[-1]["Cout"])
    os.makedirs(os.path.join(a.outdir, "inter"), exist_ok=True)
    x.astype(np.uint8).tofile(os.path.join(a.outdir, "images.bin"))
    exp = np.zeros((len(x), 1 + ncls), np.int8)
    labels = y.astype(np.int32)
    labels.tofile(os.path.join(a.outdir, "labels.bin"))

    mach = Machine(P.descs, P.wsram, P.psram)
    tiled_bad = 0
    inter_bad = 0
    inter_n = 0
    for i in range(len(x)):
        logits, outs = int_ref.run_model(layers, x[i], return_all=True)
        exp[i, 0] = int_ref.argmax_lowest(logits)
        exp[i, 1:] = logits
        mach.load_image(x[i])
        t = mach.run()
        tiled_bad += int(np.count_nonzero(t != logits))
        if i < a.readback:
            # per-layer: compare tiled executor bank contents with int_ref outputs, and emit expected files
            mach.load_image(x[i])
            for li, g in enumerate(P.geo):
                if g["dst"] == "RESULT":
                    continue
                mach.run(num_layers=li + 1)  # re-runs the prefix (deterministic)
                q = outs[li]
                buf, mask = tensor_to_words(int_ref.to_u8(q).reshape(g["Ho"], g["Wo"], -1))
                bank = mach.bank[{"A": 0, "B": 1}[g["dst"]]][g["dst_off"]:]
                got = bank[:len(buf) // 8].reshape(-1).astype(np.uint8)
                inter_bad += int(np.count_nonzero((got != buf) & (mask != 0)))
                inter_n += 1
                buf.tofile(os.path.join(a.outdir, "inter", f"img{i}_l{li}.bin"))
                if i == 0:
                    mask.tofile(os.path.join(a.outdir, "inter", f"mask_l{li}.bin"))
                mach.load_image(x[i])
    exp.tofile(os.path.join(a.outdir, "expected.bin"))
    meta = dict(source=os.path.relpath(a.tflite, ROOT), num_layers=len(P.geo), H=int(H), W=int(W),
                n_classes=ncls, n_images=int(len(x)), readback=int(min(a.readback, len(x))),
                wsram_words=len(P.wsram), psram_entries=len(P.psram), layers=meta_layers)
    json.dump(meta, open(os.path.join(a.outdir, "meta.json"), "w"), indent=1)
    chk = dict(n_images=int(len(x)), tiled_vs_intref_logit_mismatch=tiled_bad,
               inter_layers_checked=inter_n, inter_mismatch=inter_bad,
               intref_acc=float(np.mean(exp[:, 0] == y)), wsram_words=len(P.wsram),
               psram_entries=len(P.psram))
    json.dump(chk, open(os.path.join(a.outdir, "tiled_check.json"), "w"), indent=1)
    print(json.dumps(chk))
    sys.exit(1 if tiled_bad or inter_bad else 0)


if __name__ == "__main__":
    main()
