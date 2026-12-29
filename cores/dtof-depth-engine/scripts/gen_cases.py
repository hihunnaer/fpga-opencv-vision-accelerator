#!/usr/bin/env python3
"""Generate the regression / analysis case sets into build/data/<set>/ (docs/spec.md §8).

Per case <prefix> = build/data/<set>/<name>:
  <prefix>.evt        u16 LE event stream (one or more frames)
  <prefix>.regs       register writes per frame
  <prefix>.exp/.hexp  golden depth words (u64) / debug histogram beats (u32)
  <prefix>.depth.npy  ground-truth radial range of frame 0 in mm (float32, H x W)
  <prefix>.npz        per frame f: range_m_f, refl_f, lambda_s_f (H x W), plus lambda_b, shots
  <prefix>.meta.json  everything needed to interpret the case
build/data/manifest.json lists all cases. Deterministic: seeds derive from sim/params.yaml `seed`.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import sys
import time
from multiprocessing import Pool

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, "sim"), os.path.join(ROOT, "golden")]
import dtof_ref as golden  # noqa: E402
import photons  # noqa: E402
import scene as scn  # noqa: E402

A = golden.ADDR
SET_CODE = {"headline": 1, "bulk": 2, "emerge": 3, "crlb": 4, "pileup": 5, "multiframe": 6}
SCENE_BASE = {"headline": 100, "bulk": 200, "multiframe": 300}


def amb_tag(x: float) -> str:
    return f"{x:g}".replace(".", "p")


def rng_for(p, set_name, *ids) -> np.random.Generator:
    return np.random.default_rng(np.random.SeedSequence([int(p["seed"]), SET_CODE[set_name], *map(int, ids)]))


def scene_seed(p, set_name, i):
    return int(p["seed"]) * 1000 + SCENE_BASE[set_name] + i


def taps_word(h):
    return (h[3] << 24) | (h[2] << 16) | (h[1] << 8) | h[0]


def host_regs(p, W, H, lambda_b, shots, dbg, taps=None, log2b=None, mm=None, off=None, tdet=None, cs=None):
    hp = p["host"]
    taps = tuple(taps or hp["taps"])
    return dict(
        W=W, H=H, LOG2B=hp["log2b"] if log2b is None else log2b, TAPS=taps_word(taps),
        T_DET=photons.t_det(lambda_b, shots, taps, hp["K_DET"]) if tdet is None else tdet,
        MM_PER_BIN=hp["mm_per_bin_q88"] if mm is None else mm,
        OFFSET_MM=(hp["offset_mm"] if off is None else off) & 0xFFFF,
        CONF_SHIFT=photons.conf_shift(shots, hp["conf_shift_bias"]) if cs is None else cs,
        DBG_PIXEL=dbg)


def pick_dbg(lambda_s, lambda_b):
    """Most interesting pixel: window SBR closest to 1 (on a log scale)."""
    sbr = lambda_s.ravel() / max(lambda_b, 1e-9)
    return int(np.argmin(np.abs(np.log(np.maximum(sbr, 1e-9)))))


def frame(p, rng, rng_m, refl, lambda_b, shots, regs, lambda_s=None, sim=None):
    ph = p["physics"]
    ls = photons.lambda_s_of(refl, rng_m, ph["K"]) if lambda_s is None else lambda_s
    if sim is None:
        counts, tdc = photons.simulate(ls, photons.range_to_t0(rng_m), lambda_b, shots, rng, ph["jitter_bins"])
    else:
        counts, tdc = sim
    return dict(range_m=rng_m, refl=refl, lambda_s=ls, lambda_b=lambda_b, shots=shots, regs=regs,
                beats=photons.encode_frame(counts, tdc), n_photons=int(counts.sum()))


# ------------------------------------------------------------------------------------ case builders
def build_scene_case(p, set_name, i, amb, shots):
    cfg = p["sets"][set_name]
    W, H = cfg["W"], cfg["H"]
    sc = scn.random_scene(scene_seed(p, set_name, i), p)
    r, rf = scn.render(sc, W, H, p)
    ls = photons.lambda_s_of(rf, r, p["physics"]["K"])
    regs = host_regs(p, W, H, amb, shots, pick_dbg(ls, amb))
    rng = rng_for(p, set_name, i, int(amb * 1000), shots)
    name = f"{set_name[0]}{i:02d}_b{amb_tag(amb)}_n{shots}"
    return name, [frame(p, rng, r, rf, amb, shots, regs)], dict(scene=sc.describe())


def build_emerge(p):
    cfg = p["sets"]["emerge"]
    hcfg = p["sets"]["headline"]
    W, H = hcfg["W"], hcfg["H"]
    sc = scn.random_scene(scene_seed(p, "headline", cfg["scene"]), p)
    r, rf = scn.render(sc, W, H, p)
    ls = photons.lambda_s_of(rf, r, p["physics"]["K"])
    amb = cfg["ambient"]
    nmax = max(cfg["shots"])
    rng = rng_for(p, "emerge", 0)
    counts, tdc, shot = photons.simulate(ls, photons.range_to_t0(r), amb, nmax, rng,
                                         p["physics"]["jitter_bins"], return_shots=True)
    pix = np.repeat(np.arange(W * H), counts)
    out = []
    dbg = pick_dbg(ls, amb)
    for n in cfg["shots"]:          # nested: the first n shots of the same 1000-shot acquisition
        m = shot < n
        c = np.bincount(pix[m], minlength=W * H).astype(np.int64)
        regs = host_regs(p, W, H, amb, n, dbg)
        out.append((f"e_n{n:04d}", [frame(p, None, r, rf, amb, n, regs, ls, (c, tdc[m]))],
                    dict(scene=sc.describe(), nested_from_shots=nmax)))
    return out


def build_crlb(p, amb, lam):
    cfg = p["sets"]["crlb"]
    W, H, shots = cfg["W"], cfg["H"], cfg["shots"]
    r = np.full((H, W), float(cfg["range_m"]))
    ls = np.full((H, W), float(lam))
    rf = ls * r ** 2 / p["physics"]["K"]
    regs = host_regs(p, W, H, amb, shots, 0)
    rng = rng_for(p, "crlb", int(amb * 1000), int(round(lam * 1e5)))
    name = f"c_b{amb_tag(amb)}_s{lam:g}".replace(".", "p")
    return name, [frame(p, rng, r, rf, amb, shots, regs, ls)], dict(flat_wall=True)


def build_pileup(p):
    cfg = p["sets"]["pileup"]
    lv = np.array(cfg["lambda_s"], float)
    W, H = cfg["W"], len(lv)
    # sub-bin position uniform over [0, 1) bin across each row (removes the interpolation-bias pattern)
    u = (np.arange(W) + 0.5) / W
    r = np.broadcast_to(float(cfg["range_m"]) + u[None, :] * photons.MM_PER_BIN / 1000, (H, W)).copy()
    ls = np.broadcast_to(lv[:, None], (H, W)).copy()
    rf = ls * r ** 2 / p["physics"]["K"]
    amb, shots = cfg["ambient"], cfg["shots"]
    regs = host_regs(p, W, H, amb, shots, 6 * W + W // 2)
    rng = rng_for(p, "pileup", 0)
    return "p_sweep", [frame(p, rng, r, rf, amb, shots, regs, ls)], dict(rows_lambda_s=lv.tolist())


def build_multiframe(p, j):
    """2-3 frames per .evt, registers differ per frame (exercises staging -> active at SOF)."""
    rng = rng_for(p, "multiframe", j)
    sc = scn.random_scene(scene_seed(p, "multiframe", j), p)
    # (W, H, lambda_b, shots, overrides)
    plans = [
        [(32, 24, 0.5, 1000, {}),
         (16, 12, 2.0, 200, dict(log2b=8, mm=38400, off=75, taps=(200, 120, 30, 2), cs=6)),
         (32, 24, 0.05, 1000, dict(off=-200, mm=9593, dbg=767))],
        [(24, 8, 0.05, 200, dict(tdet=0, cs=0)),
         (40, 6, 0.5, 1000, dict(log2b=9, mm=19200, off=38, dbg=10_000))],   # DBG beyond frame: no hist
        [(8, 4, 0.5, 1000, dict(log2b=4, mm=0xFFFF, off=1200, cs=31)),
         (8, 4, 0.5, 1000, dict(log2b=15, taps=(255, 255, 255, 255), tdet=0xFFFFFFFF)),  # LOG2B clamps to 10
         (12, 10, 2.0, 1000, dict(log2b=2, mm=0x4000, off=-32768 & 0xFFFF))],          # LOG2B clamps to 4
        [(64, 2, 2.0, 1000, dict(tdet=1, cs=12, dbg=127)),
         (1, 64, 0.05, 1000, dict(dbg=63, taps=(64, 32, 8, 1)))],
    ]
    frames = []
    for (W, H, amb, shots, ov) in plans[j % len(plans)]:
        r, rf = scn.render(sc, W, H, p)
        ls = photons.lambda_s_of(rf, r, p["physics"]["K"])
        kw = {k: v for k, v in ov.items() if k != "dbg"}
        regs = host_regs(p, W, H, amb, shots, ov.get("dbg", pick_dbg(ls, amb)), **kw)
        frames.append(frame(p, rng, r, rf, amb, shots, regs))
    return f"m{j:02d}", frames, dict(scene=sc.describe())


# ------------------------------------------------------------------------------------ writing
def write_case(out_dir, set_name, name, frames, extra):
    os.makedirs(os.path.join(out_dir, set_name), exist_ok=True)
    prefix = os.path.join(out_dir, set_name, name)
    evt = np.concatenate([f["beats"] for f in frames]).astype("<u2")
    evt.tofile(prefix + ".evt")
    writes = {}
    with open(prefix + ".regs", "w") as fh:
        fh.write("# <frame> <addr_hex> <value_hex>\n")
        for fi, f in enumerate(frames):
            for k in ("W", "H", "LOG2B", "TAPS", "T_DET", "MM_PER_BIN", "OFFSET_MM", "CONF_SHIFT", "DBG_PIXEL"):
                v = int(f["regs"][k]) & 0xFFFFFFFF
                fh.write(f"{fi} {A[k]:02x} {v:08x}\n")
                writes.setdefault(fi, []).append((A[k], v))
    res = golden.run(evt, writes)
    res.exp.astype("<u8").tofile(prefix + ".exp")
    res.hexp.astype("<u4").tofile(prefix + ".hexp")
    np.save(prefix + ".depth.npy", (frames[0]["range_m"] * 1000).astype(np.float32))
    arrs = {}
    for fi, f in enumerate(frames):
        arrs[f"range_m_{fi}"] = f["range_m"].astype(np.float32)
        arrs[f"refl_{fi}"] = f["refl"].astype(np.float32)
        arrs[f"lambda_s_{fi}"] = f["lambda_s"].astype(np.float32)
    np.savez_compressed(prefix + ".npz", **arrs)
    n_pix = [f["range_m"].size for f in frames]
    assert len(res.exp) == sum(n_pix), (prefix, len(res.exp), n_pix)
    meta = dict(
        name=name, set=set_name, prefix=os.path.relpath(prefix, ROOT), frames=len(frames),
        W=int(frames[0]["regs"]["W"]), H=int(frames[0]["regs"]["H"]),
        frame_info=[dict(W=int(f["regs"]["W"]), H=int(f["regs"]["H"]), lambda_b=f["lambda_b"],
                         shots=int(f["shots"]), n_beats=int(len(f["beats"])), n_photons=f["n_photons"],
                         regs={k: int(v) for k, v in f["regs"].items()}) for f in frames],
        n_beats=int(len(evt)), n_pixels=int(sum(n_pix)), n_hist_beats=int(len(res.hexp)),
        lambda_b=frames[0]["lambda_b"], shots=int(frames[0]["shots"]), **extra)
    with open(prefix + ".meta.json", "w") as fh:
        json.dump(meta, fh, indent=1)
    return {k: meta[k] for k in ("name", "set", "prefix", "W", "H", "frames", "n_beats", "n_pixels",
                                 "n_hist_beats", "lambda_b", "shots")} | {"evt_bytes": int(evt.nbytes)}


def job(args):
    out_dir, kind, a = args
    p = scn.load_params()
    if kind == "scene":
        cases = [build_scene_case(p, *a)]
        set_name = a[0]
    elif kind == "emerge":
        cases, set_name = build_emerge(p), "emerge"
    elif kind == "crlb":
        cases, set_name = [build_crlb(p, *a)], "crlb"
    elif kind == "pileup":
        cases, set_name = [build_pileup(p)], "pileup"
    else:
        cases, set_name = [build_multiframe(p, a)], "multiframe"
    return [write_case(out_dir, set_name, n, f, x) for (n, f, x) in cases]


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--out", default=os.path.join(ROOT, "build", "data"))
    ap.add_argument("--jobs", type=int, default=os.cpu_count() or 1)
    ap.add_argument("--max-mb", type=float, default=200.0, help="fail if total .evt size exceeds this")
    a = ap.parse_args(argv)
    t_start = time.time()
    p = scn.load_params()
    jobs = []
    for s in ("headline", "bulk"):
        c = p["sets"][s]
        for i in range(c["n_scenes"]):
            for amb in c["ambient"]:
                for n in c["shots"]:
                    jobs.append((a.out, "scene", (s, i, amb, n)))
    jobs.append((a.out, "emerge", None))
    for amb in p["sets"]["crlb"]["ambient"]:
        for lam in p["sets"]["crlb"]["lambda_s"]:
            jobs.append((a.out, "crlb", (amb, lam)))
    jobs.append((a.out, "pileup", None))
    for j in range(p["sets"]["multiframe"]["n_cases"]):
        jobs.append((a.out, "multiframe", j))
    # big jobs first for load balance
    jobs.sort(key=lambda j: -(j[2][3] * j[2][2] if j[1] == "scene" else 1e9 if j[1] == "emerge" else 0))
    os.makedirs(a.out, exist_ok=True)
    with Pool(a.jobs) as pool:
        cases = [c for r in pool.imap_unordered(job, jobs) for c in r]
    order = list(SET_CODE)
    cases.sort(key=lambda c: (order.index(c["set"]), c["name"]))
    total = sum(c["evt_bytes"] for c in cases)
    per_set = {}
    for c in cases:
        d = per_set.setdefault(c["set"], dict(cases=0, evt_bytes=0, beats=0, pixels=0))
        d["cases"] += 1
        d["evt_bytes"] += c["evt_bytes"]
        d["beats"] += c["n_beats"]
        d["pixels"] += c["n_pixels"]
    man = dict(generated_by="scripts/gen_cases.py", params="sim/params.yaml", seed=p["seed"],
               n_cases=len(cases), total_evt_bytes=total, per_set=per_set, cases=cases)
    with open(os.path.join(a.out, "manifest.json"), "w") as fh:
        json.dump(man, fh, indent=1)
    dt = time.time() - t_start
    os.makedirs(os.path.join(ROOT, "reports", "json"), exist_ok=True)
    with open(os.path.join(ROOT, "reports", "json", "data.json"), "w") as fh:
        json.dump(dict(n_cases=len(cases), total_evt_mb=round(total / 1e6, 2),
                       total_beats=sum(c["n_beats"] for c in cases),
                       total_pixels=sum(c["n_pixels"] for c in cases),
                       per_set={k: dict(v, evt_mb=round(v["evt_bytes"] / 1e6, 2)) for k, v in per_set.items()},
                       gen_seconds=round(dt, 1), jobs=a.jobs), fh, indent=1)
    for k, v in per_set.items():
        print(f"  {k:10s} {v['cases']:3d} cases  {v['evt_bytes'] / 1e6:8.2f} MB evt  {v['beats']:>10d} beats  "
              f"{v['pixels']:>7d} px")
    print(f"gen_cases: {len(cases)} cases, {total / 1e6:.1f} MB .evt, {dt:.1f} s -> {a.out}/manifest.json")
    if total / 1e6 > a.max_mb:
        print(f"ERROR: total .evt size {total / 1e6:.1f} MB exceeds budget {a.max_mb} MB", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
