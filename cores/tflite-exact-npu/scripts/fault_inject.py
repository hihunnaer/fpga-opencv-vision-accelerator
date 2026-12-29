"""Stretch: functional-safety experiment. Inject weight-SRAM bit flips and measure the RTL accuracy drop.

The flipped weight image is loaded through the AXI4-Lite memory window by the unchanged Verilator
harness (i.e. the RTL computes with the corrupted WSRAM). Per trial: K random weight bytes of
Net-M get one bit flipped, either the sign bit (bit 7) or the LSB (bit 0); 200 test images.
Writes reports/fault_injection.md / .json. usage: python scripts/fault_inject.py [TRIALS=100] [K=8]
"""
import json
import os
import shutil
import subprocess
import sys

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
VAR = os.environ.get("NPU_VARIANT", "B")
SFX = "_b" if VAR == "B" else ""
SIM = os.path.join(ROOT, "build", "verilator" + SFX, "npu_sim")
SRC = os.path.join(ROOT, "build", f"prog_m{SFX}")
WORK = os.path.join(ROOT, "build", "fault")
N_IMG = 200


def main():
    trials = int(sys.argv[1]) if len(sys.argv) > 1 else 100
    k = int(sys.argv[2]) if len(sys.argv) > 2 else 8
    os.makedirs(WORK, exist_ok=True)
    meta = json.load(open(os.path.join(SRC, "meta.json")))
    words = [int(l, 16) for l in open(os.path.join(SRC, "wsram.hex"))]
    labels = np.fromfile(os.path.join(SRC, "labels.bin"), np.int32)[:N_IMG]
    ncls = meta["n_classes"]
    # only bytes that hold real weights (non-zero in the clean image are a safe superset proxy)
    real = [(w, b) for w, v in enumerate(words) for b in range(8) if (v >> (8 * b)) & 0xFF]
    rng = np.random.default_rng(2026)

    def run(wimg, tag):
        d = os.path.join(WORK, tag)
        os.makedirs(d, exist_ok=True)
        for f in ("psram.hex", "desc.hex"):
            shutil.copy(os.path.join(SRC, f), d)
        with open(os.path.join(d, "wsram.hex"), "w") as fh:
            fh.writelines(f"{v:016x}\n" for v in wimg)
        np.fromfile(os.path.join(SRC, "images.bin"), np.uint8)[:N_IMG * 784].tofile(os.path.join(d, "images.bin"))
        np.fromfile(os.path.join(SRC, "expected.bin"), np.int8)[:N_IMG * (1 + ncls)].tofile(os.path.join(d, "expected.bin"))
        m = dict(meta, n_images=N_IMG, readback=0)
        json.dump(m, open(os.path.join(d, "meta.json"), "w"))
        subprocess.run([SIM, "--variant", VAR, "--prog", d, "--seed", "7", "--quiet",
                        "--result-json", os.path.join(d, "r.json")], capture_output=True)
        out = np.fromfile(os.path.join(WORK, f"{tag}_rtl_out.bin"), np.int8).reshape(N_IMG, 1 + ncls)
        return float(np.mean(out[:, 0] == labels))

    base = run(words, "clean")
    res = {"sign": [], "lsb": []}
    for t in range(trials):
        picks = [real[i] for i in rng.choice(len(real), k, replace=False)]
        for kind, bit in (("sign", 7), ("lsb", 0)):
            w = list(words)
            for wi, b in picks:
                w[wi] ^= 1 << (8 * b + bit)
            res[kind].append(run(w, f"t_{kind}"))
    summ = {kind: dict(mean=float(np.mean(v)), min=float(np.min(v)), max_drop_pts=100 * (base - float(np.min(v))),
                       mean_drop_pts=100 * (base - float(np.mean(v))),
                       trials_with_any_drop=int(sum(a < base for a in v))) for kind, v in res.items()}
    json.dump(dict(variant=VAR, trials=trials, flips_per_trial=k, images=N_IMG, clean_acc=base, results=summ,
                   raw=res), open(os.path.join(ROOT, "reports", "fault_injection.json"), "w"), indent=1)
    with open(os.path.join(ROOT, "reports", "fault_injection.md"), "w") as f:
        f.write(f"# Weight-SRAM bit-flip injection (Net-M, RTL Variant {VAR}, loaded over AXI4-Lite)\n\n")
        f.write(f"{trials} trials x {N_IMG} test images; each trial flips the same {k} random weight bytes "
                f"either at bit 7 (sign) or bit 0 (LSB). Clean accuracy on these images: {100 * base:.2f}%.\n\n")
        f.write("| flipped bit | mean accuracy | worst trial | mean drop (pts) | worst drop (pts) | trials with any drop |\n|---|---|---|---|---|---|\n")
        for kind in ("sign", "lsb"):
            s = summ[kind]
            f.write(f"| {'bit 7 (sign)' if kind == 'sign' else 'bit 0 (LSB)'} | {100 * s['mean']:.2f}% | {100 * s['min']:.2f}% | "
                    f"{s['mean_drop_pts']:.2f} | {s['max_drop_pts']:.2f} | {s['trials_with_any_drop']} / {trials} |\n")
        f.write("\nA sign-bit flip in two's complement changes a weight by 128 (e.g. +3 -> -125), an LSB flip by 1. "
                "Per-word parity (1 bit per 64-bit WSRAM word, detect-only) would flag every single flip; "
                "SEC-DED (8 bits / 64) would correct it — the table is the argument for spending that EBR width.\n")
    print(json.dumps(summ, indent=1))


if __name__ == "__main__":
    main()
