#!/usr/bin/env python3
"""Icarus (iverilog -g2012) smoke simulation of fbe_orb_desc + fbe_fast_nms on two small frames,
compared record-by-record with the golden (fbe_golden.admit + orb_golden.describe_v2).
Simulator-independence check for the Verilator unit test (tb/orb_unit/run.py).
usage: python3 tb/orb_unit/iv_smoke.py"""
import os, subprocess, sys
import numpy as np
ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
sys.path.insert(0, os.path.join(ROOT, "model"))
import fast_golden as fg, fbe_golden as fb, orb_golden as og, datasets  # noqa: E402

B = os.path.join(ROOT, "build", "orb_unit", "iv")
os.makedirs(B, exist_ok=True)
RTL = ["fbe_linebuf.sv", "fbe_fast_preg.sv", "fbe_fast_score_comb.sv", "fbe_fast_score.sv",
       "fbe_fast_nms.sv", "fbe_fifo.sv", "fbe_orb_lb.sv", "fbe_orb_colproc.sv", "fbe_orb_bin.sv",
       "fbe_orb_steer.sv", "fbe_orb_desc.sv"]
vvp = os.path.join(B, "tb.vvp")
subprocess.run(["iverilog", "-g2012", "-I" + os.path.join(ROOT, "rtl"), "-s", "tb_orb_iv", "-o", vvp,
                os.path.join(ROOT, "tb/orb_unit/tb_orb_iv.sv"), os.path.join(ROOT, "tb/orb_unit/tb_orb_top.sv"),
                *[os.path.join(ROOT, "rtl", f) for f in RTL]], check=True)
rng = np.random.default_rng(5)
cases = [(np.ascontiguousarray(datasets.base_images()["astronaut"][40:100, 150:230]), 10, 1),
         (np.ascontiguousarray(datasets.base_images()["camera"][100:150, 200:270]), 15, 0)]
bad = nrec = nval = 0
for i, (img, t, nms) in enumerate(cases):
    H, W = img.shape
    fimg = os.path.join(B, f"img{i}.hex"); fout = os.path.join(B, f"out{i}.txt")
    open(fimg, "w").write("\n".join(f"{v:02x}" for v in img.ravel()) + "\n")
    subprocess.run(["vvp", "-n", vvp, f"+img={fimg}", f"+out={fout}", f"+W={W}", f"+H={H}", f"+T={t}",
                    f"+NMS={nms}"], check=True, capture_output=True)
    lines = open(fout).read().split("\n")
    recs = [l.split() for l in lines if l.startswith("R")]
    cnt = [l.split() for l in lines if l.startswith("C")][0]
    kps = fg.fast_detect_with_score(img, t, bool(nms))
    acc, dmax, dfifo = fb.admit(kps, W, H, (1 << 21) - 1, 1024, True, 31)
    k = kps[acc]
    bins, words, valid, _, _ = og.describe_v2(img, k[:, :2])
    ok = len(recs) == len(k) and [int(c) for c in cnt[1:]] == [len(kps), len(k), dmax, dfifo]
    for j, r in enumerate(recs[:len(k)]):
        d = int(r[6], 16)
        gd = sum(int(words[j][w]) << (64 * w) for w in range(4))
        if [int(r[1]), int(r[2]), int(r[3]), int(r[4]), int(r[5])] != [int(k[j][0]), int(k[j][1]), int(k[j][2]), int(valid[j]), int(bins[j])] or d != gd:
            ok = False; bad += 1
    nrec += len(recs); nval += int(valid.sum())
    print(f"  iverilog case {i} ({W}x{H} t={t} nms={nms}): records={len(recs)} golden={len(k)} valid={int(valid.sum())} "
          f"counters={cnt[1:]} -> {'OK' if ok else 'MISMATCH'}")
    bad += 0 if ok else 1
print(f"iverilog smoke: records={nrec} valid={nval} mismatches={bad}")
print("PASS" if bad == 0 else "FAIL")
sys.exit(0 if bad == 0 else 1)
