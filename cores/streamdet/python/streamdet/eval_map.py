"""IoU-based detection quality (VOC mAP@0.5, COCO mAP@[.5:.95]) of an integer model (stretch 5).

  PYTHONPATH=python python3 -m streamdet.eval_map --model model/shapes_int --data shapes_test \
      --ckpt model/shapes_qat.pt --report reports/shapes_quality
  PYTHONPATH=python python3 -m streamdet.eval_map --model model/streamdet_int --data test \
      --report reports/map_mnist                     (the MNIST model, re-reported with the new metric)

Detections: golden.run_network + contract §3 peaks (golden.peaks at THRESH; the vectorised
metrics.peaks_fast, which export.py asserts equal to golden.peaks, for "all local maxima").
Boxes are decoded exactly as the hardware packet reports them: centre = golden.det_centre (packet v2 with
the offset head: 8c + dx, 8r + dy; otherwise the cell centre 8c+4, 8r+4), size = (w, h) (metrics.det_box). Metric definitions: metrics.map_iou (docs/shapes.md §4).
The COCO implementation is cross-checked at start-up against an independent loop-by-loop
re-implementation of pycocotools' evaluateImg/accumulate (pycocotools is not installed).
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


# --------------------------------------------------------------------------- independent reference
def _ref_coco_map(all_dets, all_gts, ncls, ious, max_dets):
    """Literal re-implementation of pycocotools COCOeval (iouType bbox, areaRng all, no crowd,
    maxDets per image and category) written independently of metrics.map_iou, for the self-check."""
    out = np.zeros((ncls, len(ious)))
    for c in range(ncls):
        evals = []
        npos = 0
        for dets, gts in zip(all_dets, all_gts):
            g = [x["box"] for x in gts if x["cls"] == c]
            d = [x for x in dets if x["cls"] == c]
            npos += len(g)
            order = sorted(range(len(d)), key=lambda k: -d[k]["score"])[:max_dets]   # python sort is stable
            d = [d[k] for k in order]
            m = np.zeros((len(ious), len(d)))
            for ti, t in enumerate(ious):
                gm = [False] * len(g)
                for di, dd in enumerate(d):
                    best_iou, best = min(t, 1 - 1e-10), -1
                    for gi, gg in enumerate(g):
                        if gm[gi]:
                            continue
                        v = MT.iou(MT.det_box(dd), gg)
                        if v < best_iou:
                            continue
                        best_iou, best = v, gi
                    if best >= 0:
                        gm[best] = True
                        m[ti, di] = 1
            evals.append(([x["score"] for x in d], m))
        if npos == 0:
            out[c] = np.nan
            continue
        sc = np.concatenate([np.asarray(e[0], np.float64) for e in evals]) if evals else np.zeros(0)
        inds = np.argsort(-sc, kind="mergesort")
        tpm = np.concatenate([e[1] for e in evals], axis=1)[:, inds]
        for ti in range(len(ious)):
            tps = np.cumsum(tpm[ti]).astype(float)
            fps = np.cumsum(1 - tpm[ti]).astype(float)
            rc = tps / npos
            pr = (tps / (fps + tps + np.spacing(1))).tolist()
            q = [0.0] * len(MT.COCO_RECALLS)
            for i in range(len(pr) - 1, 0, -1):
                if pr[i] > pr[i - 1]:
                    pr[i - 1] = pr[i]
            idx = np.searchsorted(rc, MT.COCO_RECALLS, side="left")
            for ri, pi in enumerate(idx):
                if pi < len(pr):
                    q[ri] = pr[pi]
            out[c, ti] = np.mean(q)
    return out


def self_check(seed=0, n_img=60, ncls=3):
    """Random detections / GTs with score ties, duplicates and crowded boxes: metrics.map_iou must
    equal the reference implementation exactly."""
    rng = np.random.default_rng(seed)
    dets_all, gts_all = [], []
    for _ in range(n_img):
        gts = []
        for _ in range(int(rng.integers(0, 6))):
            x0, y0 = rng.uniform(0, 100, 2)
            w, h = rng.uniform(5, 40, 2)
            gts.append(dict(cls=int(rng.integers(0, ncls)), cx=x0 + w / 2, cy=y0 + h / 2, box=(x0, y0, x0 + w, y0 + h)))
        dets = []
        for _ in range(int(rng.integers(0, 9))):
            if gts and rng.random() < 0.7:
                g = gts[int(rng.integers(0, len(gts)))]
                cx, cy = (g["box"][0] + g["box"][2]) / 2, (g["box"][1] + g["box"][3]) / 2
                c = g["cls"] if rng.random() < 0.8 else int(rng.integers(0, ncls))
                w = (g["box"][2] - g["box"][0]) * rng.uniform(0.7, 1.3)
                h = (g["box"][3] - g["box"][1]) * rng.uniform(0.7, 1.3)
            else:
                cx, cy = rng.uniform(0, 120, 2)
                c = int(rng.integers(0, ncls))
                w, h = rng.uniform(5, 40, 2)
            dets.append(dict(cell_x=int(cx // 8), cell_y=int(cy // 8), cls=c, score=int(rng.integers(-20, 20)),
                             w=int(w), h=int(h)))
        dets_all.append(dets)
        gts_all.append(gts)
    for md in (100, 2):
        a = np.array(MT.map_iou(dets_all, gts_all, ncls, max_dets=md)["ap"])
        b = _ref_coco_map(dets_all, gts_all, ncls, MT.COCO_IOUS, md)
        assert np.allclose(a, b, equal_nan=True, rtol=0, atol=1e-12), (md, a, b)
    return True


# --------------------------------------------------------------------------- oracle bound
def oracle_bound(all_gts, ious=MT.COCO_IOUS, pkt=golden.PKT_V1):
    """Upper bound of the packet format: a perfect detector (right class, exact w/h) whose box centre
    is what the packet can express: pkt 1 = the centre of the GT's cell (no sub-cell offset); pkt 2 =
    the cell + the 3-bit offset code of the exact offset (golden.offset_code of the offset from the cell
    centre rounded half up, i.e. 1-px resolution). Fraction of GTs whose oracle box still reaches IoU >= t
    (= the best achievable recall, and AP, at that threshold)."""
    v = []
    for gts in all_gts:
        for g in gts:
            x0, y0, x1, y1 = g["box"]
            c, r = int(g["cx"] // 8), int(g["cy"] // 8)
            d = dict(cell_x=c, cell_y=r, w=int(round(x1 - x0)), h=int(round(y1 - y0)))
            if pkt == golden.PKT_V2:
                d["dx"] = golden.offset_code(np.floor(g["cx"] - (8 * c + 4) + 0.5))
                d["dy"] = golden.offset_code(np.floor(g["cy"] - (8 * r + 4) + 0.5))
            v.append(MT.iou(MT.det_box(d), g["box"]))
    v = np.array(v)
    return dict(reach=[float(np.mean(v >= t)) for t in ious], mean_iou=float(v.mean()),
                mean_over_ious=float(np.mean([np.mean(v >= t) for t in ious])))


def size_error(all_dets, all_gts):
    """Mean |w - w_gt|, |h - h_gt| and centre offset of the detections matched at IoU >= 0.5."""
    ew, eh, ec = [], [], []
    for dets, gts in zip(all_dets, all_gts):
        kept, tp = MT.coco_match(dets, gts, ious=np.array([0.5]))
        for r, k in enumerate(kept):
            if not tp[r, 0]:
                continue
            d = dets[k]
            M = [MT.iou(MT.det_box(d), g["box"]) if g["cls"] == d["cls"] else -1 for g in gts]
            g = gts[int(np.argmax(M))]
            ew.append(abs(d["w"] - (g["box"][2] - g["box"][0])))
            eh.append(abs(d["h"] - (g["box"][3] - g["box"][1])))
            px, py = golden.det_centre(d)
            ec.append(np.hypot(px - g["cx"], py - g["cy"]))
    return dict(n=len(ew), mean_abs_w=float(np.mean(ew)), mean_abs_h=float(np.mean(eh)),
                mean_centre_offset=float(np.mean(ec)))


# --------------------------------------------------------------------------- main
def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--model", default="model/streamdet_int")
    ap.add_argument("--data", default="test", help="build/data/<name>.npz")
    ap.add_argument("--ckpt", help="optional QAT checkpoint: also report the float32 fake-quant model")
    ap.add_argument("--report", default="reports/map_mnist")
    ap.add_argument("--title", default=None)
    ap.add_argument("--procs", type=int, default=4)
    a = ap.parse_args()
    t0 = time.time()
    self_check()
    print("eval_map: metrics.map_iou == independent pycocotools-style reference on random data: OK", flush=True)
    qm = golden.load_model(a.model + ".npz")
    meta = json.load(open(a.model + ".json"))
    th = int(meta["thresh"])
    names = meta.get("class_names") or [str(i) for i in range(10)]
    te = D.load(a.data)
    n = len(te["images"])
    H, W = te["images"].shape[1:]
    gts = [MT.gt_list(te, i) for i in range(n)]
    heads = MT.run_int_heads(te["images"], qm, a.procs)
    dets_th = [golden.peaks(h, th) for h in heads]                 # official contract §3 decoder
    dets_all = [MT.peaks_fast(h, -32769) for h in heads]
    for h, d in zip(heads[:50], dets_th[:50]):
        f = MT.peaks_fast(h, th)
        assert [(x["cell_y"], x["cell_x"], x["cls"], x["score"]) for x in f] == \
               [(x["cell_y"], x["cell_x"], x["cls"], x["score"]) for x in d]
    rows = {}
    rows["int_thresh"] = dict(label=f"**integer (golden), score > THRESH = {th}**", m=MT.map_iou(dets_th, gts),
                              c=MT.prf(dets_th, gts), dpf=float(np.mean([len(d) for d in dets_th])))
    rows["int_all"] = dict(label="integer (golden), all local maxima (<= 100 / image / class)",
                           m=MT.map_iou(dets_all, gts), c=MT.prf(dets_all, gts),
                           dpf=float(np.mean([len(d) for d in dets_all])))
    if a.ckpt:
        import torch
        from .export import load_ckpt
        from .train import predict_int
        torch.set_num_threads(4)
        model, _ = load_ckpt(a.ckpt)
        fq = predict_int(model, te["images"], bs=50)
        dfq = [MT.peaks_fast(h, th) for h in fq]
        dfq_all = [MT.peaks_fast(h, -1e9) for h in fq]
        rows["fq_thresh"] = dict(label="float32 fake-quant (PyTorch, as trained), score > THRESH", m=MT.map_iou(dfq, gts),
                                 c=MT.prf(dfq, gts), dpf=float(np.mean([len(d) for d in dfq])))
        rows["fq_all"] = dict(label="float32 fake-quant, all local maxima", m=MT.map_iou(dfq_all, gts),
                              c=MT.prf(dfq_all, gts), dpf=float(np.mean([len(d) for d in dfq_all])))
    pkt = golden.default_pkt(heads[0])
    orc = oracle_bound(gts)                       # packet v1 / 12-channel head: cell centre only
    orc2 = oracle_bound(gts, pkt=golden.PKT_V2)   # packet v2 with the offset head: 1-px centre
    serr = size_error(dets_th, gts)
    out = dict(model=a.model, data=a.data, n_images=n, size=[int(H), int(W)], n_gt=sum(len(g) for g in gts),
               thresh=th, class_names=names, head_channels=int(heads.shape[1]), pkt=pkt,
               oracle_cell_centre=orc, oracle_offset_1px=orc2, size_error_at_thresh=serr,
               rows={k: dict(label=v["label"], dets_per_image=v["dpf"], centre_prf=v["c"], **v["m"]) for k, v in rows.items()},
               self_check="metrics.map_iou == independent pycocotools-style reference (random data): OK")
    os.makedirs(os.path.dirname(a.report) or ".", exist_ok=True)
    with open(a.report + ".json", "w") as f:
        json.dump(out, f, indent=1)

    title = a.title or f"IoU-based detection quality: `{a.model}` on `{a.data}`"
    L = [f"# {title}", "",
         f"Generated by `python3 -m streamdet.eval_map` ({n} scenes {W}x{H}, {out['n_gt']} GT objects, "
         f"THRESH = {th} from `{a.model}.json`, chosen on the validation set). Integer model = `golden.run_network` "
         f"(bit-exact with the RTL, {int(heads.shape[1])}-channel head); detections = contract §3 peaks; box = "
         + ("decoded centre (8c + dx, 8r + dy) from the sub-cell offset head (packet v2) "
            if heads.shape[1] >= golden.HEAD_V2 else "cell centre (8c+4, 8r+4) (no offset head) ")
         + "± (w/2, h/2) exactly as in the 64-bit packet; GT = tight object box.", "",
         "Metrics (`python/streamdet/metrics.py: map_iou`): **VOC mAP@0.5** = all-point interpolated AP, VOC "
         "matching (a detection whose best-IoU GT is already taken is a FP); **COCO AP50 / AP75 / mAP@[.5:.95]** = "
         "101-point interpolated AP, COCO greedy matching (best unmatched GT), at most 100 detections per image and "
         "class, mean over the 10 classes (and over IoU 0.50:0.05:0.95). "
         "P/R/F1 (centre) = the original metric of reports/detection_quality.md (centre distance <= 8 px, same class); "
         "P/R/F1 (IoU) = IoU >= 0.5, same class. The COCO code is checked against an independent "
         "pycocotools-style re-implementation at start-up (pycocotools is not installed).", "",
         "| detector | dets / image | P / R / F1 (centre) | P / R / F1 (IoU>=0.5) | VOC mAP@0.5 | COCO AP50 | COCO AP75 | **COCO mAP@[.5:.95]** |",
         "|---|---|---|---|---|---|---|---|"]
    for k, v in rows.items():
        m, c = v["m"], v["c"]
        p = m["prf50"]
        L.append(f"| {v['label']} | {v['dpf']:.2f} | {c['precision']:.3f} / {c['recall']:.3f} / {c['f1']:.3f} | "
                 f"{p['precision']:.3f} / {p['recall']:.3f} / {p['f1']:.3f} | {m['voc_mAP50']:.4f} | {m['AP50']:.4f} | "
                 f"{m['AP75']:.4f} | **{m['mAP']:.4f}** |")
    L += ["", "## Per-class AP (integer model)", "",
          "| class | GT | VOC AP@0.5 (all maxima) | COCO AP50 | COCO AP75 | COCO AP@[.5:.95] | COCO AP@[.5:.95] @THRESH |",
          "|---|---|---|---|---|---|---|"]
    ma, mt = rows["int_all"]["m"], rows["int_thresh"]["m"]
    for c in range(len(names)):
        L.append(f"| {c} {names[c]} | {ma['npos'][c]} | {ma['voc_AP50'][c]:.3f} | {ma['AP50_per_class'][c]:.3f} | "
                 f"{ma['AP75_per_class'][c]:.3f} | {ma['AP_per_class'][c]:.3f} | {mt['AP_per_class'][c]:.3f} |")
    L += [f"| **mean** | {sum(ma['npos'])} | {ma['voc_mAP50']:.3f} | {ma['AP50']:.3f} | {ma['AP75']:.3f} | "
          f"{ma['mAP']:.3f} | {mt['mAP']:.3f} |", "",
          "## COCO AP vs IoU threshold (integer model, all local maxima)", "",
          "| IoU | " + " | ".join(f"{t:.2f}" for t in ma["ious"]) + " |", "|---|" + "---|" * len(ma["ious"]),
          "| mAP | " + " | ".join(f"{np.nanmean(np.array(ma['ap'])[:, i]):.3f}" for i in range(len(ma["ious"]))) + " |",
          "| oracle bound, cell centre (packet v1) | " + " | ".join(f"{x:.3f}" for x in orc["reach"]) + " |",
          "| oracle bound, 1-px offset (packet v2) | " + " | ".join(f"{x:.3f}" for x in orc2["reach"]) + " |", "",
          "**Oracle bound** (packet-format limit): fraction of GT objects whose box is still reached at that IoU by "
          "a perfect detector (correct class, exact w/h) whose centre is what the packet can express. Packet v1 / a "
          "12-channel head: the GT's cell centre only (stride 8 -> up to ±4 px per axis); mean over the 10 IoU "
          f"thresholds {orc['mean_over_ious']:.3f}, mean oracle IoU {orc['mean_iou']:.3f}. Packet v2 (v2.2 offset head, "
          "3-bit dx/dy, 1-px resolution): mean over the thresholds "
          f"{orc2['mean_over_ious']:.3f}, mean oracle IoU {orc2['mean_iou']:.3f}. It caps recall and AP "
          + ("(this model: packet v2)." if pkt == golden.PKT_V2 else "(this model: cell centre)."), "",
          f"Detections matched at IoU >= 0.5 (score > THRESH, n = {serr['n']}): mean |w - w_gt| = "
          f"{serr['mean_abs_w']:.2f} px, mean |h - h_gt| = {serr['mean_abs_h']:.2f} px, mean centre offset "
          f"{serr['mean_centre_offset']:.2f} px.", ""]
    with open(a.report + ".md", "w") as f:
        f.write("\n".join(L))
    print("\n".join(L))
    print(f"eval_map: {time.time() - t0:.1f} s")


if __name__ == "__main__":
    main()
