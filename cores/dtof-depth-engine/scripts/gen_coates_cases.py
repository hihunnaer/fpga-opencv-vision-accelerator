#!/usr/bin/env python3
"""Coates-enabled variants of the regression data sets (spec §4.2a) for the Verilator bit-exact run.

For every case of the selected sets in build/data/manifest.json, writes build/coates/<set>/<name>.*:
the same event stream (.evt and the ground-truth files are symlinks), the same register writes plus
CTRL = 1 and SHOTS = <shots of the frame> at every frame, and the golden .exp/.hexp computed by
golden/dtof_ref.py with Coates enabled. build/coates/manifest.json lists them (format of
build/data/manifest.json, so tb/verilator/run_regress.py and scripts/quality.py can read it).
build/data is not modified (the frozen data sets and gates are unchanged).

usage: scripts/gen_coates_cases.py [--data build/data] [--out build/coates] [--sets pileup,emerge,headline,crlb]
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "golden"))
import dtof_ref as golden  # noqa: E402

A = golden.ADDR
LINKS = (".evt", ".depth.npy", ".npz")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--data", default=os.path.join(ROOT, "build", "data"))
    ap.add_argument("--out", default=os.path.join(ROOT, "build", "coates"))
    ap.add_argument("--sets", default="pileup,emerge,headline,crlb")
    ap.add_argument("--link-only", action="store_true",
                    help="no Coates: link every file of the selected cases (incl. .regs/.exp/.hexp) into --out, "
                         "so a second build can run them without overwriting build/data outputs")
    a = ap.parse_args(argv)
    sets = a.sets.split(",")
    with open(os.path.join(a.data, "manifest.json")) as f:
        man = json.load(f)
    if a.link_only:
        out_cases = []
        for c in man["cases"]:
            if c["set"] not in sets:
                continue
            src = c.get("prefix") or os.path.join(a.data, c["set"], c["name"])
            src = src if os.path.isabs(src) else os.path.join(ROOT, src)
            dst = os.path.join(a.out, c["set"], c["name"])
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            for ext in LINKS + (".regs", ".exp", ".hexp", ".meta.json"):
                if os.path.lexists(dst + ext):
                    os.remove(dst + ext)
                os.symlink(os.path.abspath(src + ext), dst + ext)
            out_cases.append(dict(c, prefix=os.path.relpath(dst, ROOT)))
        with open(os.path.join(a.out, "manifest.json"), "w") as f:
            json.dump(dict(generated_by="scripts/gen_coates_cases.py --link-only", source=os.path.relpath(a.data, ROOT),
                           coates=False, sets=sets, n_cases=len(out_cases), cases=out_cases), f, indent=1)
        print(f"gen_coates: linked {len(out_cases)} cases -> {a.out}")
        return 0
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
        for fi, fr in enumerate(meta["frame_info"]):
            n = int(fr["shots"])
            assert 0 < n < (1 << 16)
            lines.append(f"{fi} {A['CTRL']:02x} {1:08x}")
            lines.append(f"{fi} {A['SHOTS']:02x} {n:08x}")
            writes.setdefault(fi, []).extend([(A["CTRL"], 1), (A["SHOTS"], n)])
        with open(dst + ".regs", "w") as f:
            f.write("\n".join(lines) + "\n")
        evt = np.fromfile(src + ".evt", dtype="<u2")
        res = golden.run(evt, writes)
        res.exp.astype("<u8").tofile(dst + ".exp")
        res.hexp.astype("<u4").tofile(dst + ".hexp")
        meta["coates"] = True
        meta["prefix"] = os.path.relpath(dst, ROOT)
        with open(dst + ".meta.json", "w") as f:
            json.dump(meta, f, indent=1)
        shots = {int(fr["shots"]) for fr in meta["frame_info"]}
        assert len(shots) == 1, "one SHOTS value per case expected"
        out_cases.append(dict(c, prefix=os.path.relpath(dst, ROOT), coates_ctrl=1, coates_shots=shots.pop(),
                              exp_sha256=hashlib.sha256(open(dst + ".exp", "rb").read()).hexdigest(),
                              hexp_sha256=hashlib.sha256(open(dst + ".hexp", "rb").read()).hexdigest()))
        print(f"gen_coates: {c['set']}/{c['name']}: {len(res.exp)} px, {len(res.hexp)} hist beats")
    with open(os.path.join(a.out, "manifest.json"), "w") as f:
        json.dump(dict(generated_by="scripts/gen_coates_cases.py", source=os.path.relpath(a.data, ROOT),
                       coates=True, golden_config="golden/dtof_ref.py run(), regs + CTRL=1, SHOTS=shots at every frame",
                       sets=sets, n_cases=len(out_cases), cases=out_cases), f, indent=1)
    print(f"gen_coates: {len(out_cases)} cases -> {a.out}/manifest.json")
    return 0


if __name__ == "__main__":
    sys.exit(main())
