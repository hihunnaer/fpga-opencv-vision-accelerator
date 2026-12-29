#!/usr/bin/env python3
"""Fourier-mode variants of the regression data sets (spec §4.F) for the Verilator bit-exact run.

For every case of the selected sets in build/data/manifest.json, writes build/fourier/<set>/<name>.*:
the same event stream (.evt and the ground-truth files are symlinks), the same register writes plus,
at every frame, CTRL = 2 (FOURIER_EN) and the Fourier host policy of spec §4.F for T_DET and
CONF_SHIFT, and the golden .exp/.hexp computed by golden/dtof_ref.py with fourier_p = 1.
build/fourier/manifest.json lists them (format of build/data/manifest.json, so
tb/verilator/run_regress.py and scripts/quality.py can read it), with per-case sha256 of the expected
files and the programmed CTRL value. build/data is not modified.

usage: scripts/gen_fourier_cases.py [--data build/data] [--out build/fourier] [--sets headline,emerge,crlb,pileup]
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import sys

import numpy as np
import yaml

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "golden"))
import dtof_ref as golden  # noqa: E402

A = golden.ADDR
LINKS = (".evt", ".depth.npy", ".npz")
CTRL_F = 2


def fourier_host_regs(lambda_b: float, shots: int, cs_hist: int, k_det: float, K: int = golden.FK):
    """Host policy for a Fourier frame (spec §4.F): R noise of n uniform photons has std
    1023 * sqrt(K n / 2); n_b = shots * lambda_b; floor = two coincident photons."""
    n_b = shots * lambda_b
    tdet = max(int(math.ceil(k_det * 1023 * math.sqrt(K * n_b / 2.0))), 2 * K * 1023)
    cs = min(max(cs_hist + 5, 0), 31)
    return tdet, cs


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--data", default=os.path.join(ROOT, "build", "data"))
    ap.add_argument("--out", default=os.path.join(ROOT, "build", "fourier"))
    ap.add_argument("--sets", default="headline,emerge,crlb,pileup")
    a = ap.parse_args(argv)
    sets = a.sets.split(",")
    params = yaml.safe_load(open(os.path.join(ROOT, "sim", "params.yaml")))
    k_det = float(params["host"]["K_DET"])
    with open(os.path.join(a.data, "manifest.json")) as f:
        man = json.load(f)
    out_cases = []
    for c in man["cases"]:
        if c["set"] not in sets:
            continue
        src = c.get("prefix") or os.path.join(a.data, c["set"], c["name"])
        if not os.path.isabs(src):
            src = os.path.join(ROOT, src)
        dst_dir = os.path.join(a.out, c["set"])
        os.makedirs(dst_dir, exist_ok=True)
        dst = os.path.join(dst_dir, c["name"])
        for ext in LINKS:
            if os.path.lexists(dst + ext):
                os.remove(dst + ext)
            os.symlink(os.path.abspath(src + ext), dst + ext)
        with open(src + ".meta.json") as f:
            meta = json.load(f)
        writes = golden.parse_regs(src + ".regs")
        with open(src + ".regs") as f:
            text = f.read()
        lines = [text.rstrip("\n")]
        pol = []
        for fi, fr in enumerate(meta["frame_info"]):
            tdet, cs = fourier_host_regs(float(fr["lambda_b"]), int(fr["shots"]), int(fr["regs"]["CONF_SHIFT"]), k_det)
            pol.append(dict(T_DET=tdet, CONF_SHIFT=cs))
            for name, v in (("CTRL", CTRL_F), ("T_DET", tdet), ("CONF_SHIFT", cs)):
                lines.append(f"{fi} {A[name]:02x} {v:08x}")
                writes.setdefault(fi, []).append((A[name], v))
        with open(dst + ".regs", "w") as f:
            f.write("\n".join(lines) + "\n")
        evt = np.fromfile(src + ".evt", dtype="<u2")
        res = golden.run(evt, writes, fourier_p=1)
        res.exp.astype("<u8").tofile(dst + ".exp")
        res.hexp.astype("<u4").tofile(dst + ".hexp")
        meta["fourier"] = True
        meta["fourier_policy"] = pol
        meta["prefix"] = os.path.relpath(dst, ROOT)
        with open(dst + ".meta.json", "w") as f:
            json.dump(meta, f, indent=1)
        out_cases.append(dict(c, prefix=os.path.relpath(dst, ROOT), fourier_ctrl=CTRL_F, fourier_policy=pol,
                              exp_sha256=hashlib.sha256(open(dst + ".exp", "rb").read()).hexdigest(),
                              hexp_sha256=hashlib.sha256(open(dst + ".hexp", "rb").read()).hexdigest()))
        print(f"gen_fourier: {c['set']}/{c['name']}: {len(res.exp)} px, {len(res.hexp)} hist beats")
    with open(os.path.join(a.out, "manifest.json"), "w") as f:
        json.dump(dict(generated_by="scripts/gen_fourier_cases.py", source=os.path.relpath(a.data, ROOT),
                       fourier=True, fourier_k=golden.FK,
                       golden_config="golden/dtof_ref.py run(fourier_p=1), regs + CTRL=2, Fourier T_DET/CONF_SHIFT "
                                     "host policy at every frame",
                       sets=sets, n_cases=len(out_cases), cases=out_cases), f, indent=1)
    print(f"gen_fourier: {len(out_cases)} cases -> {a.out}/manifest.json")
    return 0


if __name__ == "__main__":
    sys.exit(main())
