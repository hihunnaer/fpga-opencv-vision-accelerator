"""v2.5a: IoU metrics of PCB checkpoints on the VALIDATION set (informational; the selection rule is centre F1).

  PYTHONPATH=python python3 -m streamdet.val_iou_pcb --val pcb_val --cand lab=ckpt[:THRESH] ... --report out

Per checkpoint ('exact' fake-quant heads): centre P/R/F1 and VOC mAP@0.5 / COCO AP75 / COCO mAP@[.5:.95] at the
given THRESH and over all local maxima (eval_pcb.row). Refuses a --val name containing 'test'.
"""
from __future__ import annotations

import argparse
import json

import torch

from . import data as D
from . import metrics as MT
from .eval_pcb import row
from .export import load_ckpt
from .train import predict_int


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--val", required=True)
    ap.add_argument("--cand", action="append", default=[], help="label=ckpt:THRESH")
    ap.add_argument("--report", required=True)
    ap.add_argument("--threads", type=int, default=1)
    a = ap.parse_args()
    if "test" in a.val:
        raise SystemExit("val_iou_pcb: must not use the test set")
    torch.set_num_threads(a.threads)
    va = D.load(a.val)
    gts = [MT.gt_list(va, i) for i in range(len(va["images"]))]
    out = {}
    L = [f"`{a.val}` only (informational).", "",
         "| model | THRESH | centre P / R / F1 | VOC mAP@0.5 @THRESH / all | AP75 all | COCO mAP @THRESH / all |",
         "|---|---|---|---|---|---|"]
    for c in a.cand:
        lab, rest = c.split("=", 1)
        path, th = rest.rsplit(":", 1)
        th = int(th)
        model, _ = load_ckpt(path)
        heads = predict_int(model, va["images"], bs=50)
        dall = [MT.peaks_fast(h, -32769) for h in heads]
        dth = [[d for d in ds if d["score"] > th] for ds in dall]
        r_th, r_all = row(lab, dth, gts), row(lab, dall, gts)
        out[lab] = dict(ckpt=path, thresh=th, centre=r_th["c"], voc_th=r_th["m"]["voc_mAP50"], voc_all=r_all["m"]["voc_mAP50"],
                        ap75_all=r_all["m"]["AP75"], coco_th=r_th["m"]["mAP"], coco_all=r_all["m"]["mAP"])
        o = out[lab]
        L.append(f"| {lab} | {th} | {o['centre']['precision']:.3f} / {o['centre']['recall']:.3f} / {o['centre']['f1']:.4f} | "
                 f"{o['voc_th']:.3f} / {o['voc_all']:.3f} | {o['ap75_all']:.3f} | {o['coco_th']:.3f} / {o['coco_all']:.3f} |")
        print(L[-1], flush=True)
    json.dump(out, open(a.report + ".json", "w"), indent=1, default=float)
    open(a.report + ".md", "w").write("\n".join(L) + "\n")


if __name__ == "__main__":
    main()
