#!/usr/bin/env python3
# =====================================================================================================
#  尚未執行，需在 Vivado 主機上跑 (NOT RUN). Written in the cloud; no data was downloaded and nothing here has been
#  executed. Expect to debug paths / CLI details on first use.
# =====================================================================================================
"""SemanticKITTI scan -> 64x2048 range image -> rimg_top Verilator model -> compare with depth_clustering.

Inputs (all user-provided on the Vivado host; this script downloads nothing):
  --kitti-root DIR [--sequence 08] [--frame 0]          (default: sequence 08, scan 000000; or give --scan directly)
  --scan   path/to/sequences/SS/velodyne/NNNNNN.bin    (float32 x, y, z, intensity)
  --label  path/to/sequences/SS/labels/NNNNNN.label    (optional; uint32 semantic | instance << 16)
  --dc-labels path                                      (optional; depth_clustering cluster labels of the SAME
           projection, 64 x 2048, .npy or 16-bit .png; row 0 = top ring unless --dc-row0-bottom). depth_clustering
           has no label-image export: add one line after `labeler.ComputeLabels(...)` in
           src/clusterers/image_based_clusterer.h, e.g. cv::imwrite("labels.png", *labeler.GetLabelImage())
           (label image is CV_16U) and feed it the range image written by --export-dc (see below).
Projection (RangeNet++ convention, documented approximation): 64 rows uniform in elevation from -25 to +3 deg
(bin centres used as the ring ROM; the HDL-64E's real rings are not uniform), 2048 columns, column 0 at azimuth 0
(+x), counter-clockwise; per pixel the closest return; range quantised to 2 mm (0 = no return).
Steps:
  1. --roms-only: write rtl/v2/rom_64x2048/ (ring ROM from the bin centres, azimuth ROM 2048)
  2. build the Verilator model: make -C tb/v2 build MDIR=build/vl_rimg_kitti RINGS=64 COLS=2048 MAXL=4096 ASSERT=1
  3. run the frame (debug stream on), check RTL == golden/rimg_model.py beat for beat (self-check)
  4. RTL clusters (provisional labels resolved by the dumped parent table) vs depth_clustering labels on the pixels
     both call obstacle: adjusted Rand index, cluster matching at IoU >= 0.5 both ways, obstacle-mask agreement
  5. optional: instance recall vs SemanticKITTI instance labels (things: car, person, bicyclist, ... ids 10-32)
Link constants are re-derived for psi_left = 28/64 deg and psi_up = 360/2048 deg (theta = 10 deg) and written
through AXI4-Lite; ground parameters stay at the reset values (KITTI sensor height 1.73 m = reset H_SENSOR).
Output: reports/v2/kitti_<scan>.json
"""
import argparse
import json
import math
import os
import subprocess
import sys

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tb", "v2"))
from golden import rimg_model as M  # noqa: E402

RINGS, COLS, MAXL = 64, 2048, 4096
FOV_UP, FOV_DOWN = 3.0, -25.0
ELEV = [FOV_DOWN + (i + 0.5) * (FOV_UP - FOV_DOWN) / RINGS for i in range(RINGS)]   # ring 0 = lowest
ROMDIR = os.path.join(ROOT, "rtl", "v2", f"rom_{RINGS}x{COLS}")


def project(scan_path):
    pts = np.fromfile(scan_path, dtype=np.float32).reshape(-1, 4)
    x, y, z, inten = pts[:, 0], pts[:, 1], pts[:, 2], pts[:, 3]
    r = np.sqrt(x * x + y * y + z * z)
    ok = r > 0.5
    x, y, z, inten, r = x[ok], y[ok], z[ok], inten[ok], r[ok]
    el = np.degrees(np.arcsin(z / r))
    az = np.mod(np.arctan2(y, x), 2 * np.pi)
    ring = np.floor((el - FOV_DOWN) / (FOV_UP - FOV_DOWN) * RINGS).astype(int)
    col = np.floor(az / (2 * np.pi) * COLS + 0.5).astype(int) % COLS
    keep = (ring >= 0) & (ring < RINGS)
    ring, col, r, inten = ring[keep], col[keep], r[keep], inten[keep]
    idx = np.flatnonzero(keep)
    order = np.argsort(-r)                       # far first, so the closest return overwrites
    rq = np.zeros((COLS, RINGS), np.uint32)
    it = np.zeros((COLS, RINGS), np.uint32)
    src = np.full((COLS, RINGS), -1, np.int64)
    rq[col[order], ring[order]] = np.clip(np.rint(r[order] / 0.002), 1, 65535).astype(np.uint32)
    it[col[order], ring[order]] = np.clip(inten[order] * 255, 0, 255).astype(np.uint32)
    src[col[order], ring[order]] = idx[order]
    return (it << 16) | rq, src


def cfg_kitti():
    al, bl = M.link_consts(10.0, (FOV_UP - FOV_DOWN) / RINGS)
    au, bu = M.link_consts(10.0, 360.0 / COLS)
    return M.Cfg(rings=RINGS, cols=COLS, max_labels=MAXL, a_left=al, b_left=bl, a_up=au, b_up=bu, n_min=8)


def ari(a, b):
    """Adjusted Rand index of two labelings (1-D int arrays)."""
    from collections import Counter
    n = len(a)
    if n < 2:
        return 1.0
    c2 = lambda k: k * (k - 1) / 2
    nij = Counter(zip(a.tolist(), b.tolist()))
    ai = Counter(a.tolist()); bj = Counter(b.tolist())
    s = sum(c2(v) for v in nij.values()); sa = sum(c2(v) for v in ai.values()); sb = sum(c2(v) for v in bj.values())
    exp = sa * sb / c2(n)
    mx = (sa + sb) / 2
    return 1.0 if mx == exp else (s - exp) / (mx - exp)


def match(a, b, thr=0.5):
    """Clusters of a matched by some cluster of b at IoU >= thr (pixel sets restricted to the given pixels)."""
    ids_a, ca = np.unique(a, return_counts=True)
    ids_b, cb = np.unique(b, return_counts=True)
    sa, sb = dict(zip(ids_a, ca)), dict(zip(ids_b, cb))
    pairs, pc = np.unique(np.stack([a, b]), axis=1, return_counts=True)
    best = {}
    for (i, j), n in zip(pairs.T, pc):
        best[i] = max(best.get(i, 0.0), n / (sa[i] + sb[j] - n))
    return sum(1 for v in best.values() if v >= thr), len(sa)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--kitti-root", help="dataset root holding sequences/SS/{velodyne,labels}; used when --scan is not given")
    ap.add_argument("--sequence", default="08", help="SemanticKITTI sequence (default 08, the validation sequence; "
                    "v2.1 default, can be overridden)")
    ap.add_argument("--frame", type=int, default=0, help="scan index within the sequence (default 0)")
    ap.add_argument("--scan")
    ap.add_argument("--label")
    ap.add_argument("--dc-labels")
    ap.add_argument("--dc-row0-bottom", action="store_true")
    ap.add_argument("--roms-only", action="store_true")
    ap.add_argument("--export-dc", help="write the projected range image as a 16-bit PNG (mm, row 0 = top) for depth_clustering")
    ap.add_argument("--build", default=os.path.join(ROOT, "build", "vl_rimg_kitti"))
    a = ap.parse_args()
    if not a.scan and a.kitti_root and not a.roms_only:
        seq = os.path.join(a.kitti_root, "sequences", a.sequence)
        a.scan = os.path.join(seq, "velodyne", f"{a.frame:06d}.bin")
        lab = os.path.join(seq, "labels", f"{a.frame:06d}.label")
        if a.label is None and os.path.exists(lab):
            a.label = lab
    if not a.scan and not a.roms_only:
        ap.error("give --scan, or --kitti-root (with --sequence, default 08, and --frame)")
    if a.roms_only or not os.path.exists(os.path.join(ROMDIR, "rimg_ring_rom.sv")):
        M.write_roms(ROMDIR, RINGS, COLS, elev_deg=ELEV)
        print("ROMs written to", ROMDIR)
        if a.roms_only:
            return 0
    words, src = project(a.scan)
    if a.export_dc:
        import cv2
        mm = np.clip((words & 0xFFFF).astype(np.float64) * 2.0, 0, 65535).astype(np.uint16).T[::-1]
        cv2.imwrite(a.export_dc, mm)
    if not os.path.exists(os.path.join(a.build, "harness")):
        subprocess.check_call(["make", "-C", os.path.join(ROOT, "tb", "v2"), "build", f"MDIR={a.build}", "ASSERT=1",
                               f"RINGS={RINGS}", f"COLS={COLS}", f"MAXL={MAXL}", "JOBS=4"])
    import rimg_io as IO
    cfg = cfg_kitti()
    inp, outp = os.path.join(a.build, "kitti.in"), os.path.join(a.build, "kitti.out")
    IO.write_input(inp, [dict(beats=IO.beats_of(words, RINGS, COLS), writes=IO.cfg_writes(cfg), mode=1)], RINGS, COLS)
    rc, log = IO.run(a.build, inp, outp, seed=1, gap=0.1, bp=0.1)
    if rc:
        print(log)
        return 1
    obj, dbg, regs = IO.read_output(outp)
    of, _ = IO.split_obj(obj)
    df, _ = IO.split_dbg(dbg)
    fe = M.fe_frame(words, cfg, ring_tab=M.ring_rom(RINGS, elev_deg=ELEV), az_tab=M.az_rom(COLS))
    res = M.Core(cfg).frame(fe)
    exact = IO.compare_frame(fe, res, of[0], df[0]) == []
    dd = IO.decode_dbg(df[0], RINGS, COLS)
    lab = M.resolve(dd["labels"], dd["dump"])
    recs, footer = IO.decode_obj_frame(of[0])
    ids, cnt = np.unique(lab[lab > 0], return_counts=True)
    keep = ids[cnt >= cfg.n_min]
    rtl = np.where(np.isin(lab, keep), lab, 0)                   # (COLS, RINGS)
    out = dict(scan=a.scan, rtl_equals_model=exact, objects=len(recs), labels_allocated=res["n_alloc"],
               overflow=res["overflow"], obstacles=int(footer[2]), stall_cycles=res["stall"])
    if a.dc_labels:
        if a.dc_labels.endswith(".npy"):
            dc = np.load(a.dc_labels)
        else:
            import cv2
            dc = cv2.imread(a.dc_labels, cv2.IMREAD_UNCHANGED)
        dc = np.asarray(dc, np.int64)
        if not a.dc_row0_bottom:
            dc = dc[::-1]                                         # top row first -> ring 0 = lowest
        dc = dc.T                                                 # -> (COLS, RINGS)
        both = (rtl > 0) & (dc > 0)
        out["dc"] = dict(rtl_obstacle_px=int((rtl > 0).sum()), dc_cluster_px=int((dc > 0).sum()), both_px=int(both.sum()),
                         ari_on_common_px=round(ari(rtl[both], dc[both]), 4),
                         rtl_clusters_matched=match(rtl[both], dc[both]), dc_clusters_matched=match(dc[both], rtl[both]))
    if a.label:
        lb = np.fromfile(a.label, dtype=np.uint32)
        sem, inst = lb & 0xFFFF, lb >> 16
        thing = (sem >= 10) & (sem <= 32) & (inst > 0)
        gt = np.zeros((COLS, RINGS), np.int64)
        v = src >= 0
        gid = np.where(thing[np.maximum(src, 0)], sem[np.maximum(src, 0)].astype(np.int64) * 100000 + inst[np.maximum(src, 0)], 0)
        gt[v] = gid[v]
        gids, gc = np.unique(gt[gt > 0], return_counts=True)
        rec = 0
        for g, n in zip(gids, gc):
            if n < cfg.n_min:
                continue
            m = gt == g
            best = 0.0
            for l in np.unique(rtl[m & (rtl > 0)]):
                inter = int((m & (rtl == l)).sum())
                best = max(best, inter / (n + int((rtl == l).sum()) - inter))
            rec += best >= 0.5
        out["semantickitti"] = dict(instances=int((gc >= cfg.n_min).sum()), recalled_iou50=int(rec))
    os.makedirs(os.path.join(ROOT, "reports", "v2"), exist_ok=True)
    name = os.path.splitext(os.path.basename(a.scan))[0]
    json.dump(out, open(os.path.join(ROOT, "reports", "v2", f"kitti_{name}.json"), "w"), indent=1)
    print(json.dumps(out, indent=1))
    return 0 if exact else 1


if __name__ == "__main__":
    sys.exit(main())
