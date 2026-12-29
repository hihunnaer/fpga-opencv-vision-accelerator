#!/usr/bin/env python3
"""Exhaustive small-frame check of cca_link_core (v2.0), core-level Verilator build with tb/sva/rimg_core_sva.sv.

For each geometry every CONTRACT-VALID link image is enumerated (every obstacle mask x every subset of the
possible links: left only between horizontally adjacent obstacles with ring > 0, up only between vertically
adjacent obstacles with column > 0, wrap only between last-column and column-0 obstacles of the same ring) and all
frames are streamed back to back WITHOUT reset, with random i_valid gaps and random o_ready / d_ready, debug on,
N_MIN = 1. Per frame:
  model : object + debug streams beat-for-beat == golden/rimg_model.py (incl. footer, STALL_CYCLES, dump)
  BFS   : partition (provisional labels on the debug stream resolved through the dumped parent table with
          golden/rimg_bfs.resolve_dump) == components of the link graph (golden/rimg_bfs.components, no union-find)
          and number of objects == number of components, for builds where MAX_LABELS-1 >= pixels (no overflow
          possible); for the undersized builds (overflow reachable) the resolved partition of the labelled pixels
          REFINES the components and the dropped pixels (obstacle, label 0) == footer word 4
Builds: ML = 16 / 8 with MAX_LABELS-1 >= pixels (no overflow possible) and undersized ML = 8 for 3x3, ML = 4 for
3x2 / 2x3 (overflow reachable, dropped pixels exact).
A second pass per geometry with no gaps / no back-pressure measures the longest frame (cycles from the first
presentation to the footer TLAST): this bounds FRAME_MAX of the formal tasks (formal/v2).
Writes reports/v2/core_exhaustive.json and .md."""
import itertools
import json
import os
import struct
import subprocess
import sys
import time

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from golden import rimg_bfs as G  # noqa: E402
from golden import rimg_model as M  # noqa: E402

GEOMS = [(3, 3, 16), (4, 2, 16), (2, 4, 16), (3, 2, 8), (2, 3, 8), (2, 2, 8), (1, 4, 8), (4, 1, 8), (3, 3, 8),
         (3, 2, 4), (2, 3, 4)]


def enum_frames(R, C):
    N = R * C
    for om in range(1 << N):
        o = [(om >> i) & 1 for i in range(N)]
        slots = []
        for i in range(N):
            x, y = i % R, i // R
            if o[i] and x > 0 and o[i - 1]:
                slots.append(("l", i))
            if o[i] and y > 0 and o[i - R]:
                slots.append(("u", i))
            if o[i] and C > 1 and y == C - 1 and o[x]:
                slots.append(("w", i))
        for lm in range(1 << len(slots)):
            ll = [0] * N; lu = [0] * N; lw = [0] * N
            for j, (k, i) in enumerate(slots):
                if (lm >> j) & 1:
                    {"l": ll, "u": lu, "w": lw}[k][i] = 1
            yield o, ll, lu, lw


def fe_of(R, C, fr):
    o, ll, lu, lw = fr
    a = lambda v: np.array(v, np.int64).reshape(C, R)
    xs = np.tile(np.arange(R), (C, 1)); ys = np.repeat(np.arange(C)[:, None], R, axis=1)
    return dict(obst=a(o), ll=a(ll), lu=a(lu), lw=a(lw), cls=a(o) * 2, xcm=xs, ycm=ys, zcm=xs - ys)


def build(R, C, ML, d):
    os.makedirs(d, exist_ok=True)
    cmd = ["verilator", "--cc", "--exe", "--build", "-O2", "--x-assign", "fast", "--x-initial", "fast", "-Wno-fatal",
           "--assert", "--top-module", "cca_link_core", "-j", "1", "-Mdir", d, f"-GRINGS={R}", f"-GCOLS={C}",
           f"-GMAX_LABELS={ML}", os.path.join(ROOT, "rtl/sdp_ram.sv"), os.path.join(ROOT, "rtl/v2/cca_link_core.sv"),
           os.path.join(ROOT, "tb/sva/rimg_core_sva.sv"), os.path.join(ROOT, "tb/v2/core_tb.cpp"), "-o", "core_tb",
           "-CFLAGS", "-std=c++17 -O2"]
    p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    open(os.path.join(d, "build.log"), "wb").write(p.stdout)
    return p.returncode


def write_in(path, R, C, frames):
    with open(path, "wb") as fh:
        fh.write(struct.pack("<7I", 0x54434B4C, 1, len(frames), R, C, 1, 1))
        buf = []
        for fr in frames:
            o, ll, lu, lw = fr
            for i in range(R * C):
                x, y = i % R, i // R
                buf += [o[i] | (ll[i] << 1) | (lu[i] << 2) | (lw[i] << 3) | ((2 * o[i]) << 4),
                        (x & 0xFFFF) | ((y & 0xFFFF) << 16), (x - y) & 0xFFFF]
        fh.write(np.array(buf, dtype="<u4").tobytes())


def read_out(path):
    raw = open(path, "rb").read()
    a = np.frombuffer(raw[8:8 + (len(raw) - 8) // 12 * 12], dtype="<u4").reshape(-1, 3)
    return a


def main():
    t0 = time.time()
    rep = {}
    ok_all = True
    for R, C, ML in GEOMS:
        key = f"{R}x{C} ML{ML}"
        d = os.path.join(ROOT, "build", "v2_core", f"r{R}c{C}m{ML}")
        if build(R, C, ML, d):
            rep[key] = dict(pass_=False, error="build failed")
            ok_all = False
            continue
        frames = list(enum_frames(R, C))
        res = {}
        for mode, (gap, bp, seed) in (("random", (0.3, 0.3, 11)), ("full_rate", (0.0, 0.0, 1))):
            inp, outp = os.path.join(d, f"{mode}.in"), os.path.join(d, f"{mode}.out")
            write_in(inp, R, C, frames)
            ts = time.time()
            p = subprocess.run([os.path.join(d, "core_tb"), "--in", inp, "--out", outp, "--seed", str(seed),
                                "--gap", str(gap), "--bp", str(bp)], stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
            if p.returncode:
                res[mode] = dict(rc=p.returncode, log=p.stdout.decode()[-1500:])
                continue
            a = read_out(outp)
            cyc = [int(r[1]) for r in a if r[0] == 4]
            objs = [(int(r[1]), int(r[2] & 1), int((r[2] >> 1) & 1)) for r in a if r[0] == 1]
            dbgs = [(int(r[1]), int(r[2] & 1)) for r in a if r[0] == 2]
            # split
            of, cur = [], []
            for b in objs:
                cur.append(b)
                if b[1] and b[2]:
                    of.append(cur); cur = []
            df, cur = [], []
            for b in dbgs:
                cur.append(b)
                if b[1]:
                    df.append(cur); cur = []
            cfg = M.Cfg(rings=R, cols=C, max_labels=ML, n_min=1)
            core = M.Core(cfg)
            mism = bfs_mism = ovf = part_checked = 0
            for i, fr in enumerate(frames):
                fe = fe_of(R, C, fr)
                r = core.frame(fe)
                ovf += r["overflow"]
                if i >= len(of) or i >= len(df) or of[i] != M.obj_stream(r) or df[i] != M.dbg_beats(fe, r):
                    mism += 1
                    continue
                o, ll, lu, lw = fr
                links = set()
                for j in range(R * C):
                    x, y = j % R, j // R
                    if ll[j]:
                        links.add(((y, x - 1), (y, x)))
                    if lu[j]:
                        links.add(((y - 1, x), (y, x)))
                    if lw[j]:
                        links.add(((0, x), (y, x)))
                cls = [[2 * o[y * R + x] for x in range(R)] for y in range(C)]
                comp, groups = G.components(cls, links, R, C)
                comp_flat = [comp[j // R][j % R] for j in range(R * C)]
                # RTL partition: provisional labels (debug pixel beats) resolved through the dumped parent table
                dd = df[i]
                plab = [d & 0xFFFF for d, _ in dd[:R * C]]
                dump = [((d >> 16) & 0x3FFF, d & 0xFFFF) for d, _ in dd[R * C:] if (d >> 30) == 2]
                try:
                    fin = G.resolve_dump(plab, dump)
                except ValueError:
                    bfs_mism += 1
                    continue
                part_checked += 1
                footer = [b[0] for b in of[i][-8:]]
                if ML - 1 >= R * C:
                    if len(groups) != len(r["objs"]) or not G.same_partition(fin, comp_flat):
                        bfs_mism += 1
                else:
                    dropped = sum(1 for j in range(R * C) if o[j] and fin[j] == 0)
                    if (not G.refines(fin, comp_flat) or dropped != footer[4]
                            or any(fin[j] and not o[j] for j in range(R * C))):
                        bfs_mism += 1
            res[mode] = dict(rc=0, frames=len(frames), footers=len(of), model_mismatches=mism,
                             bfs_check="partition == BFS components" if ML - 1 >= R * C
                             else "partition refines BFS components, dropped == footer",
                             bfs_mismatches=bfs_mism, partition_checked=part_checked,
                             overflow_frames=ovf, max_frame_cycles=max(cyc) if cyc else None, wall_s=round(time.time() - ts, 1))
        ok = all(v.get("rc") == 0 and v.get("model_mismatches") == 0 and v.get("bfs_mismatches") == 0
                 and v.get("partition_checked") == v.get("frames")
                 and v.get("footers") == v.get("frames") for v in res.values()) and len(res) == 2
        rep[key] = dict(R=R, C=C, ML=ML, runs=res, pass_=ok)
        ok_all &= ok
        print(key, json.dumps(res))
    out = dict(geometries=rep, pass_=ok_all, wall_s=round(time.time() - t0, 1),
               total_frames=sum(v["runs"]["random"]["frames"] for v in rep.values() if "runs" in v and "random" in v["runs"]))
    os.makedirs(os.path.join(ROOT, "reports", "v2"), exist_ok=True)
    json.dump(out, open(os.path.join(ROOT, "reports", "v2", "core_exhaustive.json"), "w"), indent=1)
    with open(os.path.join(ROOT, "reports", "v2", "core_exhaustive.md"), "w") as fh:
        fh.write("# cca_link_core exhaustive small frames (generated by scripts/v2_core_exhaustive.py)\n\n"
                 "Every contract-valid {obstacle, link} image, back to back without reset, SVA on, N_MIN = 1, debug on. "
                 "BFS check per frame: the RTL partition (debug-stream labels resolved through the dumped parent table) "
                 "== BFS components (+ object count) where MAX_LABELS-1 >= pixels; on the undersized builds (ML4 3x2 / "
                 "2x3, ML8 3x3) the partition of the labelled pixels refines the components and the dropped pixels "
                 "match the footer.\n\n"
                 "| geometry | frames | random gaps/bp: model mism | BFS partition mism | overflow frames | full rate: model mism | "
                 "max frame cycles (full rate) | pass |\n|---|---|---|---|---|---|---|---|\n")
        for k, v in rep.items():
            rr, fr_ = v.get("runs", {}).get("random", {}), v.get("runs", {}).get("full_rate", {})
            fh.write(f"| {k} | {rr.get('frames')} | {rr.get('model_mismatches')} | {rr.get('bfs_mismatches')} "
                     f"({'refinement' if v.get('ML', 0) - 1 < v.get('R', 0) * v.get('C', 0) else 'equal'}) | "
                     f"{rr.get('overflow_frames')} | {fr_.get('model_mismatches')} | {fr_.get('max_frame_cycles')} | {v['pass_']} |\n")
        fh.write(f"\nTotal frames (random pass) {out['total_frames']}; PASS: {ok_all}\n")
    return 0 if ok_all else 1


if __name__ == "__main__":
    sys.exit(main())
