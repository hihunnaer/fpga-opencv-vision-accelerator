"""Model selection for the PCB detector on the VALIDATION set only (v2.1 clean protocol, reports/pcb.md).

  PYTHONPATH=python python3 -m streamdet.select_pcb --val pcb_val [--channels 1] \
      --cand e30_ep27=build/pcb/v21/x_ep27.pt --cand ... --report build/pcb/v21/sel_x

For every candidate checkpoint: PyTorch 'exact' fake-quant heads on every pair of <val> (agrees with the
integer model within 1e-4 on every metric, reports/pcb_quality.md), all local maxima (contract §3 peak rule),
THRESH = middle of the centre-F1 plateau (the rule of export.py), then centre P/R/F1 overall and per class
at that THRESH and centre mAP (all maxima). Never reads the test set (refuses a --val name containing 'test').
"""
from __future__ import annotations

import argparse
import json
import time

import numpy as np
import torch

from . import data as D
from . import metrics as MT
from .eval_pcb import centre_ap, per_class_prf
from .export import load_ckpt
from .pcb import CLASS_NAMES, NCLS
from .train import predict_int


def evaluate(ckpt, va, gts):
    model, _ = load_ckpt(ckpt)
    heads = predict_int(model, va["images"], bs=50)
    dets = [MT.peaks_fast(h, -32769) for h in heads]
    res = MT.sweep_thresh(dets, gts, np.arange(-4096, 4097))
    best = max(r[1] for r in res)
    ties = [r for r in res if r[1] >= best - 1e-12]
    th = int(ties[len(ties) // 2][0])
    dth = [[d for d in ds if d["score"] > th] for ds in dets]
    c = MT.prf(dth, gts)
    pc = {CLASS_NAMES[k]: per_class_prf(dth, gts, k)["f1"] for k in range(NCLS)}
    return dict(ckpt=ckpt, thresh=th, precision=c["precision"], recall=c["recall"], f1=c["f1"],
                centre_mAP=centre_ap(dets, gts), per_class_f1=pc)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--val", required=True, help="validation set name in build/data (e.g. pcb_val)")
    ap.add_argument("--channels", default=None, help="input channel(s) to keep (1 = test-only baseline)")
    ap.add_argument("--cand", action="append", default=[], help="label=checkpoint path")
    ap.add_argument("--cands-from", action="append", default=[],
                    help="checkpoint stem: adds every <stem>_ep<N>.pt (train.py --save-exact-ckpts) as candidate")
    ap.add_argument("--report", required=True)
    ap.add_argument("--threads", type=int, default=2)
    ap.add_argument("--copy-best-to", default=None, help="copy the val-best checkpoint here (e.g. model/pcb_qat.pt)")
    a = ap.parse_args()
    if "test" in a.val:
        raise SystemExit("select_pcb: model selection must not use the test set")
    import glob
    import re
    for stem in a.cands_from:
        eps = sorted((int(re.search(r"_ep(\d+)\.pt$", p).group(1)), p) for p in glob.glob(stem + "_ep*.pt"))
        a.cand += [f"{stem.split('/')[-1]}_ep{e}={p}" for e, p in eps]
    if not a.cand:
        raise SystemExit("select_pcb: no candidates")
    torch.set_num_threads(a.threads)
    t0 = time.time()
    va = D.load(a.val)
    if a.channels is not None:
        chs = [int(c) for c in a.channels.split(",")]
        va["images"] = va["images"][:, chs] if len(chs) > 1 else va["images"][:, chs[0]]
    gts = [MT.gt_list(va, i) for i in range(len(va["images"]))]
    out = dict(val=a.val, n_pairs=len(va["images"]), n_gt=sum(len(g) for g in gts), channels=a.channels, cands={})
    for c in a.cand:
        lab, path = c.split("=", 1)
        out["cands"][lab] = evaluate(path, va, gts)
        r = out["cands"][lab]
        print(f"{lab}: THRESH {r['thresh']} P {r['precision']:.4f} R {r['recall']:.4f} F1 {r['f1']:.4f} "
              f"cmAP {r['centre_mAP']:.4f} " + " ".join(f"{k}={v:.3f}" for k, v in r["per_class_f1"].items()),
              flush=True)
    best = max(out["cands"], key=lambda k: (round(out["cands"][k]["f1"], 6), -list(out["cands"]).index(k)))
    out["best_by_val_f1"] = best
    with open(a.report + ".json", "w") as f:
        json.dump(out, f, indent=1)
    L = [f"Validation set `{a.val}` ({out['n_pairs']} pairs, {out['n_gt']} defects), channels {a.channels or 'all'}", "",
         "| candidate | THRESH | P / R / F1 (centre) | centre mAP | " + " | ".join(CLASS_NAMES) + " |",
         "|---|---|---|---|" + "---|" * NCLS]
    for k, r in out["cands"].items():
        L.append(f"| {'**' + k + '**' if k == best else k} | {r['thresh']} | {r['precision']:.3f} / {r['recall']:.3f} / "
                 f"{r['f1']:.4f} | {r['centre_mAP']:.4f} | " + " | ".join(f"{v:.3f}" for v in r["per_class_f1"].values()) + " |")
    with open(a.report + ".md", "w") as f:
        f.write("\n".join(L) + "\n")
    print("\n".join(L))
    if a.copy_best_to:
        import shutil
        shutil.copyfile(out["cands"][best]["ckpt"], a.copy_best_to)
        print(f"copied {out['cands'][best]['ckpt']} -> {a.copy_best_to}")
    print(f"best by val F1: {best}; {time.time() - t0:.1f} s")


if __name__ == "__main__":
    main()
