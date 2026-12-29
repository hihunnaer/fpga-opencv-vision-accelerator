"""QAT training of the streamdet CenterNet-style detector (CPU).

Schedule (epochs E): [0, float_ep) float  ->  [float_ep, E-exact_ep) fake-quant weights+acts
(activation scales still EMA-calibrated)  ->  [E-exact_ep, E) scales frozen, bias quantized
('exact' mode, mirrors golden.requant up to the 16-bit M0 approximation).

  PYTHONPATH=python python3 -m streamdet.train --epochs 20
"""
from __future__ import annotations

import argparse
import json
import math
import os
import time

import numpy as np
import torch
import torch.nn.functional as F

from . import data as D
from . import metrics as MT
from .model import ARCHS, NUM_CLASSES, OFFSET_SCALE, SIZE_SCALE, StreamDet, head_int_scale, head_to_int

GRID = 16


def make_targets(cls, box, ctr, grid_h=GRID, grid_w=GRID):
    """numpy -> torch targets. heat (N,10,gh,gw) float, ind (N,4) cell index, wh (N,4,4) = (w, h)/32 and
    (dx, dy)/8 with (dx, dy) = GT centre - cell centre (8gx+4, 8gy+4) in px (v2.2 offset head), mask (N,4)."""
    cls = torch.from_numpy(cls.astype(np.int64))
    box = torch.from_numpy(box.astype(np.float32))
    ctr = torch.from_numpy(ctr.astype(np.float32))
    mask = cls >= 0
    gx = torch.clamp(torch.floor(ctr[..., 0] / 8), 0, grid_w - 1)
    gy = torch.clamp(torch.floor(ctr[..., 1] / 8), 0, grid_h - 1)
    w = box[..., 2] - box[..., 0] + 1
    h = box[..., 3] - box[..., 1] + 1
    sigma = 0.35 + 0.15 * torch.maximum(w, h) / 8.0
    yy, xx = torch.meshgrid(torch.arange(grid_h).float(), torch.arange(grid_w).float(), indexing="ij")
    g = torch.exp(-((xx[None, None] - gx[..., None, None]) ** 2 + (yy[None, None] - gy[..., None, None]) ** 2)
                  / (2 * sigma[..., None, None] ** 2))  # (N,4,gh,gw)
    g = g * mask[..., None, None]
    oh = F.one_hot(cls.clamp_min(0), NUM_CLASSES).float() * mask[..., None]  # (N,4,10)
    heat = (g[:, :, None] * oh[..., None, None]).amax(dim=1)  # (N,10,gh,gw)
    ind = (gy * grid_w + gx).long()
    off = torch.stack([ctr[..., 0] - (8 * gx + 4), ctr[..., 1] - (8 * gy + 4)], -1)
    wh = torch.cat([torch.stack([w, h], -1) / SIZE_SCALE, off / OFFSET_SCALE], -1)
    return heat, ind, wh, mask


def focal_loss(logit, heat, cls_w=None):
    """cls_w (v2.5a, optional): per-class weight (NUM_CLASSES,) on both focal terms of that class's channel."""
    p = torch.sigmoid(logit).clamp(1e-4, 1 - 1e-4)
    pos = heat.eq(1).float()
    neg = 1 - pos
    pl = torch.log(p) * (1 - p) ** 2 * pos
    nl = torch.log(1 - p) * p ** 2 * (1 - heat) ** 4 * neg
    if cls_w is not None:
        w = cls_w.to(logit.dtype)[None, :, None, None]
        pl, nl = pl * w, nl * w
    npos = pos.sum().clamp_min(1)
    return -(pl.sum() + nl.sum()) / npos


def parse_cls_w(spec):
    """'2:2.0,5:1.5' -> tensor (NUM_CLASSES,) of class weights (others 1.0); None/'' -> None."""
    if not spec:
        return None
    w = torch.ones(NUM_CLASSES)
    for item in spec.split(","):
        k, v = item.split(":")
        w[int(k)] = float(v)
    return w


def loss_fn(out, heat, ind, wh, mask, size_w=1.0, off_w=1.0, cls_w=None):
    """Focal loss on the heatmap + L1 on (w, h)/32 at the GT cells; with a 14-channel head (v2.2) also
    L1 on the centre offset (dx, dy)/8 at the GT cells, weighted off_w. Returns (loss, focal, size, offset)."""
    lf = focal_loss(out[:, :NUM_CLASSES], heat, cls_w)
    n = out.shape[0]
    nreg = out.shape[1] - NUM_CLASSES                    # 2 (w, h) or 4 (w, h, dx, dy)
    sz = out[:, NUM_CLASSES:].reshape(n, nreg, -1)       # (N,nreg,HW)
    pred = torch.gather(sz, 2, ind[:, None, :].expand(n, nreg, ind.shape[1])).permute(0, 2, 1)  # (N,4,nreg)
    m = mask[..., None].float()
    den = m.sum().clamp_min(1)
    ls = (torch.abs(pred[..., :2] - wh[..., :2]) * m).sum() / den
    lo = (torch.abs(pred[..., 2:] - wh[..., 2:nreg]) * m).sum() / den if nreg > 2 else torch.zeros(())
    return lf + size_w * ls + off_w * lo, lf.detach(), ls.detach(), lo.detach()


@torch.no_grad()
def predict_int(model, images, bs=200):
    """Run the torch model and return int-domain heads (N,12|14,Hg,Wg) as numpy (float64)."""
    model.eval()
    outs = []
    for i in range(0, len(images), bs):
        x = torch.from_numpy(images[i:i + bs]).to(next(model.parameters()).dtype)
        if x.ndim == 3:                  # (N,H,W) grey; PCB pairs are already (N,2,H,W)
            x = x[:, None]
        o = model(x)
        if model.mode == "float":
            o = o * head_int_scale(o.shape[1], o.dtype)[None, :, None, None]
        else:
            o = head_to_int(o)
        outs.append(o.numpy().astype(np.float64))
    model.train()
    return np.concatenate(outs)


def quick_eval(model, d, n=None):
    heads = predict_int(model, d["images"][:n] if n else d["images"])
    gts = [MT.gt_list(d, i) for i in range(len(heads))]
    dets = [MT.peaks_fast(h, -1e9) for h in heads]
    cands = np.arange(-1024, 1024, 16)
    res = MT.sweep_thresh(dets, gts, cands)
    best = max(res, key=lambda t: t[1])
    return dict(thresh=float(best[0]), f1=best[1], p=best[2], r=best[3])


def augment(x, rng, per_channel=False):
    """Photometric augmentation on uint8-valued float batch (keeps geometry => targets unchanged):
    random gain/offset, keeps digit polarity. per_channel (PCB pairs): independent gain/offset for
    the reference and the test channel (illumination differs between the two captures)."""
    n = x.shape[0]
    c = x.shape[1] if per_channel else 1
    gain = torch.from_numpy(rng.uniform(0.75, 1.25, (n, c, 1, 1)).astype(np.float32))
    off = torch.from_numpy(rng.uniform(-25, 25, (n, c, 1, 1)).astype(np.float32))
    return torch.clamp(torch.round(x * gain + off), 0, 255)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--epochs", type=int, default=20)
    ap.add_argument("--float-epochs", type=int, default=4)
    ap.add_argument("--exact-epochs", type=int, default=4)
    ap.add_argument("--bs", type=int, default=64)
    ap.add_argument("--lr", type=float, default=3e-3)
    ap.add_argument("--wd", type=float, default=1e-5)
    ap.add_argument("--size-w", type=float, default=1.0)
    ap.add_argument("--off-w", type=float, default=1.0, help="weight of the centre-offset L1 loss (14-channel head)")
    ap.add_argument("--off-detach", action="store_true",
                    help="v2.5a: the offset loss trains only the offset rows of the head (stop-gradient into the trunk)")
    ap.add_argument("--cls-w", default="",
                    help="v2.5a: per-class focal-loss weights 'class:weight,...' (e.g. '2:2.0' = PCB mousebite x2)")
    ap.add_argument("--wmax", type=int, default=7)
    ap.add_argument("--ntrain", type=int, default=None)
    ap.add_argument("--fresh", type=int, default=0,
                    help="if >0: regenerate the training scenes every N epochs with a new seed (more diversity)")
    ap.add_argument("--out", default="model/streamdet_qat.pt")
    ap.add_argument("--arch", choices=sorted(ARCHS), default="default",
                    help="network (nano = iCE40 UP5K variant, docs/nano.md)")
    ap.add_argument("--specs", help="JSON list of [cin, cout, k, pool, kind] (architecture exploration; "
                                    "overrides --arch)")
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--threads", type=int, default=4)
    ap.add_argument("--quick-val", type=int, default=500, help="validation scenes evaluated after every epoch")
    ap.add_argument("--aug-per-channel", action="store_true",
                    help="independent photometric augmentation per input channel (PCB pairs, docs/pcb.md)")
    ap.add_argument("--channels", default=None,
                    help="comma list of input channels to keep (e.g. '1' = test image only: the single-channel "
                         "baseline of docs/pcb.md); default all")
    ap.add_argument("--data-prefix", default="",
                    help="dataset name prefix in build/data (e.g. 'shapes_' -> shapes_train / shapes_val, "
                         "docs/shapes.md); the head grid follows the image size")
    ap.add_argument("--save-exact-ckpts", action="store_true",
                    help="also save a checkpoint after every 'exact' epoch (<out>_ep<N>.pt; checkpoint "
                         "selection on the validation set, reports/pcb.md v2.1)")
    a = ap.parse_args()
    torch.manual_seed(a.seed)
    torch.set_num_threads(a.threads)
    rng = np.random.default_rng(a.seed)
    import streamdet.model as M
    M.WMAX = a.wmax

    tr = D.load(a.data_prefix + "train")
    va = D.load(a.data_prefix + "val")
    if a.ntrain:
        tr = {k: v[:a.ntrain] for k, v in tr.items()}
    if a.channels is not None:
        chs = [int(c) for c in a.channels.split(",")]
        for d in (tr, va):
            d["images"] = np.ascontiguousarray(d["images"][:, chs] if len(chs) > 1 else d["images"][:, chs[0]])
    def prep(d):
        gh, gw = d["images"].shape[-2] // 8, d["images"].shape[-1] // 8
        heat, ind, wh, mask = make_targets(d["cls"], d["box"], d["ctr"], gh, gw)
        x = torch.from_numpy(d["images"])
        return (x[:, None] if x.ndim == 3 else x), heat, ind, wh, mask
    X, HEAT, IND, WH, MASK = prep(tr)
    N = len(X)
    specs = [tuple(x) for x in json.loads(a.specs)] if a.specs else ARCHS[a.arch]
    model = StreamDet(wmax=a.wmax, specs=specs)
    model.offset_detach = a.off_detach
    cls_w = parse_cls_w(a.cls_w)
    opt = torch.optim.AdamW(model.parameters(), lr=a.lr, weight_decay=a.wd)
    steps_per_ep = N // a.bs
    total = steps_per_ep * a.epochs
    warm = min(300, total // 20)
    sched = torch.optim.lr_scheduler.LambdaLR(
        opt, lambda s: (s + 1) / warm if s < warm else 0.5 * (1 + math.cos(math.pi * (s - warm) / max(1, total - warm))) * 0.98 + 0.02)
    log = []
    t0 = time.time()
    for ep in range(a.epochs):
        if a.fresh and ep > 0 and ep % a.fresh == 0 and not a.data_prefix:
            d = D.gen_split_parallel("train", N, D.SEEDS["train"] + 100 * ep)
            X, HEAT, IND, WH, MASK = prep(d)
        if ep < a.float_epochs:
            model.mode = "float"
        elif ep < a.epochs - a.exact_epochs:
            model.mode = "qat"
        else:
            if model.mode != "exact":
                model.freeze_scales()
            model.mode = "exact"
        perm = torch.from_numpy(rng.permutation(N))
        tl = tf = ts = to = 0.0
        te = time.time()
        for b in range(steps_per_ep):
            idx = perm[b * a.bs:(b + 1) * a.bs]
            x = augment(X[idx].float(), rng, a.aug_per_channel)
            out = model(x)
            loss, lf, ls, lo = loss_fn(out, HEAT[idx], IND[idx], WH[idx], MASK[idx], a.size_w, a.off_w, cls_w)
            opt.zero_grad(set_to_none=True)
            loss.backward()
            torch.nn.utils.clip_grad_norm_(model.parameters(), 5.0)
            opt.step()
            sched.step()
            tl += loss.item(); tf += lf.item(); ts += ls.item(); to += lo.item()
        q = quick_eval(model, va, a.quick_val)
        rec = dict(epoch=ep, mode=model.mode, loss=tl / steps_per_ep, focal=tf / steps_per_ep,
                   size=ts / steps_per_ep, offset=to / steps_per_ep, val=q, t_epoch=time.time() - te, t_total=time.time() - t0,
                   s_out=[float(l.s_out) for l in model.layers[:-1]])
        log.append(rec)
        print(json.dumps(rec), flush=True)
        if a.save_exact_ckpts and model.mode == "exact":
            os.makedirs(os.path.dirname(a.out) or ".", exist_ok=True)
            ck = dict(state=model.state_dict(), wmax=a.wmax, args=vars(a), log=list(log))
            if a.specs or a.arch != "default":
                ck["specs"] = [list(x) for x in specs]
            torch.save(ck, a.out[:-3] + f"_ep{ep + 1}.pt")
    os.makedirs(os.path.dirname(a.out), exist_ok=True)
    ck = dict(state=model.state_dict(), wmax=a.wmax, args=vars(a), log=log)
    if a.specs or a.arch != "default":
        ck["specs"] = [list(x) for x in specs]
    torch.save(ck, a.out)
    print(f"saved {a.out}; train time {time.time() - t0:.1f}s")


if __name__ == "__main__":
    main()
