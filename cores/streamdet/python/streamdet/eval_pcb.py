"""Detection quality of the PCB defect-inspection model + baselines (stretch 6, docs/pcb.md).

  PYTHONPATH=python python3 -m streamdet.eval_pcb [--model model/pcb_int] [--ckpt model/pcb_qat.pt]
      [--baseline-model model/pcb_testonly_int] [--report reports/pcb_quality]

All numbers on build/data/pcb_test.npz (1000 held-out 256x256 reference/test pairs); every threshold
is chosen on pcb_val only.

Test-set guard (v2.1 clean protocol, reports/pcb.md): evaluating a set whose name contains 'test'
requires --final, and is allowed once: the first run writes the marker build/pcb/test_eval_once.json
(time, models + SHA-1, command); later runs are refused unless --rerun-reason "<why>" is given, which is
appended to the marker (reproduction runs are thus logged, never silent). Model selection uses
streamdet.select_pcb / export.py on pcb_val only.

Rows:
  * integer model (golden.run_network, bit-exact with the RTL) at THRESH (= what the hardware emits)
    and with all local maxima (AP over the full precision/recall curve); float fake-quant (optional)
  * baseline "test only": the same int4 network with a 1-channel input trained on the test image
    alone (no reference) -- shows what the reference channel buys (optional, if the model exists)
  * baseline "|ref - test|": classical golden-board comparison without learning: phase-correlation
    registration of the reference to the test image (sub-pixel), blur, absolute difference, binarise
    at a level chosen on pcb_val, connected components (area >= 3 px) -> boxes, score = peak
    difference. It has no class, so it is compared class-agnostically (every GT and every detection
    of the model mapped to one class); an unregistered variant shows the effect of misregistration.

Metrics: metrics.map_iou (VOC mAP@0.5, COCO AP50 / AP75 / mAP@[.5:.95]) with ncls = 7, centre-match
P/R/F1 (metrics.prf, centre distance <= 8 px, same class), per class. Boxes are decoded exactly as
in the 64-bit packet (golden.det_centre: 8c + dx, 8r + dy with the 14-channel offset head (packet v2),
else the cell centre; +- w/2, h/2).
"""
from __future__ import annotations

import argparse
import json
import os
import time

import cv2
import numpy as np

from . import data as D
from . import golden
from . import metrics as MT
from .eval_map import oracle_bound, self_check, size_error
from .pcb import CLASS_NAMES, NCLS


def per_class_prf(dets, gts, c):
    return MT.prf([[d for d in ds if d["cls"] == c] for ds in dets], [[g for g in gs if g["cls"] == c] for gs in gts])


def centre_ap(dets, gts, ncls=NCLS):
    """Box-format-independent AP: detections sorted by score, greedy centre matching (metrics.match_centre:
    same class, centre distance <= 8 px), VOC all-point AP per class, mean over classes with GT."""
    aps = []
    for c in range(ncls):
        sc, fl = [], []
        npos = 0
        for ds, gs in zip(dets, gts):
            dc = [d for d in ds if d["cls"] == c]
            gc = [g for g in gs if g["cls"] == c]
            npos += len(gc)
            sc += [d["score"] for d in dc]
            fl += MT.match_centre(dc, gc)
        if npos == 0:
            continue
        o = np.argsort(-np.asarray(sc, np.float64), kind="mergesort")
        tp = np.asarray(fl, np.float64)[o]
        tpc, fpc = np.cumsum(tp), np.cumsum(1 - tp)
        aps.append(MT.voc_ap(tpc / npos, tpc / np.maximum(tpc + fpc, 1e-12)) if len(tp) else 0.0)
    return float(np.mean(aps))


def snap(dets, pkt=golden.PKT_V1):
    """Express a free-box detector in the packet format: pkt 1 = centre moved to the centre of its 8x8 cell;
    pkt 2 = cell + 3-bit offset code of the centre offset rounded half up (1-px resolution, as the v2 packet)."""
    out = []
    for ds in dets:
        o = []
        for d in ds:
            cx, cy = 8 * d["cell_x"] + 4, 8 * d["cell_y"] + 4          # continuous centre of the free box
            c, r = int(cx // 8), int(cy // 8)
            e = dict(d, cell_x=c, cell_y=r)
            if pkt == golden.PKT_V2:
                e["dx"] = golden.offset_code(np.floor(cx - (8 * c + 4) + 0.5))
                e["dy"] = golden.offset_code(np.floor(cy - (8 * r + 4) + 0.5))
            o.append(e)
        out.append(o)
    return out


def agnostic(dets_or_gts):
    return [[dict(x, cls=0) for x in xs] for xs in dets_or_gts]


# --------------------------------------------------------------------------- classical baseline
def diff_map(ref, test, register=True):
    r, t = ref.astype(np.float32), test.astype(np.float32)
    if register:
        win = cv2.createHanningWindow(r.shape[::-1], cv2.CV_32F)
        (dx, dy), _ = cv2.phaseCorrelate(r, t, win)
        M = np.float32([[1, 0, dx], [0, 1, dy]])
        r = cv2.warpAffine(r, M, r.shape[::-1], flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REFLECT)
    # photometric normalisation (gain / offset of the two captures differ)
    r = (r - r.mean()) / (r.std() + 1e-6)
    t = (t - t.mean()) / (t.std() + 1e-6)
    r = cv2.GaussianBlur(r, (0, 0), 1.0)
    t = cv2.GaussianBlur(t, (0, 0), 1.0)
    return np.abs(t - r)


def diff_dets(dm, level, min_area=3):
    m = (dm > level).astype(np.uint8)
    n, lab, st, _ = cv2.connectedComponentsWithStats(m, connectivity=8)
    out = []
    for k in range(1, n):
        x, y, w, h, area = st[k]
        if area < min_area:
            continue
        peak = float(dm[lab == k].max())
        cx, cy = x + w / 2.0, y + h / 2.0
        # expressed like a packet detection so metrics.det_box / match_centre apply unchanged: the box is
        # the component bbox (+ the 3 px annotation margin of pcb.py), centre at the bbox centre
        out.append(dict(cls=0, score=peak, cell_x=(cx - 4) / 8, cell_y=(cy - 4) / 8, w=w + 6.0, h=h + 6.0))
    return out


def diff_baseline(va, te, register, levels=(0.6, 0.8, 1.0, 1.2, 1.5, 2.0)):
    """Level chosen on the validation pairs (best class-agnostic VOC AP50), reported on test."""
    gv = agnostic([MT.gt_list(va, i) for i in range(len(va["images"]))])
    dmv = [diff_map(p[0], p[1], register) for p in va["images"]]
    best = None
    for lv in levels:
        dv = [diff_dets(d, lv) for d in dmv]
        ap = MT.map_iou(dv, gv, ncls=1)["voc_mAP50"]
        if best is None or ap > best[1]:
            best = (lv, ap)
    dmt = [diff_map(p[0], p[1], register) for p in te["images"]]
    return best, [diff_dets(d, best[0]) for d in dmt]


# --------------------------------------------------------------------------- test-set guard
def _sha1(path):
    import hashlib
    if not path or not os.path.exists(path):
        return None
    return hashlib.sha1(open(path, "rb").read()).hexdigest()


def test_guard(a):
    import sys
    if not a.final:
        raise SystemExit(f"eval_pcb: '{a.data}' is the held-out test set; it is evaluated once with the final models "
                         "(pass --final). Model selection uses pcb_val (streamdet.select_pcb / export.py).")
    rec = dict(time=time.strftime("%Y-%m-%d %H:%M:%S"), argv=sys.argv, data=a.data,
               data_sha1=_sha1(D.path(a.data)),
               models={p: _sha1(p) for p in (a.model + ".npz", a.model + ".json", a.ckpt,
                                             a.baseline_model + ".npz" if a.baseline_model else None) if p})
    log = []
    if os.path.exists(a.marker):
        log = json.load(open(a.marker))
        if not a.rerun_reason:
            raise SystemExit(f"eval_pcb: the test set was already evaluated ({a.marker}, first run {log[0]['time']}). "
                             "A further run must be logged: --rerun-reason \"<why>\" (results must not feed back "
                             "into any model decision).")
        rec["rerun_reason"] = a.rerun_reason
    os.makedirs(os.path.dirname(a.marker) or ".", exist_ok=True)
    with open(a.marker, "w") as f:
        json.dump(log + [rec], f, indent=1)
    print(f"eval_pcb: test evaluation #{len(log) + 1} logged in {a.marker}", flush=True)


# --------------------------------------------------------------------------- main
def row(label, dets, gts, ncls=NCLS):
    return dict(label=label, m=MT.map_iou(dets, gts, ncls=ncls), c=MT.prf(dets, gts), cap=centre_ap(dets, gts, ncls),
                dpf=float(np.mean([len(d) for d in dets])))


def fmt_row(v):
    m, c = v["m"], v["c"]
    p = m["prf50"]
    return (f"| {v['label']} | {v['dpf']:.2f} | {c['precision']:.3f} / {c['recall']:.3f} / {c['f1']:.3f} | "
            f"{p['precision']:.3f} / {p['recall']:.3f} / {p['f1']:.3f} | {v['cap']:.4f} | {m['voc_mAP50']:.4f} | {m['AP50']:.4f} | "
            f"{m['AP75']:.4f} | **{m['mAP']:.4f}** |")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--model", default="model/pcb_int")
    ap.add_argument("--ckpt", default="model/pcb_qat.pt")
    ap.add_argument("--baseline-model", default="model/pcb_testonly_int")
    ap.add_argument("--data", default="pcb_test")
    ap.add_argument("--report", default="reports/pcb_quality")
    ap.add_argument("--procs", type=int, default=4)
    ap.add_argument("--final", action="store_true", help="required to evaluate on a test set (one shot)")
    ap.add_argument("--rerun-reason", default=None, help="allow a logged re-run after the one-shot test evaluation")
    ap.add_argument("--marker", default="build/pcb/test_eval_once.json")
    a = ap.parse_args()
    t0 = time.time()
    if "test" in a.data:
        test_guard(a)
    self_check()
    qm = golden.load_model(a.model + ".npz")
    meta = json.load(open(a.model + ".json"))
    th = int(meta["thresh"])
    te = D.load(a.data)
    va = D.load("pcb_val")
    n = len(te["images"])
    H, W = te["images"].shape[2:]
    gts = [MT.gt_list(te, i) for i in range(n)]
    heads = MT.run_int_heads(te["images"], qm, a.procs)
    dets_th = [golden.peaks(h, th) for h in heads]
    dets_all = [MT.peaks_fast(h, -32769) for h in heads]
    for h, d in zip(heads[:50], dets_th[:50]):
        f = MT.peaks_fast(h, th)
        assert [(x["cell_y"], x["cell_x"], x["cls"], x["score"]) for x in f] == \
               [(x["cell_y"], x["cell_x"], x["cls"], x["score"]) for x in d]
    rows = {"int_thresh": row(f"**PCB model, integer (golden = RTL), score > THRESH = {th}**", dets_th, gts),
            "int_all": row("PCB model, integer, all local maxima", dets_all, gts)}
    if a.ckpt and os.path.exists(a.ckpt):
        import torch
        from .export import load_ckpt
        from .train import predict_int
        torch.set_num_threads(4)
        model, _ = load_ckpt(a.ckpt)
        fq = predict_int(model, te["images"], bs=50)
        rows["fq_thresh"] = row("PCB model, float32 fake-quant (PyTorch), score > THRESH",
                                [MT.peaks_fast(h, th) for h in fq], gts)
    bl = None
    if a.baseline_model and os.path.exists(a.baseline_model + ".npz"):
        bq = golden.load_model(a.baseline_model + ".npz")
        bmeta = json.load(open(a.baseline_model + ".json"))
        bth = int(bmeta["thresh"])
        bheads = MT.run_int_heads(te["images"][:, 1], bq, a.procs)
        bl = dict(th=bth, dets_th=[golden.peaks(h, bth) for h in bheads],
                  dets_all=[MT.peaks_fast(h, -32769) for h in bheads], meta=bmeta)
        rows["test_only_thresh"] = row(f"baseline: test image only (same int4 net, 1 input channel), score > THRESH = {bth}",
                                       bl["dets_th"], gts)
        rows["test_only_all"] = row("baseline: test image only, all local maxima", bl["dets_all"], gts)
    # class-agnostic comparison with the classical |ref - test| baseline
    ga = agnostic(gts)
    ag = {"model_all": row("PCB model (class ignored), all local maxima", agnostic(dets_all), ga, 1),
          "model_thresh": row(f"PCB model (class ignored), score > THRESH = {th}", agnostic(dets_th), ga, 1)}
    if bl:
        ag["test_only_all"] = row("test-only model (class ignored), all local maxima", agnostic(bl["dets_all"]), ga, 1)
    lv_reg, d_reg = diff_baseline(va, te, True)
    lv_raw, d_raw = diff_baseline(va, te, False)
    ag["diff_reg"] = row(f"\\|ref - test\\| registered (phase correlation), level {lv_reg[0]} (chosen on val)", d_reg, ga, 1)
    ag["diff_reg_snap"] = row(f"\\|ref - test\\| registered, box centre snapped to its 8x8 cell centre (packet v1 format)",
                              snap(d_reg), ga, 1)
    ag["diff_reg_snap2"] = row(f"\\|ref - test\\| registered, box centre rounded to the packet v2 offset grid (1 px)",
                               snap(d_reg, golden.PKT_V2), ga, 1)
    ag["diff_raw"] = row(f"\\|ref - test\\| without registration, level {lv_raw[0]} (chosen on val)", d_raw, ga, 1)

    unused = dict(at_thresh=int(sum(d["cls"] >= NCLS for ds in dets_th for d in ds)),
                  all_maxima=int(sum(d["cls"] >= NCLS for ds in dets_all for d in ds)),
                  all_maxima_total=int(sum(len(ds) for ds in dets_all)))
    pkt = golden.default_pkt(heads[0])
    orc = oracle_bound(gts)                       # packet v1 / 12-channel head: cell centre only
    orc2 = oracle_bound(gts, pkt=golden.PKT_V2)   # packet v2 with the offset head: 1-px centre
    serr = size_error(dets_th, gts)
    pc = {c: dict(gt=int(sum(g["cls"] == c for gs in gts for g in gs)),
                  centre=per_class_prf(dets_th, gts, c),
                  centre_test_only=(per_class_prf(bl["dets_th"], gts, c) if bl else None)) for c in range(NCLS)}
    out = dict(model=a.model, data=a.data, n_images=n, size=[int(H), int(W)], n_gt=sum(len(g) for g in gts),
               thresh=th, class_names=CLASS_NAMES, head_channels=int(heads.shape[1]), pkt=pkt,
               oracle_cell_centre=orc, oracle_offset_1px=orc2, size_error_at_thresh=serr,
               rows={k: dict(label=v["label"], dets_per_image=v["dpf"], centre_prf=v["c"], centre_mAP=v["cap"], **v["m"])
                     for k, v in rows.items()},
               class_agnostic={k: dict(label=v["label"], dets_per_image=v["dpf"], centre_prf=v["c"], centre_mAP=v["cap"], **v["m"])
                               for k, v in ag.items()},
               per_class_centre=pc, unused_class_channels_7_9_detections=unused,
               self_check="metrics.map_iou == independent pycocotools-style reference (random data): OK")
    os.makedirs(os.path.dirname(a.report) or ".", exist_ok=True)
    with open(a.report + ".json", "w") as f:
        json.dump(out, f, indent=1)

    hdr = ["| detector | dets / image | P / R / F1 (centre) | P / R / F1 (IoU>=0.5) | centre mAP | VOC mAP@0.5 | COCO AP50 | "
           "COCO AP75 | **COCO mAP@[.5:.95]** |", "|---|---|---|---|---|---|---|---|---|"]
    L = ["# PCB defect inspection: detection quality", "",
         f"Generated by `python3 -m streamdet.eval_pcb` (`make eval-pcb`): {n} held-out reference/test pairs {W}x{H} "
         f"(`build/data/{a.data}.npz`), {out['n_gt']} injected defects in {NCLS} classes; THRESH = {th} from "
         f"`{a.model}.json`, chosen on `pcb_val` ({len(va['images'])} pairs, own seed range) — never on the test set; the test set is evaluated once (`--final`, marker `{a.marker}`). Integer model = "
         "`golden.run_network` (bit-exact with the RTL, reports/pcb_regression.md); detections = contract §3 peaks; box "
         + ("= decoded centre (8c + dx, 8r + dy) from the sub-cell offset head (packet v2, 14-channel head) "
            if heads.shape[1] >= golden.HEAD_V2 else "= cell centre (8c+4, 8r+4) (12-channel head, no offset) ")
         + "± (w/2, h/2) exactly as in the 64-bit packet; GT = changed-copper bbox + 3 px "
         "margin (min 8 px, docs/pcb.md §2).", "",
         f"Metrics (`metrics.map_iou`, ncls = {NCLS}): **VOC mAP@0.5** (all-point AP, VOC matching), **COCO AP50 / AP75 / "
         "mAP@[.5:.95]** (101-point AP, COCO greedy matching, <= 100 detections per image and class); P/R/F1 (centre) = "
         "centre distance <= 8 px and same class; P/R/F1 (IoU) = IoU >= 0.5 and same class; **centre mAP** = VOC "
         "all-point AP with the centre match instead of IoU (independent of the box format; rows at THRESH use only the "
         "detections above THRESH). The COCO code is checked against an independent pycocotools-style "
         "re-implementation at start-up.", "",
         "## Main result", ""] + hdr + [fmt_row(v) for v in rows.values()]
    L += ["", "## Per class (integer model)", "",
          "| class | GT | centre P / R / F1 @THRESH | VOC AP@0.5 (all maxima) | COCO AP50 | COCO AP75 | COCO AP@[.5:.95] |"
          + (" test-only: centre F1 @THRESH / VOC AP@0.5 |" if bl else ""),
          "|---|---|---|---|---|---|---|" + ("---|" if bl else "")]
    ma = rows["int_all"]["m"]
    mb = rows["test_only_all"]["m"] if bl else None
    for c in range(NCLS):
        cc = pc[c]["centre"]
        s = (f"| {c} {CLASS_NAMES[c]} | {pc[c]['gt']} | {cc['precision']:.3f} / {cc['recall']:.3f} / {cc['f1']:.3f} | "
             f"{ma['voc_AP50'][c]:.3f} | {ma['AP50_per_class'][c]:.3f} | {ma['AP75_per_class'][c]:.3f} | "
             f"{ma['AP_per_class'][c]:.3f} |")
        if bl:
            s += f" {pc[c]['centre_test_only']['f1']:.3f} / {mb['voc_AP50'][c]:.3f} |"
        L.append(s)
    ct = rows["int_thresh"]["c"]
    L.append(f"| **all** | {out['n_gt']} | {ct['precision']:.3f} / {ct['recall']:.3f} / {ct['f1']:.3f} | "
             f"{ma['voc_mAP50']:.3f} | {ma['AP50']:.3f} | {ma['AP75']:.3f} | {ma['mAP']:.3f} |"
             + (f" {rows['test_only_thresh']['c']['f1']:.3f} / {mb['voc_mAP50']:.3f} |" if bl else ""))
    L += ["", "## Does the reference channel matter? Class-agnostic comparison", "",
          "Every GT and every detection mapped to one class (\"defect / no defect\"), so the classical "
          "golden-board comparison, which has no class output, can be compared. The `|ref - test|` baselines normalise "
          "both images (zero mean, unit variance), blur them (sigma 1), take the absolute difference, binarise at the "
          "level that maximises VOC AP@0.5 on `pcb_val`, and report each 8-connected component (>= 3 px) as a box "
          "(component bbox + 3 px margin, the GT convention) scored by its peak difference; the registered variant "
          "first aligns the reference to the test image by phase correlation (sub-pixel shift).", ""] + hdr
    L += [fmt_row(v) for v in ag.values()]
    L += ["", "## COCO AP vs IoU threshold (integer model, all local maxima)", "",
          "| IoU | " + " | ".join(f"{t:.2f}" for t in ma["ious"]) + " |", "|---|" + "---|" * len(ma["ious"]),
          "| mAP | " + " | ".join(f"{np.nanmean(np.array(ma['ap'])[:, i]):.3f}" for i in range(len(ma["ious"]))) + " |",
          "| oracle bound, cell centre (packet v1) | " + " | ".join(f"{x:.3f}" for x in orc["reach"]) + " |",
          "| oracle bound, 1-px offset (packet v2) | " + " | ".join(f"{x:.3f}" for x in orc2["reach"]) + " |", "",
          "**Oracle bound**: fraction of GT boxes a perfect detector (right class, exact w/h) can still reach at that IoU "
          "when its centre is what the packet can express. Packet v1 / 12-channel head: the GT's cell centre only "
          "(stride 8: up to ±4 px per axis); defect boxes are small (8–20 px), so this limit is severe: mean over the "
          f"10 IoU thresholds {orc['mean_over_ious']:.3f}, mean oracle IoU {orc['mean_iou']:.3f}. Packet v2 (v2.2 "
          f"offset head, 3-bit dx/dy, 1-px resolution): mean {orc2['mean_over_ious']:.3f}, mean oracle IoU "
          f"{orc2['mean_iou']:.3f}. This model: " + ("packet v2." if pkt == golden.PKT_V2 else "cell centre (v1)."), "",
          f"Detections matched at IoU >= 0.5 (score > THRESH, n = {serr['n']}): mean |w - w_gt| = "
          f"{serr['mean_abs_w']:.2f} px, mean |h - h_gt| = {serr['mean_abs_h']:.2f} px, mean centre offset "
          f"{serr['mean_centre_offset']:.2f} px.", "",
          f"Unused class channels 7..9: detections whose argmax class is >= 7: {unused['at_thresh']} at THRESH, "
          f"{unused['all_maxima']} of {unused['all_maxima_total']} local maxima.", ""]
    with open(a.report + ".md", "w") as f:
        f.write("\n".join(L))
    print("\n".join(L))
    print(f"eval_pcb: {time.time() - t0:.1f} s")


if __name__ == "__main__":
    main()
