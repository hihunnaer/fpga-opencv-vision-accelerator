"""v2.5a diagnosis of the PCB mousebite regression on the VALIDATION set only (reports/pcb.md §v2.5a).

  PYTHONPATH=python python3 -m streamdet.diag_pcb --val pcb_val --cand v21=build/pcb/v21/pcb_e45_ep45.pt \
      --cand v22=build/pcb/v22/pcb_e45_ep43.pt --report build/pcb/v25/diag

For every checkpoint ('exact' fake-quant heads, same as select_pcb):
  * centre P/R/F1 at the plateau THRESH (select_pcb rule), per-class P/R/F1;
  * the same with the decoded offset ignored (dx = dy = cell centre) -> how much of the per-class change is
    caused by the offset moving matched centres beyond the 8 px match radius;
  * per-class oracle thresholds on val (upper bound of what a per-class THRESH could gain);
  * mousebite error breakdown at the plateau THRESH: missed GT with no detection of any class within 8 px,
    missed GT with a detection of another class within 8 px (class confusion), false positives;
  * mean |offset error| (px) of matched detections per class;
  * val focal loss restricted to the GT-peak cells of each class (logit quality at the object centre).
Refuses a --val name containing 'test'.
"""
from __future__ import annotations

import argparse
import json

import numpy as np
import torch

from . import data as D
from . import golden
from . import metrics as MT
from .eval_pcb import per_class_prf
from .export import load_ckpt
from .pcb import CLASS_NAMES, NCLS
from .train import predict_int

MB = CLASS_NAMES.index("mousebite")


def plateau(dets, gts):
    res = MT.sweep_thresh(dets, gts, np.arange(-4096, 4097, 2))
    best = max(r[1] for r in res)
    ties = [r for r in res if r[1] >= best - 1e-12]
    return int(ties[len(ties) // 2][0]), best


def centre_only(dets):
    out = []
    for ds in dets:
        out.append([dict(d, dx=golden.OFS_CENTRE, dy=golden.OFS_CENTRE) for d in ds])
    return out


def analyse(dets, gts):
    th, _ = plateau(dets, gts)
    dth = [[d for d in ds if d["score"] > th] for ds in dets]
    c = MT.prf(dth, gts)
    pc = {CLASS_NAMES[k]: per_class_prf(dth, gts, k) for k in range(NCLS)}
    return th, dth, c, pc


def oracle_per_class(dets, gts):
    """Best F1 when each class has its own threshold (coordinate ascent, 3 passes, on val)."""
    cand = np.arange(-2048, 2049, 8)
    ths = {k: plateau(dets, gts)[0] for k in range(NCLS)}
    def f1(ths):
        dth = [[d for d in ds if d["score"] > ths[d["cls"]]] for ds in dets]
        return MT.prf(dth, gts)["f1"]
    best = f1(ths)
    # per-class matching is independent of other classes (match only same class) -> optimise each alone
    for _ in range(2):
        for k in range(NCLS):
            dk = [[d for d in ds if d["cls"] == k] for ds in dets]
            gk = [[g for g in gs if g["cls"] == k] for gs in gts]
            sc, fl = [], []
            for ds, gs in zip(dk, gk):
                sc += [d["score"] for d in ds]; fl += MT.match_centre(ds, gs)
            sc = np.asarray(sc); fl = np.asarray(fl, bool)
            tp_other = fp_other = 0
            for ds, gs in zip(dets, gts):
                o = [d for d in ds if d["cls"] != k and d["score"] > ths[d["cls"]]]
                t = MT.match_centre(o, [g for g in gs if g["cls"] != k])
                tp_other += sum(t); fp_other += len(t) - sum(t)
            ngt = sum(len(g) for g in gts)
            bt, bf = ths[k], -1
            for t in cand:
                m = sc > t
                tp = tp_other + int(fl[m].sum()); fp = fp_other + int(m.sum()) - int(fl[m].sum())
                p = tp / max(1, tp + fp); r = tp / ngt
                f = 2 * p * r / max(1e-12, p + r)
                if f > bf + 1e-12:
                    bf, bt = f, int(t)
            ths[k] = bt
        best = f1(ths)
    return best, {CLASS_NAMES[k]: v for k, v in ths.items()}


def mb_breakdown(dth, gts):
    miss_none = miss_conf = tp = 0
    fp = 0
    for ds, gs in zip(dth, gts):
        dm = [d for d in ds if d["cls"] == MB]
        gm = [g for g in gs if g["cls"] == MB]
        t = MT.match_centre(dm, gm)
        tp += sum(t); fp += len(t) - sum(t)
        # which GT were matched
        order = sorted(range(len(dm)), key=lambda k: -dm[k]["score"])
        used = [False] * len(gm)
        for k in order:
            px, py = golden.det_centre(dm[k]); best, bd = -1, 8 + 1e-9
            for j, g in enumerate(gm):
                if used[j]:
                    continue
                dd = np.hypot(px - g["cx"], py - g["cy"])
                if dd <= bd:
                    best, bd = j, dd
            if best >= 0:
                used[best] = True
        for j, g in enumerate(gm):
            if used[j]:
                continue
            near = [d for d in ds if np.hypot(golden.det_centre(d)[0] - g["cx"], golden.det_centre(d)[1] - g["cy"]) <= 8]
            if any(d["cls"] != MB for d in near):
                miss_conf += 1
            else:
                miss_none += 1
    return dict(n_gt=sum(1 for gs in gts for g in gs if g["cls"] == MB), tp=tp, fp=fp,
                miss_no_det=miss_none, miss_other_class=miss_conf)


def offset_err(dth, gts):
    err = {k: [] for k in range(NCLS)}
    for ds, gs in zip(dth, gts):
        for k in range(NCLS):
            dk = [d for d in ds if d["cls"] == k]
            gk = [g for g in gs if g["cls"] == k]
            for d in dk:
                px, py = golden.det_centre(d)
                if gk:
                    e = min(np.hypot(px - g["cx"], py - g["cy"]) for g in gk)
                    if e <= 8:
                        err[k].append(e)
    return {CLASS_NAMES[k]: (float(np.mean(v)) if v else None) for k, v in err.items()}


def peak_focal(heads, va):
    """Per class: mean -log sigmoid(logit) at the GT cell (positive-cell focal term without the (1-p)^2 factor)
    and the mean int logit there."""
    out = {}
    for k in range(NCLS):
        lg = []
        for i in range(len(heads)):
            for j in range(va["cls"].shape[1]):
                if int(va["cls"][i, j]) != k:
                    continue
                cx, cy = va["ctr"][i, j]
                gx = int(min(max(np.floor(cx / 8), 0), heads.shape[3] - 1))
                gy = int(min(max(np.floor(cy / 8), 0), heads.shape[2] - 1))
                lg.append(heads[i, k, gy, gx] / 256.0)
        lg = np.asarray(lg)
        out[CLASS_NAMES[k]] = dict(mean_logit=float(lg.mean()), nll=float(np.mean(np.log1p(np.exp(-lg)))))
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--val", required=True)
    ap.add_argument("--cand", action="append", default=[])
    ap.add_argument("--report", required=True)
    ap.add_argument("--threads", type=int, default=2)
    a = ap.parse_args()
    if "test" in a.val:
        raise SystemExit("diag_pcb: diagnosis must not use the test set")
    torch.set_num_threads(a.threads)
    va = D.load(a.val)
    gts = [MT.gt_list(va, i) for i in range(len(va["images"]))]
    out = {}
    for c in a.cand:
        lab, path = c.split("=", 1)
        model, _ = load_ckpt(path)
        heads = predict_int(model, va["images"], bs=50)
        dets = [MT.peaks_fast(h, -32769) for h in heads]
        th, dth, cc, pc = analyse(dets, gts)
        r = dict(ckpt=path, nch=int(heads.shape[1]), thresh=th, p=cc["precision"], r=cc["recall"], f1=cc["f1"],
                 per_class={k: dict(p=v["precision"], r=v["recall"], f1=v["f1"]) for k, v in pc.items()},
                 mousebite=mb_breakdown(dth, gts), offset_err_px=offset_err(dth, gts), peak=peak_focal(heads, va))
        if heads.shape[1] > 12:
            th2, _, c2, pc2 = analyse(centre_only(dets), gts)
            r["no_offset"] = dict(thresh=th2, f1=c2["f1"], per_class_f1={k: v["f1"] for k, v in pc2.items()})
        ob, ths = oracle_per_class(dets, gts)
        r["oracle_per_class_thresh"] = dict(f1=ob, thresh=ths)
        out[lab] = r
        print(lab, json.dumps(r), flush=True)
    with open(a.report + ".json", "w") as f:
        json.dump(out, f, indent=1)
    L = [f"Validation set `{a.val}` only. Centre metrics at the plateau THRESH (select_pcb rule).", "",
         "| model | head | THRESH | P / R / F1 | mousebite P / R / F1 | MB TP / FP / miss(no det) / miss(other cls) | "
         "F1 with offset ignored (MB) | per-class-THRESH oracle F1 (MB thr) | MB mean logit @GT cell | MB offset err px |",
         "|---|---|---|---|---|---|---|---|---|---|"]
    for lab, r in out.items():
        m = r["per_class"]["mousebite"]; b = r["mousebite"]
        no = (f"{r['no_offset']['f1']:.4f} ({r['no_offset']['per_class_f1']['mousebite']:.3f})" if "no_offset" in r else "—")
        o = r["oracle_per_class_thresh"]
        L.append(f"| {lab} | {r['nch']} | {r['thresh']} | {r['p']:.3f} / {r['r']:.3f} / {r['f1']:.4f} | "
                 f"{m['p']:.3f} / {m['r']:.3f} / {m['f1']:.3f} | {b['tp']} / {b['fp']} / {b['miss_no_det']} / {b['miss_other_class']} | "
                 f"{no} | {o['f1']:.4f} ({o['thresh']['mousebite']}) | {r['peak']['mousebite']['mean_logit']:.2f} | "
                 f"{r['offset_err_px']['mousebite']:.2f} |")
    with open(a.report + ".md", "w") as f:
        f.write("\n".join(L) + "\n")
    print("\n".join(L))


if __name__ == "__main__":
    main()
