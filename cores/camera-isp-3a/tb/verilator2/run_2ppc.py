#!/usr/bin/env python3
"""2 px/clk stripe wrapper (rtl/isp2_top.sv): bit-exact regression + throughput.

Every run: random configuration (golden/isp_ref twin semantics), two frames,
random TVALID and a TREADY profile.  Expected output = the *full-frame* twin
(the stripes must be invisible); per-lane AWB statistics and AE histogram =
the full-frame twin restricted to the lane's column window, and the two lanes
add up to the full-frame statistics.  Gate 'ppc2_bitexact' + reports/ppc2.csv.
"""
from __future__ import annotations

import csv
import os
import re
import subprocess
import sys
import time

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
for p in (os.path.join(ROOT, "golden"), os.path.join(ROOT, "scripts"), os.path.join(ROOT, "tb", "verilator")):
    sys.path.insert(0, p)
import isp_ref as R  # noqa: E402
import run_bitexact as RB  # noqa: E402
from gate import synthetic_only, write_gate  # noqa: E402
from regmap_gen import ADDR  # noqa: E402

OBJ = os.path.join(ROOT, "build", "verilator2", "obj")
WORK = os.path.join(ROOT, "build", "verilator2", "runs")
PROFILES = ["always", "p90", "p50", "p10", "bursty"]


def build():
    srcs = sorted(os.path.join(ROOT, "rtl", f) for f in os.listdir(os.path.join(ROOT, "rtl")) if f.endswith(".sv"))
    cmd = ["verilator", "--cc", "--exe", "--build", "-O3", "--x-assign", "fast", "-Wno-fatal", "-Wno-lint",
           "-Wno-style", f"-I{ROOT}/rtl", "--top-module", "isp2_top", "-Mdir", OBJ, "-j", "2",
           os.path.join(ROOT, "tb", "verilator2", "harness2.cpp")] + srcs
    os.makedirs(OBJ, exist_ok=True)
    subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL)


OVL = 6          # stripe overlap of rtl/isp2_top.sv (4 until v1.6; AF needs 5, rounded up to even)


def split(W):
    s = (W // 4) * 2
    assert s >= OVL and W - s >= OVL and s % 2 == 0 and W % 2 == 0
    return s


def lane_cfgs(cfg, s, W):
    c0, c1 = dict(cfg), dict(cfg)
    c0.update(WIDTH=s + OVL, X_OFFSET=0, STATS_X0=0, STATS_X1=s)
    c1.update(WIDTH=W - s + OVL, X_OFFSET=s - OVL, STATS_X0=s, STATS_X1=4095)
    return c0, c1


def make_run(d, name, raws, cfg, seed, tvalid, profile):
    os.makedirs(d, exist_ok=True)
    cfg = dict(cfg)
    cfg.update(X_OFFSET=0, STATS_X0=0, STATS_X1=4095)     # owned by the stripe wrapper (per lane below)
    H, W = raws[0].shape
    s = split(W)
    rng = np.random.default_rng(seed)
    cmds = [f"CFG {seed} {tvalid} {PROFILES.index(profile)}"]
    c0, c1 = lane_cfgs(cfg, s, W)
    for lane, c in ((0, c0), (1, c1)):
        vals = RB.reg_values(c)
        for k, v in vals.items():
            if k != "CTRL":
                cmds.append(f"W {lane} {ADDR[k]:x} {v & 0xFFFFFFFF:x}")
        for i in range(3):
            cmds.append(f"W {lane} {ADDR['GAMMA_SEL']:x} {i:x}")
            cmds.append(f"W {lane} {ADDR['GAMMA_ADDR']:x} 0")
            cmds += [f"W {lane} {ADDR['GAMMA_DATA']:x} {int(v):x}" for v in cfg["GAMMA"][i]]
        cmds.append(f"W {lane} {ADDR['CTRL']:x} {vals['CTRL']:x}")
    full_cfg = dict(cfg)
    full_cfg.update(WIDTH=W, HEIGHT=H)
    px = 0
    for f, raw in enumerate(raws):
        beats = RB.frame_beats(raw, cfg["RAW_BITS"], rng)
        RB.encode_beats(beats).astype(np.uint32).tofile(os.path.join(d, f"in{f}.bin"))
        t = R.run_chain(raw, full_cfg)
        n = raw.size
        idx = np.arange(n)
        exp = (t["tdata"].reshape(-1).astype(np.uint32) | ((idx == 0).astype(np.uint32) << 24)
               | ((idx % W == W - 1).astype(np.uint32) << 25))
        exp.tofile(os.path.join(d, f"exp{f}.bin"))
        cmds += [f"S in{f}.bin", f"E exp{f}.bin", "SYNC 64"]
        px += n
        # per-lane statistics = full-frame twin over the lane's column window; they sum to the full frame
        tot = dict(SUM=[0, 0, 0], CNT=[0, 0, 0], HIST=[0] * 64, AF_FV=[0] * 48, AF_YS=[0] * 48)
        for lane, (x0, x1) in ((0, (0, s)), (1, (s, 4095))):
            cw = dict(full_cfg)
            cw.update(STATS_X0=x0, STATS_X1=x1)
            st = R.run_chain(raw, cw)["stats"]
            for i, c in enumerate("RGB"):
                cmds.append(f"R {lane} {ADDR[f'AWB_SUM_{c}_LO']:x} {st['SUM'][i] & 0xFFFFFFFF:x} f{f}_L{lane}_SUM_{c}")
                cmds.append(f"R {lane} {ADDR[f'AWB_SUM_{c}_HI']:x} {st['SUM'][i] >> 32:x} f{f}_L{lane}_SUMHI_{c}")
                cmds.append(f"R {lane} {ADDR[f'AWB_CNT_{c}']:x} {st['CNT'][i]:x} f{f}_L{lane}_CNT_{c}")
            for b in range(0, 64, 9):
                cmds.append(f"W {lane} {ADDR['AE_HIST_IDX']:x} {b:x}")
                cmds.append(f"R {lane} {ADDR['AE_HIST_DATA']:x} {st['HIST'][b]:x} f{f}_L{lane}_HIST{b}")
            # AF zones (v1.7): every 5th zone, FV and luma sum (zones use global x via X_OFFSET)
            for z in range(f % 5, 48, 5):
                for sel, key in ((0, "AF_FV"), (1, "AF_YS")):
                    cmds.append(f"W {lane} {ADDR['AF_IDX']:x} {z | (sel << 6):x}")
                    cmds.append(f"R {lane} {ADDR['AF_DATA']:x} {st[key][z]:x} f{f}_L{lane}_{key}{z}")
            cmds.append(f"R {lane} {ADDR['STATUS']:x} 200 f{f}_L{lane}_STATUS")
            cmds.append(f"W {lane} {ADDR['STATUS']:x} 200")
            for k in ("SUM", "CNT"):
                tot[k] = [a + b for a, b in zip(tot[k], st[k])]
            for k in ("HIST", "AF_FV", "AF_YS"):
                tot[k] = [a + b for a, b in zip(tot[k], st[k])]
        assert tot["SUM"] == t["stats"]["SUM"] and tot["CNT"] == t["stats"]["CNT"], "lane windows must tile the frame"
        assert tot["HIST"] == t["stats"]["HIST"]
        assert [v & 0xFFFFFFFF for v in tot["AF_FV"]] == t["stats"]["AF_FV"], "AF: lanes must tile the frame"
        assert [v & 0xFFFFFFFF for v in tot["AF_YS"]] == t["stats"]["AF_YS"]
    with open(os.path.join(d, "cmds.txt"), "w") as fo:
        fo.write("\n".join(cmds) + "\n")
    return px


def frames_for(W, H, rb, rng, kind=None):
    return [RB.scene(rng, W, H, rb, kind=kind)[0] for _ in range(2)]


def main():
    t0 = time.time()
    build()
    rng = np.random.default_rng(2222)
    runs = []
    sizes = [(16, 8), (18, 6), (64, 48), (66, 50), (160, 120), (322, 41)]
    k = 0
    for (W, H) in sizes:
        for prof in PROFILES:
            k += 1
            cfg = RB.random_cfg(rng, W, H)
            rb = cfg["RAW_BITS"]
            runs.append((f"syn_{W}x{H}_{prof}", frames_for(W, H, rb, rng), cfg, 100 if prof == "always" else
                         int(rng.integers(50, 101)), prof))
    # real 12-bit captures (stripes on real data) and full HD
    real = []
    if not synthetic_only():
        for js in ("real_outdoor4_640x480_GRBG_x481_y880", "real_indoor1_1920x1080_RGGB_x336_y454"):
            meta, raw = __import__("rtl_figures").load(js)
            real.append((js, raw, RB.data_cfg(meta)))
    for js, raw, c in real:
        for prof in (("always", "p90") if raw.shape[1] > 1000 else ("always", "p50", "bursty")):
            c2 = dict(c)
            c2["GAMMA"] = [R.srgb_gamma_lut()] * 3
            runs.append((f"real_{js}_{prof}", [raw, raw], c2, 100 if prof == "always" else 90, prof))
    W, H = 1920, 1080
    cfg = RB.random_cfg(rng, W, H)
    runs.append(("syn_1920x1080_always", frames_for(W, H, cfg["RAW_BITS"], rng, "mixed"), cfg, 100, "always"))

    recs = []
    exe = os.path.join(OBJ, "Visp2_top")
    for i, (name, raws, cfg, tv, prof) in enumerate(runs):
        d = os.path.join(WORK, name)
        px = make_run(d, name, raws, cfg, 9000 + i, tv, prof)
        p = subprocess.run([exe, d], capture_output=True, text=True, timeout=3600)
        m = re.search(r"RESULT (.*)", p.stdout)
        res = dict(kv.split("=") for kv in m.group(1).split()) if m else {}
        ok = p.returncode == 0 and res.get("pass") == "1"
        H, W = raws[0].shape
        rec = dict(run=name, W=W, H=H, profile=prof, tvalid=tv, frames=len(raws), pixels=px,
                   mismatches=int(res.get("mismatches", -1)), reg_mismatches=int(res.get("reg_mismatches", -1)),
                   cycles=int(res.get("cycles", 0)), passed=int(ok), csc_mode=R.csc_mode(cfg),
                   lsc=int(any(cfg.get("LSC_K", [0] * 4))))
        recs.append(rec)
        print(f"[{'PASS' if ok else 'FAIL'}] {name:<52} px={px:>8} cyc={rec['cycles']:>9} "
              f"mism={rec['mismatches']}/{rec['reg_mismatches']}", flush=True)
        if not ok:
            print("   " + p.stderr[-1500:].replace("\n", "\n   "))
    with open(os.path.join(ROOT, "reports", "ppc2.csv"), "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(recs[0].keys()))
        w.writeheader()
        w.writerows(recs)
    hd = [r for r in recs if r["W"] == 1920 and r["profile"] == "always"]
    # throughput: cycles of the always-ready 1080p runs (2 frames + register traffic) -> px/clk
    tp = max((r["pixels"] / r["cycles"] for r in hd), default=0.0)
    n_ok = sum(r["passed"] for r in recs)
    passed = n_ok == len(recs) and tp >= 1.8 and (synthetic_only() or len(real) >= 2)
    write_gate("ppc2_bitexact", passed, dict(runs=len(recs), passed=n_ok, pixels=sum(r["pixels"] for r in recs),
                                             px_per_clk_1080p=round(tp, 3), real_runs=sum(r["run"].startswith("real")
                                                                                          for r in recs),
                                             runtime_s=round(time.time() - t0, 1)),
               f"2 px/clk stripes: {n_ok}/{len(recs)} runs bit-exact to the full-frame twin "
               f"({sum(r['pixels'] for r in recs)} px), per-lane statistics exact, {tp:.3f} px/clk at 1080p "
               "(incl. register traffic)")
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
