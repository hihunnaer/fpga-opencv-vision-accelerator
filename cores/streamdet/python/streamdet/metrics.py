"""Detection decoding / matching / metrics shared by train.py, export.py and evaluate.py."""
from __future__ import annotations

import numpy as np

from . import golden

MATCH_DIST = 8.0


def peaks_fast(head, thresh, pkt=None):
    """Vectorised equivalent of golden.peaks (contract §3) for int or float heads.
    Returns list of dicts (same keys as golden.peaks; score kept in head dtype). pkt as in golden.peaks
    (default golden.default_pkt(head)): v2 clamps w/h to 0..511 and adds the offset codes dx, dy
    (float heads: rounded half up first, as the integer requant would)."""
    pkt = golden.default_pkt(head) if pkt is None else pkt
    whmax = golden.WH_MAX[pkt]
    logits = head[:golden.NUM_CLASSES]
    cls = np.argmax(logits, axis=0)
    score = np.take_along_axis(logits, cls[None], axis=0)[0]
    hg, wg = score.shape
    lo = -np.inf
    p = np.full((hg + 2, wg + 2), lo, dtype=np.float64)
    p[1:-1, 1:-1] = score
    ok = score > thresh
    for dr in (-1, 0, 1):
        for dc in (-1, 0, 1):
            if dr == 0 and dc == 0:
                continue
            n = p[1 + dr:1 + dr + hg, 1 + dc:1 + dc + wg]
            earlier = (dr < 0) or (dr == 0 and dc < 0)
            ok &= (n < score) if earlier else (n <= score)
    rr, cc = np.nonzero(ok)  # raster order
    out = [dict(cell_y=int(r), cell_x=int(c), cls=int(cls[r, c]), score=score[r, c].item(),
                w=float(np.clip(head[10, r, c], 0, whmax)), h=float(np.clip(head[11, r, c], 0, whmax)))
           for r, c in zip(rr, cc)]
    if pkt == golden.PKT_V2:
        has_ofs = head.shape[0] >= golden.HEAD_V2
        for d in out:
            r, c = d["cell_y"], d["cell_x"]
            d["dx"] = golden.offset_code(np.floor(head[12, r, c] + 0.5)) if has_ofs else golden.OFS_CENTRE
            d["dy"] = golden.offset_code(np.floor(head[13, r, c] + 0.5)) if has_ofs else golden.OFS_CENTRE
    return out


def gt_list(data, i):
    out = []
    for j in range(data["cls"].shape[1]):
        c = int(data["cls"][i, j])
        if c < 0:
            continue
        x0, y0, x1, y1 = (float(v) for v in data["box"][i, j])
        cx, cy = (float(v) for v in data["ctr"][i, j])
        out.append(dict(cls=c, cx=cx, cy=cy, box=(x0, y0, x1 + 1, y1 + 1)))
    return out


def match_centre(dets, gts, dist=MATCH_DIST):
    """Greedy one-to-one by descending score; a det matches the nearest unmatched GT of the same
    class with centre distance <= dist. Returns list of bools (TP flags) aligned with dets."""
    order = sorted(range(len(dets)), key=lambda k: -dets[k]["score"])
    used = [False] * len(gts)
    tp = [False] * len(dets)
    for k in order:
        d = dets[k]
        px, py = golden.det_centre(d)      # v2.2: decoded centre (cell + offset); v1: cell centre
        best, bd = -1, dist + 1e-9
        for j, g in enumerate(gts):
            if used[j] or g["cls"] != d["cls"]:
                continue
            dd = np.hypot(px - g["cx"], py - g["cy"])
            if dd <= bd:
                best, bd = j, dd
        if best >= 0:
            used[best] = True
            tp[k] = True
    return tp


def prf(all_dets, all_gts, thresh=None):
    tp = fp = 0
    ngt = sum(len(g) for g in all_gts)
    for dets, gts in zip(all_dets, all_gts):
        if thresh is not None:
            dets = [d for d in dets if d["score"] > thresh]
        t = match_centre(dets, gts)
        tp += sum(t)
        fp += len(t) - sum(t)
    p = tp / max(1, tp + fp)
    r = tp / max(1, ngt)
    f = 2 * p * r / max(1e-12, p + r)
    return dict(precision=p, recall=r, f1=f, tp=tp, fp=fp, fn=ngt - tp, n_gt=ngt)


def sweep_thresh(all_dets, all_gts, candidates):
    """Greedy matching by score is threshold-independent for the surviving dets, so match once
    with all candidates and sweep."""
    scores, flags = [], []
    for dets, gts in zip(all_dets, all_gts):
        t = match_centre(dets, gts)
        scores += [d["score"] for d in dets]
        flags += t
    scores = np.asarray(scores, np.float64)
    flags = np.asarray(flags, bool)
    ngt = sum(len(g) for g in all_gts)
    res = []
    for th in candidates:
        m = scores > th
        tp = int(flags[m].sum()); fp = int(m.sum()) - tp
        p = tp / max(1, tp + fp); r = tp / max(1, ngt)
        res.append((th, 2 * p * r / max(1e-12, p + r), p, r))
    return res


def iou(a, b):
    ix = max(0.0, min(a[2], b[2]) - max(a[0], b[0]))
    iy = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    inter = ix * iy
    u = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / u if u > 0 else 0.0


def det_box(d):
    """Decoded box (continuous coordinates): golden.det_centre(d) +- (w/2, h/2)."""
    cx, cy = golden.det_centre(d)
    return (cx - d["w"] / 2, cy - d["h"] / 2, cx + d["w"] / 2, cy + d["h"] / 2)


def voc_ap(rec, prec):
    mrec = np.concatenate([[0.0], rec, [1.0]])
    mpre = np.concatenate([[0.0], prec, [0.0]])
    for i in range(len(mpre) - 2, -1, -1):
        mpre[i] = max(mpre[i], mpre[i + 1])
    idx = np.nonzero(mrec[1:] != mrec[:-1])[0]
    return float(np.sum((mrec[idx + 1] - mrec[idx]) * mpre[idx + 1]))


def map50(all_dets, all_gts, iou_thr=0.5, ncls=10):
    """VOC-style all-point AP per class (IoU >= 0.5, each GT matched at most once), mean over classes."""
    aps = []
    for c in range(ncls):
        preds = [(d["score"], i, det_box(d)) for i, dets in enumerate(all_dets) for d in dets if d["cls"] == c]
        gts = {i: [g["box"] for g in gl if g["cls"] == c] for i, gl in enumerate(all_gts)}
        npos = sum(len(v) for v in gts.values())
        used = {i: [False] * len(v) for i, v in gts.items()}
        preds.sort(key=lambda t: -t[0])
        tp = np.zeros(len(preds)); fp = np.zeros(len(preds))
        for k, (s, i, b) in enumerate(preds):
            best, bj = 0.0, -1
            for j, g in enumerate(gts[i]):
                o = iou(b, g)
                if o > best:
                    best, bj = o, j
            if best >= iou_thr and not used[i][bj]:
                used[i][bj] = True
                tp[k] = 1
            else:
                fp[k] = 1
        tpc, fpc = np.cumsum(tp), np.cumsum(fp)
        rec = tpc / max(1, npos)
        prec = tpc / np.maximum(tpc + fpc, 1e-12)
        aps.append(voc_ap(rec, prec) if npos > 0 else float("nan"))
    # classes without any GT (e.g. channels 7..9 of the 7-class PCB model, docs/pcb.md) are left out of the
    # mean, as in the COCO part of map_iou (np.nanmean); before stretch 6 they counted as AP 0 (bug_log S6-3)
    return float(np.nanmean(aps)), aps


# --------------------------------------------------------------------------- integer inference
_MODEL = None


def _init(model):
    global _MODEL
    _MODEL = model


def _run_one(img):
    return golden.run_network(img, _MODEL)


def run_int_heads(images, model, procs=4):
    """golden.run_network over a batch of uint8 images (multiprocessing). Returns (N,12|14,Hg,Wg) int64."""
    from multiprocessing import Pool
    with Pool(procs, initializer=_init, initargs=(model,)) as p:
        heads = p.map(_run_one, list(images), chunksize=8)
    return np.stack(heads)


# --------------------------------------------------------------------------- IoU-based mAP (stretch 5)
# docs/shapes.md §4. Boxes are decoded exactly as the hardware reports them: centre = golden.det_centre
# (v2 packet: 8c + dx, 8r + dy; v1: cell centre 8c+4, 8r+4), size = (w, h) from the packet, i.e. det_box(d);
# GT boxes are the continuous ink/shape boxes (x0, y0, x1+1, y1+1) of gt_list().
COCO_IOUS = np.round(np.linspace(0.5, 0.95, 10), 2)
COCO_RECALLS = np.linspace(0.0, 1.0, 101)


def iou_matrix(a, b):
    """IoU of every box in a (N,4) with every box in b (M,4), boxes (x0, y0, x1, y1) continuous."""
    a = np.asarray(a, np.float64).reshape(-1, 4)
    b = np.asarray(b, np.float64).reshape(-1, 4)
    ix = np.clip(np.minimum(a[:, None, 2], b[None, :, 2]) - np.maximum(a[:, None, 0], b[None, :, 0]), 0, None)
    iy = np.clip(np.minimum(a[:, None, 3], b[None, :, 3]) - np.maximum(a[:, None, 1], b[None, :, 1]), 0, None)
    inter = ix * iy
    aa = (a[:, 2] - a[:, 0]) * (a[:, 3] - a[:, 1])
    ab = (b[:, 2] - b[:, 0]) * (b[:, 3] - b[:, 1])
    u = aa[:, None] + ab[None, :] - inter
    return np.where(u > 0, inter / np.where(u > 0, u, 1), 0.0)


def coco_ap(tp, scores, npos):
    """COCO-style AP: precision envelope sampled at 101 recall points (pycocotools semantics)."""
    if npos == 0:
        return float("nan")
    if len(scores) == 0:
        return 0.0
    order = np.argsort(-np.asarray(scores, np.float64), kind="mergesort")
    tp = np.asarray(tp, np.float64)[order]
    tpc = np.cumsum(tp)
    fpc = np.cumsum(1 - tp)
    rc = tpc / npos
    pr = tpc / np.maximum(tpc + fpc, np.spacing(1))
    pr = np.maximum.accumulate(pr[::-1])[::-1]
    idx = np.searchsorted(rc, COCO_RECALLS, side="left")
    q = np.where(idx < len(pr), pr[np.minimum(idx, len(pr) - 1)], 0.0)
    return float(np.mean(q))


def coco_match(dets, gts, ious=COCO_IOUS, max_dets=100):
    """COCO greedy matching of one image: per class, detections by descending score (stable), at most
    max_dets per class; each det takes the unmatched same-class GT with the highest IoU >= t.
    Returns (kept det indices, tp array (len(kept), len(ious)) bool)."""
    kept, tps = [], []
    classes = sorted({d["cls"] for d in dets})
    for c in classes:
        di = [k for k in range(len(dets)) if dets[k]["cls"] == c]
        di = sorted(di, key=lambda k: -dets[k]["score"])[:max_dets]
        gb = [g["box"] for g in gts if g["cls"] == c]
        tp = np.zeros((len(di), len(ious)), bool)
        if gb:
            M = iou_matrix([det_box(dets[k]) for k in di], gb)
            for t, thr in enumerate(ious):
                used = np.zeros(len(gb), bool)
                for r in range(len(di)):
                    cand = np.where(used, -1.0, M[r])
                    j = int(np.argmax(cand))
                    if cand[j] >= min(thr, 1 - 1e-10):
                        used[j] = True
                        tp[r, t] = True
        kept += di
        tps.append(tp)
    return kept, (np.concatenate(tps) if tps else np.zeros((0, len(ious)), bool))


def map_iou(all_dets, all_gts, ncls=10, ious=COCO_IOUS, max_dets=100, thresh=None):
    """IoU-based detection quality from decoded boxes.

    Returns dict with
      ap[c][t]       COCO 101-point AP of class c at IoU ious[t] (COCO matching, max_dets per image/class)
      AP50, AP75     mean over classes at IoU 0.50 / 0.75 (COCO interpolation)
      mAP            COCO mAP@[.5:.95] = mean over classes and the 10 IoU thresholds
      voc_mAP50      VOC all-point AP at IoU 0.5 (map50(): VOC matching), mean over classes
      voc_AP50       per class
      prf50          P / R / F1 of the detections at IoU >= 0.5 (COCO matching, all detections given)
    thresh: if given, only detections with score > thresh are used (otherwise all local maxima)."""
    if thresh is not None:
        all_dets = [[d for d in dets if d["score"] > thresh] for dets in all_dets]
    per_cls = {c: ([], []) for c in range(ncls)}
    npos = np.zeros(ncls, int)
    for dets, gts in zip(all_dets, all_gts):
        for g in gts:
            npos[g["cls"]] += 1
        kept, tp = coco_match(dets, gts, ious, max_dets)
        for r, k in enumerate(kept):
            per_cls[dets[k]["cls"]][0].append(dets[k]["score"])
            per_cls[dets[k]["cls"]][1].append(tp[r])
    ap = np.zeros((ncls, len(ious)))
    for c in range(ncls):
        sc, tp = per_cls[c]
        tp = np.array(tp, bool).reshape(-1, len(ious))
        for t in range(len(ious)):
            ap[c, t] = coco_ap(tp[:, t], sc, npos[c])
    i50, i75 = int(np.argmin(np.abs(ious - 0.5))), int(np.argmin(np.abs(ious - 0.75)))
    ntp = int(sum(np.sum(np.array(per_cls[c][1], bool).reshape(-1, len(ious))[:, i50]) for c in range(ncls)))
    ndet = int(sum(len(per_cls[c][0]) for c in range(ncls)))
    p = ntp / max(1, ndet)
    r = ntp / max(1, int(npos.sum()))
    voc, voc_c = map50(all_dets, all_gts, 0.5, ncls)
    return dict(ious=[float(x) for x in ious], ap=ap.tolist(), npos=npos.tolist(),
                mAP=float(np.nanmean(ap)), AP50=float(np.nanmean(ap[:, i50])), AP75=float(np.nanmean(ap[:, i75])),
                AP_per_class=np.nanmean(ap, axis=1).tolist(), AP50_per_class=ap[:, i50].tolist(),
                AP75_per_class=ap[:, i75].tolist(), voc_mAP50=voc, voc_AP50=voc_c,
                prf50=dict(precision=p, recall=r, f1=2 * p * r / max(1e-12, p + r), tp=ntp, fp=ndet - ntp,
                           fn=int(npos.sum()) - ntp, dets=ndet),
                max_dets=max_dets, thresh=thresh)
