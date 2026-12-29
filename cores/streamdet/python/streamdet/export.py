"""Export the QAT checkpoint to the golden integer format + choose THRESH on the validation scenes.

  PYTHONPATH=python python3 -m streamdet.export [--ckpt model/streamdet_qat.pt]

Requant maths (per layer l, output channel c):
  real   y = (sum w*x + b) / s_out          with w = s_w[c]*w_int, x = s_in*x_int
           = (acc + b/(s_in*s_w[c])) * M,    M = s_in*s_w[c]/s_out
  int    bias = rnd(b / (s_in*s_w[c])),  shift = largest s<=47 with rnd(M*2^s) <= 65535,
         M0 = rnd(M*2^s)  (in [32768,65535] whenever s<47),  y = ((acc+bias)*M0 + 2^(s-1)) >> s
"""
from __future__ import annotations

import argparse
import json
import math
import os
import time

import numpy as np
import torch

from . import data as D
from . import golden
from . import metrics as MT
from .model import LOGIT_SCALE, NUM_CLASSES, SIZE_SCALE, SPECS, SPECS_V1, StreamDet

CLASS_NAMES = [str(i) for i in range(10)]


def choose_shift(M: float):
    s = int(math.floor(math.log2(65535.5 / M)))
    s = max(1, min(47, s))
    while s > 1 and math.floor(M * 2 ** s + 0.5) > 65535:
        s -= 1
    m0 = int(math.floor(M * 2 ** s + 0.5))
    assert 1 <= m0 <= 65535, (M, s, m0)
    return m0, s


def load_ckpt(path):
    ck = torch.load(path, map_location="cpu", weights_only=False)
    specs = ck.get("specs")
    if specs is None and ck["state"]["layers.4.conv.weight"].shape[0] == SPECS_V1[-1][1]:
        specs = SPECS_V1          # default network trained before v2.2 (12-channel head)
    model = StreamDet(wmax=ck["wmax"], specs=specs)
    model.load_state_dict(ck["state"])
    model.mode = "exact"
    model.eval()
    return model, ck


def choose_common_shift(Ms):
    """One shift for all channels of a layer (nano: the requant shift becomes wiring, docs/nano.md):
    the largest s for which every rnd(M*2^s) <= 65535; M0 of the other channels is then smaller
    than 32768 (fewer significant bits), never 0."""
    s = min(choose_shift(float(m))[1] for m in Ms)
    out = []
    for m in Ms:
        m0 = int(math.floor(float(m) * 2 ** s + 0.5))
        assert 1 <= m0 <= 65535, (m, s, m0)
        out.append((m0, s))
    return out


@torch.no_grad()
def to_int(model, common_shift=False):
    out, info = {}, []
    s_in = 1.0 / 255.0
    for i, l in enumerate(model.layers, start=1):
        sw = l.w_scale()  # float32, identical computation as in training
        w_int = torch.clamp(torch.floor(l.conv.weight / sw[:, None, None, None] + 0.5), -l.wmax, l.wmax)
        sw = sw.double().numpy()
        b = l.conv.bias.double().numpy()
        if l.kind == "u8":
            s_out = np.full(len(sw), float(l.s_out))
        else:
            s_out = l.s_head.double().numpy()
        g = s_in * sw
        bias = np.floor(b / g + 0.5).astype(np.int64)
        M = g / s_out
        ms = choose_common_shift(M) if common_shift else [choose_shift(float(m)) for m in M]
        out[f"w{i}"] = w_int.numpy().astype(np.int8)
        out[f"b{i}"] = bias.astype(np.int32)
        out[f"m{i}"] = np.array([m for m, _ in ms], np.uint16)
        out[f"s{i}"] = np.array([s for _, s in ms], np.uint8)
        info.append(dict(layer=f"L{i}", s_in=s_in, s_out=s_out.tolist(), s_w=sw.tolist(), M=M.tolist(),
                         M0=[m for m, _ in ms], shift=[s for _, s in ms],
                         M_rel_err_max=float(np.max(np.abs(np.array([m / 2 ** s for m, s in ms]) / M - 1)))))
        if l.kind == "u8":
            s_in = float(l.s_out)
    if [tuple(x) for x in model.specs] not in ([tuple(x) for x in SPECS], [tuple(x) for x in SPECS_V1]):
        out["arch"] = golden.arch_array([(f"L{i}", *x) for i, x in enumerate(model.specs, start=1)])
    return out, info


def attach_requant(model, qm):
    """Give each QConv the exported multiplier M0/2^shift (float64) -> 'exact' mode then mirrors
    golden.requant except for floating-point summation error in the conv."""
    for i, l in enumerate(model.layers, start=1):
        l.m_eff = torch.from_numpy(qm[f"m{i}"].astype(np.float64) / 2.0 ** qm[f"s{i}"].astype(np.float64))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--ckpt", default="model/streamdet_qat.pt")
    ap.add_argument("--out", default="model/streamdet_int")
    ap.add_argument("--procs", type=int, default=4)
    ap.add_argument("--common-shift", action="store_true",
                    help="one requant shift per layer (nano: constant shift in the RTL, docs/nano.md)")
    ap.add_argument("--data-prefix", default="",
                    help="validation set build/data/<prefix>val.npz for THRESH (e.g. 'shapes_', docs/shapes.md)")
    ap.add_argument("--channels", default=None,
                    help="comma list of input channels to keep from the validation pairs (single-channel "
                         "PCB baseline, docs/pcb.md); default all")
    a = ap.parse_args()
    t0 = time.time()
    model, ck = load_ckpt(a.ckpt)
    q, info = to_int(model, common_shift=a.common_shift)
    golden.save_model(a.out + ".npz", q)
    qm = golden.load_model(a.out + ".npz")
    # THRESH on the validation scenes (train digits, separate seed) -- never on the test set
    va = D.load(a.data_prefix + "val")
    if a.channels is not None:
        chs = [int(c) for c in a.channels.split(",")]
        va["images"] = va["images"][:, chs] if len(chs) > 1 else va["images"][:, chs[0]]
    heads = MT.run_int_heads(va["images"], qm, a.procs)
    gts = [MT.gt_list(va, i) for i in range(len(heads))]
    dets = [MT.peaks_fast(h, -32769) for h in heads]
    res = MT.sweep_thresh(dets, gts, np.arange(-4096, 4097))
    best_f1 = max(r[1] for r in res)
    ties = [r for r in res if r[1] >= best_f1 - 1e-12]
    th, f1, p, r = ties[len(ties) // 2]
    th = int(th)
    chk = MT.prf([golden.peaks(h, th) for h in heads[:100]], gts[:100])  # sanity: golden.peaks path
    chk2 = MT.prf([MT.peaks_fast(h, th) for h in heads[:100]], gts[:100])
    assert chk == chk2, (chk, chk2)
    meta = dict(
        format="golden.py integer model (w int8 [-W,W], b int32, m uint16 M0, s shift)",
        weight_range=int(ck["wmax"]),
        weight_bits=4 if ck["wmax"] <= 7 else 8,
        thresh=th,
        thresh_logit=th / LOGIT_SCALE,
        thresh_selection=dict(split=("val (1000 scenes from TRAIN digits, seed %d)" % D.SEEDS["val"]) if not a.data_prefix
                              else f"{a.data_prefix}val ({len(va['images'])} scenes, own seed)",
                              f1=f1, precision=p, recall=r, ties=[int(t[0]) for t in (ties[0], ties[-1])]),
        class_names=(__import__("streamdet.shapes", fromlist=["CLASS_NAMES"]).CLASS_NAMES
                     if a.data_prefix.startswith("shapes") else
                     __import__("streamdet.pcb", fromlist=["CLASS_NAMES"]).CLASS_NAMES
                     if a.data_prefix.startswith("pcb") else CLASS_NAMES),
        head_logit_scale=LOGIT_SCALE,
        head_logit_note="int16 logit = round(float_logit * 256); score > THRESH compared in this domain",
        head_size_scale="ch10/11 int16 == predicted box width/height in input pixels",
        head_channels=int(q[f"w{len(model.specs)}"].shape[0]),
        head_offset_scale=("ch12/13 int16 == predicted box-centre offset from the cell centre (8c+4, 8r+4) in "
                           "input pixels; packet v2 code = clamp(v, -4, 3) + 4 (docs/contract.md §3)")
        if q[f"w{len(model.specs)}"].shape[0] > NUM_CLASSES + 2 else None,
        size_regression_internal_divisor=SIZE_SCALE,
        input_scale=1.0 / 255.0,
        act_scales=[float(l.s_out) for l in model.layers[:-1]],
        layers=info,
        train_args=ck.get("args"),
        arch=ck.get("specs"),
        common_shift=bool(a.common_shift),
        notes=("Activation scales: EMA (99.99th pct) calibrated during float/QAT phases, frozen for the final "
               "'exact' epochs in which biases are also fake-quantised; all roundings are round-half-up "
               "(floor(x+0.5)) as in the hardware."),
    )
    if a.channels is not None:
        meta["input_channels"] = [int(c) for c in a.channels.split(",")]
    with open(a.out + ".json", "w") as f:
        json.dump(meta, f, indent=1)
    print(f"exported {a.out}.npz/.json THRESH={th} val F1={f1:.4f} P={p:.4f} R={r:.4f} ({time.time() - t0:.1f}s)")


if __name__ == "__main__":
    main()
