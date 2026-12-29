"""Per-layer quantization parameters and observed accumulator / partial-sum ranges
(all test images) -> reports/quant_stats.md. Used for the accumulator-bound argument."""
import os
import sys

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from compiler.tflite_parser import parse_tflite  # noqa: E402
from golden import int_ref  # noqa: E402

lines = ["# Quantization parameters and accumulator ranges (all 2,000 test images per program)\n",
         "| program | layer | op | Cin->Cout | K | M range | rs set | zp_out | max abs bias | max abs acc (observed) | bound K*255*127 |",
         "|---|---|---|---|---|---|---|---|---|---|---|"]
for net, dn in (("m", "mnist"), ("w", "wafer")):
    L = parse_tflite(os.path.join(ROOT, "models", f"net_{net}.tflite"))["layers"]
    x = np.load(os.path.join(ROOT, "data", f"{dn}.npz"))["x_test"]
    mx = [0] * len(L)
    for img in x:
        a = img.astype(np.int64)[..., None]
        for i, l in enumerate(L):
            if l["op"] == "CONV":
                q, acc = int_ref.conv3x3(a, l["w"], l["bias"], l["M"], l["rs"], l["pad"], l["zp_out"],
                                         l["act_min"], 0, return_acc=True)
                a = q + 128
            elif l["op"] == "POOL":
                a = int_ref.maxpool2(a)
                continue
            else:
                q, acc = int_ref.fc(a.reshape(-1), l["w"], l["bias"], l["M"], l["rs"], l["zp_out"],
                                    l["act_min"], 1, return_acc=True)
            mx[i] = max(mx[i], int(np.abs(acc).max()))
    for i, l in enumerate(L):
        if l["op"] == "POOL":
            continue
        K = 9 * l["Cin"] if l["op"] == "CONV" else l["Cin"]
        lines.append(f"| Net-{net.upper()} | {i} | {l['op']} | {l['Cin']}->{l['Cout']} | {K} | "
                     f"[{l['M'].min()}, {l['M'].max()}] | {sorted(set(l['rs'].tolist()))} | {l['zp_out']} | "
                     f"{int(np.abs(l['bias']).max())} | {mx[i]:,} | {K * 255 * 127:,} |")
open(os.path.join(ROOT, "reports", "quant_stats.md"), "w").write("\n".join(lines) + "\n")
print("\n".join(lines))
