#!/usr/bin/env python3
"""v2.0 demo figures from RTL output (rimg_top Verilator build, debug stream on):
  docs/img/v2_range_clusters.png  range image, RTL clusters (provisional labels resolved by the RTL parent table)
                                  and ground truth, scene seed 500 (a quality test scene)
  docs/img/v2_bev.png             bird's-eye view: obstacle points + RTL 3D boxes (x/y min/max from the object
                                  records), ground-truth object centres
  docs/img/v2_moving_car.gif      12 frames of a car driving past the sensor (RTL boxes per frame)
Colours separate neighbouring clusters only (instance colouring, cluster index mod 10); grey = not in an object.
Writes reports/v2/demo.json (RTL == model per frame)."""
import json
import os
import sys

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tb", "v2"))
import matplotlib  # noqa: E402
matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import imageio.v2 as imageio  # noqa: E402

import rimg_io as IO  # noqa: E402
from golden import lidar_sim as L  # noqa: E402
from golden import rimg_model as M  # noqa: E402

R, C = 32, 1024
BUILD = os.path.join(ROOT, "build", "vl_rimg_sva")
WORK = os.path.join(ROOT, "build", "v2_demo")
IMG = os.path.join(ROOT, "docs", "img")
PAL = ["#4E79A7", "#F28E2B", "#E15759", "#76B7B2", "#59A14F", "#EDC948", "#B07AA1", "#FF9DA7", "#9C755F", "#2F4B7C"]


def rtl_run(words_list, cfg, tag):
    os.makedirs(WORK, exist_ok=True)
    frames = [dict(beats=IO.beats_of(w, R, C), writes=IO.cfg_writes(cfg) if i == 0 else [], mode=1)
              for i, w in enumerate(words_list)]
    inp, outp = os.path.join(WORK, f"{tag}.in"), os.path.join(WORK, f"{tag}.out")
    IO.write_input(inp, frames, R, C)
    rc, log = IO.run(BUILD, inp, outp, seed=5, gap=0.1, bp=0.2, extra=["--cov-file", os.path.join(WORK, f"{tag}.cov")])
    if rc:
        raise SystemExit(log)
    obj, dbg, regs = IO.read_output(outp)
    of, orest = IO.split_obj(obj)
    df, drest = IO.split_dbg(dbg)
    core = M.Core(cfg)
    out = []
    # every fed frame must have exactly one footer and one debug dump (zip() below would silently truncate)
    counts = dict(fed=len(words_list), footers=len(of), dumps=len(df), leftover=len(orest) + len(drest),
                  frame_count_reg=regs.get(0x2C))
    for w, o, d in zip(words_list, of, df):
        fe, res = M.run_frame(w, cfg, core)
        dd = IO.decode_dbg(d, R, C)
        lab = IO.resolve(dd["labels"], dd["dump"])
        recs, _ = IO.decode_obj_frame(o)
        ids, cnt = np.unique(lab[lab > 0], return_counts=True)
        keep = ids[cnt >= cfg.n_min]
        out.append(dict(fe=fe, lab=np.where(np.isin(lab, keep), lab, 0), recs=recs,
                        exact=IO.compare_frame(fe, res, o, d) == []))
    return out, counts


def colour_labels(lab):
    rgb = np.full(lab.shape + (3,), 0.85)
    ids = sorted(set(lab[lab > 0].tolist()))
    for i, l in enumerate(ids):
        h = PAL[i % len(PAL)].lstrip("#")
        rgb[lab == l] = [int(h[k:k + 2], 16) / 255 for k in (0, 2, 4)]
    return rgb


def bev(ax, fe, recs, sc=None, lim=40):
    obst = fe["obst"].astype(bool)
    gnd = fe["cls"] == 1
    ax.scatter(fe["xcm"][gnd] / 100, fe["ycm"][gnd] / 100, s=0.3, c="#C8C8C8", lw=0)
    ax.scatter(fe["xcm"][obst] / 100, fe["ycm"][obst] / 100, s=0.8, c="#505050", lw=0)
    for i, r in enumerate(recs):
        xmn, xmx, ymn, ymx = r[5] / 100, r[6] / 100, r[7] / 100, r[8] / 100
        ax.add_patch(plt.Rectangle((xmn, ymn), xmx - xmn, ymx - ymn, fill=False, ec=PAL[i % len(PAL)], lw=1.2))
    if sc is not None:
        for o in sc.objects.values():
            ax.plot(*o["center"], marker="+", c="#000000", ms=4, lw=0)
    ax.plot(0, 0, marker="^", c="#E15759", ms=7)
    ax.set_xlim(-lim, lim); ax.set_ylim(-lim, lim); ax.set_aspect("equal")
    ax.set_xlabel("x (m)"); ax.set_ylabel("y (m)")


def main():
    os.makedirs(IMG, exist_ok=True)
    cfg = M.Cfg()
    sc, fr = L.scan(500)
    w = L.to_stream(fr["range_q"], fr["intensity"])
    res_l, cnt_scene = rtl_run([w], cfg, "scene")
    res = res_l[0]
    fig, ax = plt.subplots(3, 1, figsize=(14, 6.2), sharex=True)
    rq = fr["range_q"] * 0.002
    ax[0].imshow(np.where(rq > 0, rq, np.nan), aspect="auto", origin="lower", cmap="viridis", vmax=60,
                 interpolation="nearest")
    ax[0].set_title("range image (m), ring vs azimuth column; white = no return")
    ax[1].imshow(colour_labels(res["lab"].T), aspect="auto", origin="lower", interpolation="nearest")
    ax[1].set_title(f"RTL clusters ({len(res['recs'])} objects with >= {cfg.n_min} points; grey = ground / filtered / no return)")
    ax[2].imshow(colour_labels(fr["gt_obj"] * (fr["range_q"] > 0)), aspect="auto", origin="lower", interpolation="nearest")
    ax[2].set_title("ground truth objects (simulator)")
    for a in ax:
        a.set_ylabel("ring")
    ax[2].set_xlabel("azimuth column")
    fig.tight_layout()
    fig.savefig(os.path.join(IMG, "v2_range_clusters.png"), dpi=90)
    plt.close(fig)
    fig, ax = plt.subplots(figsize=(7, 7))
    bev(ax, res["fe"], res["recs"], sc)
    ax.set_title("BEV: obstacles (dark), ground (light), RTL boxes, + GT centre", fontsize=10)
    fig.tight_layout()
    fig.savefig(os.path.join(IMG, "v2_bev.png"), dpi=90)
    plt.close(fig)
    # moving car
    ws, scs = [], []
    for k in range(12):
        s2, f2 = L.scan(77, moving_car_x=-22.0 + 4.0 * k, wrap_car=False)
        ws.append(L.to_stream(f2["range_q"], f2["intensity"]))
        scs.append(s2)
    seq, cnt = rtl_run(ws, cfg, "moving")
    frames = []
    for k, (r2, s2) in enumerate(zip(seq, scs)):
        fig, ax = plt.subplots(figsize=(5, 5))
        bev(ax, r2["fe"], r2["recs"], None, lim=25)
        ax.set_title(f"frame {k}: RTL boxes")
        fig.tight_layout()
        fig.canvas.draw()
        frames.append(np.asarray(fig.canvas.buffer_rgba())[..., :3].copy())
        plt.close(fig)
    imageio.mimsave(os.path.join(IMG, "v2_moving_car.gif"), frames, duration=0.4, loop=0)
    rep = dict(scene_exact=res["exact"] and cnt_scene["footers"] == 1 and cnt_scene["dumps"] == 1,
               moving_frames=len(ws), moving_footers=cnt["footers"], moving_dumps=cnt["dumps"],
               moving_leftover_beats=cnt["leftover"], frame_count_reg=cnt["frame_count_reg"],
               moving_exact=sum(r["exact"] for r in seq), scene_objects=len(res["recs"]))
    rep["counts_ok"] = (rep["moving_footers"] == rep["moving_dumps"] == rep["frame_count_reg"] == len(ws)
                        and rep["moving_leftover_beats"] == 0)
    json.dump(rep, open(os.path.join(ROOT, "reports", "v2", "demo.json"), "w"), indent=1)
    print(rep)
    return 0 if rep["scene_exact"] and rep["counts_ok"] and rep["moving_exact"] == rep["moving_frames"] else 1


if __name__ == "__main__":
    sys.exit(main())
