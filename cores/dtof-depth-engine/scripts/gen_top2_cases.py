#!/usr/bin/env python3
"""Top-2 peak data sets (spec §4.T, stretch 3) for the Verilator bit-exact runs and the two-return report.

1. For every case of the selected sets of build/data/manifest.json: build/top2/<set>/<name>.* with the same
   event stream (.evt and ground-truth files are symlinks), the same register writes plus CTRL = 4
   (TOP2_EN) at every frame, and the golden .exp/.hexp computed with top2_p = 1 (two depth words per pixel).
2. The two-return set build/top2/tworet/: two-surface frames (sim/tworeturn.py, parameters `tworet` of
   sim/tworet.yaml, seeds from sim/params.yaml `seed`), CTRL = 4, host T_DET policy of spec §2; ground truth in
   <name>.truth.npz (t1, t2, ls1, ls2, sep, ratio per pixel).
build/top2/manifest.json lists all of them in the build/data manifest format, with the programmed CTRL and
the sha256 of every expected file (checked by tb/verilator/run_regress.py). The expected files do not
depend on COATES_P (CTRL.bit0 = 0) nor on BPC_P. build/data is not modified.

usage: scripts/gen_top2_cases.py [--data build/data] [--out build/top2] [--sets headline,emerge,crlb,pileup]
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, "golden"), os.path.join(ROOT, "sim"), os.path.join(ROOT, "scripts")]
import dtof_ref as golden  # noqa: E402
import photons  # noqa: E402
import scene as scn  # noqa: E402
import tworeturn  # noqa: E402
from gen_cases import host_regs  # noqa: E402

A = golden.ADDR
LINKS = (".evt", ".depth.npy", ".npz")
CTRL_T2 = 4


def sha(p):
    return hashlib.sha256(open(p, "rb").read()).hexdigest()


def golden_files(dst, evt, writes):
    res = golden.run(evt, writes, top2_p=1)
    res.exp.astype("<u8").tofile(dst + ".exp")
    res.hexp.astype("<u4").tofile(dst + ".hexp")
    return res


def variant(c, data_dir, out_dir):
    src = c.get("prefix") or os.path.join(data_dir, c["set"], c["name"])
    src = src if os.path.isabs(src) else os.path.join(ROOT, src)
    dst = os.path.join(out_dir, c["set"], c["name"])
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    for ext in LINKS:
        if os.path.lexists(dst + ext):
            os.remove(dst + ext)
        os.symlink(os.path.abspath(src + ext), dst + ext)
    meta = json.load(open(src + ".meta.json"))
    writes = golden.parse_regs(src + ".regs")
    lines = [open(src + ".regs").read().rstrip("\n")]
    for fi in range(len(meta["frame_info"])):
        lines.append(f"{fi} {A['CTRL']:02x} {CTRL_T2:08x}")
        writes.setdefault(fi, []).append((A["CTRL"], CTRL_T2))
    with open(dst + ".regs", "w") as f:
        f.write("\n".join(lines) + "\n")
    res = golden_files(dst, np.fromfile(src + ".evt", dtype="<u2"), writes)
    meta.update(top2=True, prefix=os.path.relpath(dst, ROOT))
    with open(dst + ".meta.json", "w") as f:
        json.dump(meta, f, indent=1)
    return dict(c, prefix=os.path.relpath(dst, ROOT), top2_ctrl=CTRL_T2, exp_sha256=sha(dst + ".exp"),
                hexp_sha256=sha(dst + ".hexp"), n_depth_words=int(len(res.exp)))


def tworet_cases(p, out_dir):
    import yaml
    with open(os.path.join(ROOT, "sim", "tworet.yaml")) as f:
        tw = yaml.safe_load(f)["tworet"]
    ph = p["physics"]
    out = []
    for ai, amb in enumerate(tw["ambient"]):
        rng = np.random.default_rng(np.random.SeedSequence([int(p["seed"]), 7, ai]))
        sc = tworeturn.scene(tw, rng)
        W, H, shots = sc["W"], sc["H"], int(tw["shots"])
        t2 = np.where(np.isnan(sc["t2"]), 0.0, sc["t2"])
        counts, tdc = tworeturn.simulate2(sc["ls1"], sc["t1"], sc["ls2"], t2, float(amb), shots, rng,
                                          ph["jitter_bins"])
        beats = photons.encode_frame(counts, tdc).astype("<u2")
        regs = host_regs(p, W, H, float(amb), shots, dbg=0)
        name = f"tw_b{amb:g}".replace(".", "p")
        dst = os.path.join(out_dir, "tworet", name)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        beats.tofile(dst + ".evt")
        writes = {0: []}
        with open(dst + ".regs", "w") as f:
            f.write("# <frame> <addr_hex> <value_hex>\n")
            for k in ("W", "H", "LOG2B", "TAPS", "T_DET", "MM_PER_BIN", "OFFSET_MM", "CONF_SHIFT", "DBG_PIXEL"):
                v = int(regs[k]) & 0xFFFFFFFF
                f.write(f"0 {A[k]:02x} {v:08x}\n")
                writes[0].append((A[k], v))
            f.write(f"0 {A['CTRL']:02x} {CTRL_T2:08x}\n")
            writes[0].append((A["CTRL"], CTRL_T2))
        res = golden_files(dst, beats, writes)
        np.savez_compressed(dst + ".truth.npz", **{k: np.asarray(sc[k], np.float64) for k in
                                                   ("t1", "t2", "ls1", "ls2", "sep", "ratio")})
        meta = dict(name=name, set="tworet", prefix=os.path.relpath(dst, ROOT), W=W, H=H, frames=1,
                    n_beats=int(len(beats)), n_pixels=W * H, n_hist_beats=int(len(res.hexp)),
                    lambda_b=float(amb), shots=shots, top2=True, tworet=dict(tw),
                    frame_info=[dict(W=W, H=H, lambda_b=float(amb), shots=shots, n_beats=int(len(beats)),
                                     n_photons=int(counts.sum()), regs={k: int(v) for k, v in regs.items()})])
        with open(dst + ".meta.json", "w") as f:
            json.dump(meta, f, indent=1)
        out.append(dict({k: meta[k] for k in ("name", "set", "prefix", "W", "H", "frames", "n_beats",
                                              "n_pixels", "n_hist_beats", "lambda_b", "shots")},
                        top2_ctrl=CTRL_T2, exp_sha256=sha(dst + ".exp"), hexp_sha256=sha(dst + ".hexp"),
                        n_depth_words=int(len(res.exp))))
        print(f"gen_top2: tworet/{name}: {W}x{H} px, {len(beats)} beats")
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--data", default=os.path.join(ROOT, "build", "data"))
    ap.add_argument("--out", default=os.path.join(ROOT, "build", "top2"))
    ap.add_argument("--sets", default="headline,emerge,crlb,pileup")
    a = ap.parse_args(argv)
    sets = a.sets.split(",")
    man = json.load(open(os.path.join(a.data, "manifest.json")))
    cases = [variant(c, a.data, a.out) for c in man["cases"] if c["set"] in sets]
    print(f"gen_top2: {len(cases)} CTRL = 4 variants of {sets}")
    cases += tworet_cases(scn.load_params(), a.out)
    with open(os.path.join(a.out, "manifest.json"), "w") as f:
        json.dump(dict(generated_by="scripts/gen_top2_cases.py", source=os.path.relpath(a.data, ROOT), top2=True,
                       golden_config="golden/dtof_ref.py run(top2_p=1), regs + CTRL=4 at every frame",
                       sets=sets + ["tworet"], n_cases=len(cases), cases=cases), f, indent=1)
    print(f"gen_top2: {len(cases)} cases -> {a.out}/manifest.json")
    return 0


if __name__ == "__main__":
    sys.exit(main())
