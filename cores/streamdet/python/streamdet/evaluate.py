"""Detection quality of the INTEGER model (golden.run_network + golden.peaks + THRESH) on the
1000 held-out test scenes, vs the float fake-quant PyTorch model, plus float-vs-int agreement.

  PYTHONPATH=python python3 -m streamdet.evaluate [--no-torch]

Matching for P/R/F1: centre distance <= 8 px and same class, greedy one-to-one by descending score.
Predicted centre = the decoded packet centre (golden.det_centre: 8c + dx, 8r + dy with the v2.2 offset
head; the cell centre (8c+4, 8r+4) for a 12-channel model).
mAP@0.5: VOC all-point AP per class (box = decoded centre +- (w/2, h/2) from the head), mean of 10.
"""
from __future__ import annotations

import argparse
import json
import os
import time

import numpy as np

from . import data as D
from . import golden
from . import metrics as MT

GATE_F1 = 0.90


def det_key(d, full=True):
    return (d["cell_y"], d["cell_x"], d["cls"], int(d["score"]), int(d["w"]), int(d["h"]),
            d.get("dx"), d.get("dy")) if full \
        else (d["cell_y"], d["cell_x"], d["cls"])


def metrics_block(heads, gts, thresh, official=False):
    peaks = golden.peaks if official else MT.peaks_fast
    dets = [peaks(h, thresh) for h in heads]
    alld = [peaks(h, -32769) for h in heads]
    r = MT.prf(dets, gts)
    m_all, ap_all = MT.map50(alld, gts)
    m_th, ap_th = MT.map50(dets, gts)
    r.update(mAP50=m_all, AP50_per_class=ap_all, mAP50_at_thresh=m_th, dets_per_frame=float(np.mean([len(d) for d in dets])))
    return r, dets


def agreement(fq, dets_fq, heads, dets_int):
    same_full = [[det_key(d) for d in x] == [det_key(d) for d in y] for x, y in zip(dets_fq, dets_int)]
    same_loose = [[det_key(d, False) for d in x] == [det_key(d, False) for d in y] for x, y in zip(dets_fq, dets_int)]
    sf = {(i,) + det_key(d, False) for i, x in enumerate(dets_fq) for d in x}
    si = {(i,) + det_key(d, False) for i, x in enumerate(dets_int) for d in x}
    return dict(
        frames_identical_full=float(np.mean(same_full)),
        frames_identical_cell_class=float(np.mean(same_loose)),
        per_detection_jaccard=len(sf & si) / max(1, len(sf | si)),
        dets_only_float=len(sf - si), dets_only_int=len(si - sf), dets_both=len(sf & si),
        head_values_equal=float(np.mean(fq == heads)),
        head_max_abs_diff=float(np.max(np.abs(fq - heads))),
        note="full = (cell, class, score, w, h, dx, dy) identical; cell_class = (cell, class) identical")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default="model/streamdet_int")
    ap.add_argument("--ckpt", default="model/streamdet_qat.pt")
    ap.add_argument("--no-torch", action="store_true", help="skip the PyTorch float model (no torch needed)")
    ap.add_argument("--report", default="reports/detection_quality")
    ap.add_argument("--procs", type=int, default=4)
    ap.add_argument("--gate", type=float, default=GATE_F1,
                    help="required integer F1 (default %(default)s; the nano report uses 0 = no gate)")
    a = ap.parse_args()
    t0 = time.time()
    qm = golden.load_model(a.model + ".npz")
    meta = json.load(open(a.model + ".json"))
    th = int(meta["thresh"])
    te = D.load("test")
    gts = [MT.gt_list(te, i) for i in range(len(te["images"]))]
    heads = MT.run_int_heads(te["images"], qm, a.procs)
    t_int = time.time() - t0
    res_int, dets_int = metrics_block(heads, gts, th, official=True)
    out = dict(n_test=len(gts), n_gt=sum(len(g) for g in gts), thresh=th, weight_bits=meta.get("weight_bits"),
               integer=res_int)
    # video
    vi = D.load("video64")
    vg = [MT.gt_list(vi, i) for i in range(len(vi["images"]))]
    vh = MT.run_int_heads(vi["images"], qm, a.procs)
    out["integer_video64"] = MT.prf([golden.peaks(h, th) for h in vh], vg)
    if not a.no_torch:
        import torch
        from .export import attach_requant, load_ckpt, to_int
        from .train import predict_int
        torch.set_num_threads(4)
        model, _ = load_ckpt(a.ckpt)
        fq32 = predict_int(model, te["images"])  # 'exact' fake-quant, float32, as trained
        out["float_fakequant_f32"], dets_fq32 = metrics_block(fq32, gts, th)
        out["agreement_f32"] = agreement(fq32, dets_fq32, heads, dets_int)
        # closest float mirror: float64 + the exported multipliers M0/2^shift
        model = model.double()
        qd, _ = to_int(model, common_shift=bool(meta.get("common_shift")))
        assert all(np.array_equal(qd[f"w{i}"], qm[f"w{i}"]) for i in range(1, len(model.layers) + 1)), \
            "float64 weight quant differs"
        attach_requant(model, qm)
        fq = predict_int(model, te["images"])
        res_fq, dets_fq = metrics_block(fq, gts, th)
        out["float_fakequant"] = res_fq
        out["agreement"] = agreement(fq, dets_fq, heads, dets_int)
        for l in model.layers:
            l.m_eff = None
        model = model.float()
        model.mode = "float"
        fl = predict_int(model, te["images"])
        out["float_noquant"], _ = metrics_block(fl, gts, th)
        out["float_noquant"]["note"] = "same weights, all quantisers disabled, same THRESH/256 (reference only)"
    out["gate"] = dict(int_f1=res_int["f1"], required=a.gate, passed=res_int["f1"] >= a.gate)
    os.makedirs(os.path.dirname(a.report), exist_ok=True)
    with open(a.report + ".json", "w") as f:
        json.dump(out, f, indent=1)

    def row(name, r):
        return (f"| {name} | {r['precision']:.4f} | {r['recall']:.4f} | {r['f1']:.4f} | {r['mAP50']:.4f} | "
                f"{r['mAP50_at_thresh']:.4f} | {r['tp']} / {r['fp']} / {r['fn']} |")
    L = ["# Detection quality", "",
         f"{out['n_test']} held-out test scenes (test digits only), {out['n_gt']} GT digits. "
         f"Weights: int{meta.get('weight_bits')} (range ±{meta.get('weight_range')}). "
         f"THRESH = {th} (int16 logit domain = {th / 256:.3f} logit), chosen on the validation scenes "
         f"(train digits), never on the test set.", "",
         "Matching: centre distance <= 8 px & same class, greedy one-to-one by score. "
         "mAP@0.5: VOC all-point AP per class, IoU>=0.5, mean over 10 classes; "
         "'mAP' column uses all local maxima (no threshold), 'mAP@THRESH' only detections above THRESH.", "",
         "| model | precision | recall | F1 | mAP@0.5 | mAP@0.5 @THRESH | TP / FP / FN |", "|---|---|---|---|---|---|---|",
         row("**integer (golden.run_network + golden.peaks)**", res_int)]
    if "float_fakequant" in out:
        L.append(row("float fake-quant, float64 + exported M0/2^s (PyTorch)", out["float_fakequant"]))
        L.append(row("float fake-quant, float32 as trained (PyTorch)", out["float_fakequant_f32"]))
        L.append(row("float, quantisers off (reference)", out["float_noquant"]))
    L += ["", "Per-class AP@0.5 (integer): " + ", ".join(f"{c}: {v:.3f}" for c, v in enumerate(res_int["AP50_per_class"])), ""]
    v = out["integer_video64"]
    L.append(f"64-frame moving-digit video (integer model): P {v['precision']:.4f} R {v['recall']:.4f} F1 {v['f1']:.4f}")
    for key, title in (("agreement", "float64 fake-quant with exported M0/2^s"),
                       ("agreement_f32", "float32 fake-quant as trained (s_in*s_w/s_out multipliers)")):
        if key not in out:
            continue
        g = out[key]
        L += ["", f"## Float vs integer agreement: {title}", "",
              f"* frames with identical detection lists (cell, class, score, w, h): {g['frames_identical_full']:.4f}",
              f"* frames with identical (cell, class) lists: {g['frames_identical_cell_class']:.4f}",
              f"* per-detection agreement (Jaccard of (frame, cell, class)): {g['per_detection_jaccard']:.4f} "
              f"(both {g['dets_both']}, only float {g['dets_only_float']}, only int {g['dets_only_int']})",
              f"* int16 head values bit-identical: {g['head_values_equal']:.5f} (max |diff| {g['head_max_abs_diff']:.0f})"]
    L += ["", f"**GATE integer F1 >= {a.gate}: {'PASS' if out['gate']['passed'] else 'FAIL'}** "
          f"(F1 = {res_int['f1']:.4f}).", ""]
    with open(a.report + ".md", "w") as f:
        f.write("\n".join(L))
    print("\n".join(L))
    # wall-clock times only on stdout (not reproducible -> not in the tracked report, review round 2 N9)
    print(f"evaluate: integer inference of {out['n_test']} scenes {t_int:.1f} s, total {time.time() - t0:.1f} s")
    # the F1 gate is enforced by the exit status (review round 1, finding 2): make eval / make all fail
    if not out["gate"]["passed"]:
        print(f"evaluate: GATE FAILED (integer F1 {res_int['f1']:.4f} < {a.gate})")
        raise SystemExit(1)


if __name__ == "__main__":
    main()
