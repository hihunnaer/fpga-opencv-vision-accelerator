"""Negative controls for the integer contract: swap the rounding mode per op type and use
float32 instead of float64 for the effective scale, then count logit mismatches vs BUILTIN_REF.
Shows the equivalence gate is sensitive to exactly the details it claims to pin down.
Writes reports/rounding_ablation.md.
"""
import os
import sys

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from compiler.tflite_parser import parse_tflite, quantize_multiplier  # noqa: E402
from golden import int_ref  # noqa: E402


def run(layers, x, conv_mode, fc_mode):
    out = []
    for img in x:
        a = img.astype(np.int64)[..., None]
        for L in layers:
            if L["op"] == "CONV":
                a = int_ref.to_u8(int_ref.conv3x3(a, L["w"], L["bias"], L["M"], L["rs"], L["pad"],
                                                  L["zp_out"], L["act_min"], conv_mode))
            elif L["op"] == "POOL":
                a = int_ref.maxpool2(a)
            else:
                q = int_ref.fc(a.reshape(-1), L["w"], L["bias"], L["M"], L["rs"], L["zp_out"], L["act_min"], fc_mode)
        out.append(q)
    return np.stack(out)


def f32_layers(layers):
    out = []
    for L in layers:
        L = dict(L)
        if L["op"] in ("CONV", "FC"):
            Ms, rs = [], []
            for c in range(len(L["M"])):
                real = float(np.float32(L["s_in"]) * np.float32(L["s_w"][c]) / np.float32(L["s_out"]))
                m, sh = quantize_multiplier(real)
                Ms.append(m)
                rs.append(-sh)
            L["M"], L["rs"] = np.array(Ms), np.array(rs)
        out.append(L)
    return out


def main():
    rows = []
    for net, dn in (("m", "mnist"), ("w", "wafer")):
        layers = parse_tflite(os.path.join(ROOT, "models", f"net_{net}.tflite"))["layers"]
        x = np.load(os.path.join(ROOT, "data", f"{dn}.npz"))["x_test"]
        ref = np.load(os.path.join(ROOT, "build", "golden", f"net_{net}_ref.npy"))
        for name, lay, cm, fm in [("contract: CONV double, FC single, float64 scale", layers, 0, 1),
                                  ("CONV single rounding", layers, 1, 1),
                                  ("FC double rounding", layers, 0, 0),
                                  ("both swapped", layers, 1, 0),
                                  ("float32 effective scale", f32_layers(layers), 0, 1)]:
            got = run(lay, x, cm, fm)
            rows.append((net, name, int(np.count_nonzero(got != ref)), ref.size,
                         int(np.count_nonzero(got.argmax(1) != ref.argmax(1)))))
            print(rows[-1])
    with open(os.path.join(ROOT, "reports", "rounding_ablation.md"), "w") as f:
        f.write("# Rounding ablation (logits vs TFLite BUILTIN_REF, all test images)\n\n")
        f.write("| program | variant | mismatching logits | argmax changes |\n|---|---|---|---|\n")
        for net, name, bad, n, am in rows:
            f.write(f"| Net-{net.upper()} | {name} | {bad} / {n} | {am} |\n")


if __name__ == "__main__":
    main()
