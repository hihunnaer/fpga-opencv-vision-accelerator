#!/usr/bin/env python3
"""Unit tests for rtl/win5.sv, rtl/dpc.sv, rtl/demosaic.sv.

Generates frame sequences, runs the Verilator harness (tb/unit/tb_window.cpp,
already built into <build>/Vtb_window_top), and checks every output beat of
the three streams against numpy / golden/isp_ref.py:

  * win5 : every tap vs np.pad(img, 2, mode='reflect'), out_sb, x/y/sof/eol/eof,
           exactly W*H windows per frame (stream compared as a whole)
  * dpc  : stage_dpc (pixel + fire), pass-through sideband/coordinates
  * dem  : stage_demosaic (MHC / bilinear / bypass, 4 CFA phases)

usage: run_window.py <harness binary> <workdir> [--quick]
Writes reports/gates/unit_window.json.
"""
import os
import subprocess
import sys
import time

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "golden"))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
import isp_ref as ref  # noqa: E402
from gate import write_gate  # noqa: E402

I64 = np.int64


# ----------------------------------------------------------------------------
# reference index mapping cross-check (numpy vs isp_ref.reflect101_index)
# ----------------------------------------------------------------------------
def check_reflect_mapping(nmax=40):
    """np.pad(reflect) source indices == isp_ref.reflect101_index, and parity is kept."""
    bad = 0
    for n in range(2, nmax + 1):
        src = np.pad(np.arange(n), 2, mode="reflect")
        for i in range(-2, n + 2):
            s = int(src[i + 2])
            if s != ref.reflect101_index(i, n) or (s - i) % 2 or not (0 <= s < n):
                bad += 1
    return bad


# ----------------------------------------------------------------------------
# stimulus
# ----------------------------------------------------------------------------
def make_content(rng, kind, h, w):
    if kind == "coord":       # unique values -> the source of every tap is identifiable
        assert h * w <= 4096
        return (np.arange(h * w, dtype=I64).reshape(h, w) * 61 + 7) % 4096
    if kind == "rand":
        return rng.integers(0, 4096, size=(h, w), dtype=I64)
    if kind == "extreme":     # 0 / 4095 heavy, exercises the MHC clamps
        v = rng.choice(np.array([0, 4095], dtype=I64), size=(h, w))
        m = rng.random((h, w)) < 0.25
        return np.where(m, rng.integers(0, 4096, size=(h, w), dtype=I64), v).astype(I64)
    if kind == "defect":      # smooth field + sparse hot/dead pixels -> DPC fire and no-fire
        base = int(rng.integers(200, 3800))
        img = base + rng.integers(-60, 61, size=(h, w), dtype=I64)
        m = rng.random((h, w)) < 0.08
        hot = rng.random((h, w)) < 0.5
        img = np.where(m, np.where(hot, 4095, 0), img)
        return np.clip(img, 0, 4095).astype(I64)
    raise ValueError(kind)


def rand_cfg(rng):
    t = rng.choice(["zero", "max", "rand", "small"])
    dpc_t = dict(zero=0, max=4095, rand=int(rng.integers(0, 4096)), small=int(rng.integers(0, 300)))[t]
    return dict(dpc_t=dpc_t,
                dpc_byp=int(rng.random() < 0.1),
                dem_mode=int(rng.integers(0, 2)),
                dem_byp=int(rng.random() < 0.1))


def rand_flow(rng):
    m = int(rng.choice([0, 1, 2], p=[0.25, 0.35, 0.40]))
    ce_pct = 100 if m == 0 else int(rng.integers(30, 95))
    inv_pct = 100 if rng.random() < 0.4 else int(rng.integers(20, 100))
    return dict(ce_mode=m, ce_pct=ce_pct, inv_pct=inv_pct)


def build_frames(rng, specs, p_zero_gap=0.4):
    """specs: list of (W, H, phase, kind). A zero-gap frame keeps the previous
    frame's phase/DPC/demosaic configuration (only W/H may change), as the
    real frame_guard would never change it while the pipeline is busy."""
    frames = []
    prev = None
    for (w, h, phase, kind) in specs:
        gap = 0 if (prev is not None and prev["phase"] == phase and rng.random() < p_zero_gap) else 1
        cfg = dict(prev["cfg"]) if gap == 0 else rand_cfg(rng)
        img = make_content(rng, kind, h, w)
        sb = rng.integers(0, 2, size=(h, w), dtype=I64)
        f = dict(W=w, H=h, phase=phase, kind=kind, cfg=cfg, gap=gap, flow=rand_flow(rng), img=img, sb=sb)
        frames.append(f)
        prev = f
    return frames


def write_stim(path, frames):
    with open(path, "w") as fh:
        fh.write(f"{len(frames)}\n")
        for f in frames:
            c, fl = f["cfg"], f["flow"]
            fh.write(f"{f['W']} {f['H']} {f['phase']} {c['dpc_t']} {c['dpc_byp']} {c['dem_mode']} "
                     f"{c['dem_byp']} {f['gap']} {fl['ce_mode']} {fl['ce_pct']} {fl['inv_pct']}\n")
            v = (f["sb"] << 12) | f["img"]
            fh.write(" ".join(map(str, v.reshape(-1).tolist())) + "\n")


# ----------------------------------------------------------------------------
# expected streams
# ----------------------------------------------------------------------------
def expected(frames):
    w5, dp, dm = [], [], []
    for f in frames:
        img, sb, W, H = f["img"], f["sb"], f["W"], f["H"]
        yy, xx = np.meshgrid(np.arange(H, dtype=I64), np.arange(W, dtype=I64), indexing="ij")
        meta = np.stack([xx, yy, (xx == 0) & (yy == 0), xx == W - 1,
                         (xx == W - 1) & (yy == H - 1), sb], axis=-1).reshape(-1, 6).astype(I64)
        p = np.pad(img, 2, mode="reflect")
        taps = np.stack([p[2 + dy:2 + dy + H, 2 + dx:2 + dx + W]
                         for dy in range(-2, 3) for dx in range(-2, 3)], axis=-1).reshape(-1, 25)
        # the golden Win5 accessor must agree with np.pad (cross-check once per frame)
        gw = ref.Win5(img)
        assert all(np.array_equal(gw(dy, dx).reshape(-1), taps[:, (dy + 2) * 5 + dx + 2])
                   for dy in range(-2, 3) for dx in range(-2, 3))
        w5.append(np.concatenate([meta, taps], axis=1))

        cfg = ref.default_cfg(W, H)
        cfg["CFA_PHASE"] = f["phase"]
        cfg["DPC_T"] = f["cfg"]["dpc_t"]
        cfg["DEMOSAIC_MODE"] = f["cfg"]["dem_mode"]
        cfg["BYPASS"] = dict(cfg["BYPASS"], dpc=f["cfg"]["dpc_byp"], demosaic=f["cfg"]["dem_byp"])
        out, fire = ref.stage_dpc(img, cfg, return_fire=True)
        dp.append(np.concatenate([meta, out.reshape(-1, 1), fire.reshape(-1, 1).astype(I64)], axis=1))
        rgb = ref.stage_demosaic(img, cfg)
        dm.append(np.concatenate([meta, rgb.reshape(3, -1).T], axis=1))
    return np.concatenate(w5), np.concatenate(dp), np.concatenate(dm)


def load(path, ncol):
    if os.path.getsize(path) == 0:
        return np.zeros((0, ncol), dtype=I64)
    return np.loadtxt(path, dtype=I64, ndmin=2)


def compare(name, exp, act, frames, log):
    """Returns mismatch count (beats). Count mismatch counts as a failure too."""
    bad = 0
    if exp.shape != act.shape:
        log(f"  {name}: beat count/shape mismatch: expected {exp.shape}, got {act.shape}")
        bad += abs(exp.shape[0] - act.shape[0]) + 1
    n = min(exp.shape[0], act.shape[0])
    if n:
        diff = np.any(exp[:n] != act[:n], axis=1)
        nb = int(diff.sum())
        bad += nb
        if nb:
            starts = np.cumsum([0] + [f["W"] * f["H"] for f in frames])
            for i in np.nonzero(diff)[0][:8]:
                fi = int(np.searchsorted(starts, i, side="right") - 1)
                f = frames[fi]
                log(f"  {name}: beat {i} (frame {fi} {f['W']}x{f['H']} ph{f['phase']} {f['cfg']}): "
                    f"exp {exp[i].tolist()} got {act[i].tolist()}")
    return bad


def parity_check(frames, act_w5):
    """For 'coord' frames the tap value identifies its source pixel: check the
    reflected source has the same CFA parity as the virtual tap position."""
    bad, checked, off = 0, 0, 0
    for f in frames:
        n = f["W"] * f["H"]
        if f["kind"] == "coord" and off + n <= act_w5.shape[0]:
            inv = {}
            for idx, v in enumerate(f["img"].reshape(-1).tolist()):
                inv[v] = idx
            rows = act_w5[off:off + n]
            for r in rows:
                x, y = int(r[0]), int(r[1])
                for k in range(25):
                    dy, dx = k // 5 - 2, k % 5 - 2
                    src = inv.get(int(r[6 + k]))
                    checked += 1
                    if src is None or (src // f["W"] - (y + dy)) % 2 or (src % f["W"] - (x + dx)) % 2:
                        bad += 1
        off += n
    return bad, checked


# ----------------------------------------------------------------------------
def run_set(binary, workdir, name, frames, seed, log):
    d = os.path.join(workdir, name)
    os.makedirs(d, exist_ok=True)
    stim = os.path.join(d, "stim.txt")
    write_stim(stim, frames)
    t0 = time.time()
    r = subprocess.run([binary, stim, d, str(seed)], capture_output=True, text=True)
    dt = time.time() - t0
    if r.stderr.strip():
        log(r.stderr.strip())
    stats = {}
    sp = os.path.join(d, "stats.txt")
    if os.path.exists(sp):
        for line in open(sp):
            k, v = line.split()
            stats[k] = int(v)
    ew, ed, em = expected(frames)
    aw, ad, am = load(os.path.join(d, "w5.txt"), 31), load(os.path.join(d, "dpc.txt"), 8), \
        load(os.path.join(d, "dem.txt"), 9)
    res = dict(
        frames=len(frames),
        pixels=int(sum(f["W"] * f["H"] for f in frames)),
        harness_rc=r.returncode,
        harness_errors=stats.get("errors", -1),
        cycles=stats.get("cycles", 0),
        ce_low_cycles=stats.get("ce_low", 0),
        zero_gap_starts=stats.get("zero_gap_starts", 0),
        w5_mismatch=compare("win5", ew, aw, frames, log),
        dpc_mismatch=compare("dpc", ed, ad, frames, log),
        dem_mismatch=compare("demosaic", em, am, frames, log),
        windows=int(aw.shape[0]),
        taps=int(aw.shape[0]) * 25,
        dpc_out=int(ad.shape[0]),
        dem_out=int(am.shape[0]),
        dpc_fire=int(ad[:, 7].sum()) if ad.shape[0] else 0,
        dpc_fire_expected=int(ed[:, 7].sum()),
    )
    pb, pc = parity_check(frames, aw)
    res["parity_bad"], res["parity_taps_checked"] = pb, pc
    res["dpc_nofire"] = res["dpc_out"] - res["dpc_fire"]
    res["dem_frames_mhc"] = sum(1 for f in frames if not f["cfg"]["dem_byp"] and f["cfg"]["dem_mode"] == 0)
    res["dem_frames_bilinear"] = sum(1 for f in frames if not f["cfg"]["dem_byp"] and f["cfg"]["dem_mode"] == 1)
    res["dem_frames_bypass"] = sum(1 for f in frames if f["cfg"]["dem_byp"])
    res["dpc_frames_bypass"] = sum(1 for f in frames if f["cfg"]["dpc_byp"])
    res["ok"] = (r.returncode == 0 and res["harness_errors"] == 0 and res["w5_mismatch"] == 0
                 and res["dpc_mismatch"] == 0 and res["dem_mismatch"] == 0 and pb == 0
                 and res["windows"] == res["pixels"])
    log(f"[{name}] {'PASS' if res['ok'] else 'FAIL'} frames={res['frames']} px={res['pixels']} "
        f"cycles={res['cycles']} ce_low={res['ce_low_cycles']} zero_gap={res['zero_gap_starts']} "
        f"mism w5/dpc/dem={res['w5_mismatch']}/{res['dpc_mismatch']}/{res['dem_mismatch']} "
        f"fires={res['dpc_fire']} parity_checked={pc} ({dt:.1f}s)")
    return res


def main():
    binary, workdir = sys.argv[1], sys.argv[2]
    quick = "--quick" in sys.argv
    os.makedirs(workdir, exist_ok=True)
    logf = open(os.path.join(workdir, "run_window.log"), "w")

    def log(s):
        print(s)
        logf.write(s + "\n")
        logf.flush()

    rng = np.random.default_rng(20261204)
    results = {}

    bad_map = check_reflect_mapping()
    log(f"[reflect-map] np.pad(reflect) vs isp_ref.reflect101_index, N=2..40: {bad_map} mismatches")

    # 1. exhaustive tiny frames: W 2..9 x H 2..7 x 4 phases x 3 contents
    reps = 1 if quick else 3
    specs = []
    for phase in range(4):
        ph = []
        for w in range(2, 10):
            for h in range(2, 8):
                kinds = ["coord"] + [str(k) for k in rng.choice(["rand", "extreme", "defect"], size=reps - 1)] \
                    if reps > 1 else ["coord"]
                for k in kinds:
                    ph.append((w, h, phase, k))
        order = rng.permutation(len(ph))
        specs += [ph[i] for i in order]
    results["tiny"] = run_set(binary, workdir, "tiny", build_frames(rng, specs), 1, log)

    # 1b. same sizes again with only 'rand'/'defect' contents and a different flow seed
    if not quick:
        specs = []
        for phase in range(4):
            ph = [(w, h, phase, str(rng.choice(["rand", "defect", "extreme"])))
                  for w in range(2, 10) for h in range(2, 8)]
            specs += [ph[i] for i in rng.permutation(len(ph))]
        results["tiny2"] = run_set(binary, workdir, "tiny2", build_frames(rng, specs, p_zero_gap=0.6), 2, log)

    # 2. large frames (full line-buffer depth)
    large = [(2048, 4, 0, "rand"), (2048, 2, 0, "defect"), (640, 8, 1, "extreme"), (37, 29, 1, "rand"),
             (2047, 3, 2, "defect"), (2, 64, 2, "rand"), (64, 2, 3, "rand"), (1000, 5, 3, "defect"),
             (2048, 5, 3, "rand")]
    if quick:
        large = large[:4]
    results["large"] = run_set(binary, workdir, "large", build_frames(rng, large, p_zero_gap=0.7), 3, log)

    # 3. medium random sizes, random everything
    nmed = 10 if quick else 60
    specs = [(int(rng.integers(2, 97)), int(rng.integers(2, 41)), int(rng.integers(0, 4)),
              str(rng.choice(["rand", "extreme", "defect"]))) for _ in range(nmed)]
    for i in range(1, len(specs)):          # runs of equal phase allow zero-gap frames
        if rng.random() < 0.5:
            specs[i] = specs[i][:2] + (specs[i - 1][2],) + specs[i][3:]
    results["medium"] = run_set(binary, workdir, "medium", build_frames(rng, specs, p_zero_gap=0.5), 4, log)

    tot = {}
    for k in ["frames", "pixels", "windows", "taps", "dpc_out", "dem_out", "dpc_fire", "dpc_nofire",
              "cycles", "ce_low_cycles", "zero_gap_starts", "w5_mismatch", "dpc_mismatch", "dem_mismatch",
              "parity_taps_checked", "parity_bad", "dem_frames_mhc", "dem_frames_bilinear",
              "dem_frames_bypass", "dpc_frames_bypass"]:
        tot[k] = int(sum(r[k] for r in results.values()))
    passed = all(r["ok"] for r in results.values()) and bad_map == 0 and tot["dpc_fire"] > 0 \
        and tot["dpc_nofire"] > 0
    metrics = dict(total=tot, sets=results, reflect_map_mismatch=bad_map, quick=quick)
    log(f"[total] {tot}")
    write_gate("unit_window", passed, metrics,
               note=f"{tot['frames']} frames, {tot['windows']} windows, {tot['dpc_fire']} DPC fires")
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
