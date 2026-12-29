#!/usr/bin/env python3
"""Flash-array mode (stretch 4) stimulus: split every scenario case of build/data into FLASH_P column-
interleaved pixel lanes and compute the per-lane golden with golden/dtof_ref.py.

Mapping (rtl/dtof_flash_top.sv): image column c of every frame -> lane c mod P, lane-local column c div P;
each lane is a W/P x H image in raster order. Per lane k the stream keeps the original pixels' beats; SOF is
set on the first beat of the lane's first pixel of each frame (= image pixel k of the frame).
Registers are broadcast to all lanes, so one .regs file serves all lanes: W -> W/P; DBG_PIXEL d -> the
lane-local raster index of image pixel d (every lane then dumps the histogram of its pixel at that local
index; lane (d mod W) mod P dumps image pixel d itself).

Outputs per case (build/flash<P>/<set>/<name>): .regs, .L<k>.evt, .L<k>.exp, .L<k>.hexp (formats of
docs/spec.md §8) and a manifest.json. Self-checks (exit 1 on failure): the per-lane golden depth words
re-interleaved in raster order equal the original single-pixel golden .exp (TDATA bits 31:0 and TUSER of
image pixel 0 of every frame; TLAST of lane P-1 == the original EOL), and lane (d mod W) mod P's debug
histogram equals the original .hexp.
"""
import argparse
import hashlib
import json
import os
import sys

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "golden"))
import dtof_ref as golden  # noqa: E402

A_W, A_DBG = 0x08, 0x28
M32 = np.uint64(0xFFFFFFFF)


def sha(p):
    return hashlib.sha256(open(p, "rb").read()).hexdigest()


def split_case(c, data_dir, out_dir, P, coates_p):
    src = os.path.join(ROOT, c["prefix"]) if not os.path.isabs(c["prefix"]) else c["prefix"]
    if not os.path.exists(src + ".evt"):
        src = os.path.join(data_dir, c["set"], c["name"])
    meta = json.load(open(src + ".meta.json"))
    fi = meta["frame_info"]
    for f in fi:
        if f["W"] % P:
            return None, f"W={f['W']} not divisible by P={P}"
    evt = np.fromfile(src + ".evt", dtype="<u2")
    last = (evt >> 14) & 1
    sof = (evt >> 13) & 1
    first = np.concatenate(([1], last[:-1])).astype(bool)
    if np.any(sof[~first]):
        return None, "SOF on a non-first beat"
    starts = np.flatnonzero(first)
    ends = np.flatnonzero(last) + 1
    n_pix = len(starts)
    psof = sof[starts].astype(bool)
    fstarts = np.flatnonzero(psof)
    if len(fstarts) != len(fi) or (n_pix and fstarts[0] != 0):
        return None, "pixels before the first SOF or frame count mismatch"
    bounds = list(fstarts) + [n_pix]
    pix_of_beat = np.cumsum(first) - 1
    lane_of_pix = np.zeros(n_pix, dtype=np.int64)
    lane_pix = [[] for _ in range(P)]
    lane_sof = [[] for _ in range(P)]
    for f, (p0, p1) in enumerate(zip(bounds[:-1], bounds[1:])):
        W, H = fi[f]["W"], fi[f]["H"]
        if p1 - p0 != W * H:
            return None, f"frame {f} has {p1 - p0} pixels, not W*H = {W * H}"
        i = np.arange(p1 - p0)
        lane = (i % W) % P
        lane_of_pix[p0:p1] = lane
        for k in range(P):
            sel = p0 + i[lane == k]
            lane_pix[k].append(sel)
            s = np.zeros(len(sel), dtype=bool)
            s[0] = True
            lane_sof[k].append(s)
    writes = golden.parse_regs(src + ".regs")
    lw = {}
    for f, ws in writes.items():
        W = fi[f]["W"] if f < len(fi) else fi[-1]["W"]
        out = []
        for a, v in ws:
            if (a & 0xFC) == A_W:
                assert (v & 0xFFF) == W, "W write must match the frame geometry"
                v = (v & ~0xFFF) | (W // P)
            elif (a & 0xFC) == A_DBG:
                d = v & 0xFFFFFF
                v = (v & ~0xFFFFFF) | ((d // W) * (W // P) + (d % W) // P)
            out.append((a, v))
        lw[f] = out
    dst = os.path.join(out_dir, c["set"], c["name"])
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    with open(dst + ".regs", "w") as fh:
        fh.write(f"# flash split P={P} of {os.path.relpath(src, ROOT)}.regs: W -> W/P, DBG_PIXEL -> lane-local index\n")
        for f in sorted(lw):
            for a, v in lw[f]:
                fh.write(f"{f} {a:02x} {v:08x}\n")
    exps, lanes = [], []
    for k in range(P):
        pix = np.concatenate(lane_pix[k])
        sofs = np.concatenate(lane_sof[k])
        assert np.all(np.diff(pix) > 0)
        idx = np.flatnonzero(lane_of_pix[pix_of_beat] == k)
        le = evt[idx] & np.uint16(~(1 << 13) & 0xFFFF)
        le[np.cumsum(np.concatenate(([0], ends[pix] - starts[pix])))[:-1][sofs]] |= np.uint16(1 << 13)
        le.astype("<u2").tofile(f"{dst}.L{k}.evt")
        res = golden.run(le, lw, coates_p=coates_p)
        res.exp.astype("<u8").tofile(f"{dst}.L{k}.exp")
        res.hexp.astype("<u4").tofile(f"{dst}.L{k}.hexp")
        exps.append(res.exp)
        lanes.append(dict(n_beats=int(len(le)), n_pixels=int(len(pix)), n_photons=int(((le >> 15) & 1).sum()),
                          n_frames=len(fi), n_hist_beats=int(len(res.hexp)),
                          exp_sha256=sha(f"{dst}.L{k}.exp")))
    # self-check against the single-pixel golden of the whole image
    orig = np.fromfile(src + ".exp", dtype="<u8")
    n = len(exps[0])
    if any(len(e) != n for e in exps) or n * P != len(orig):
        return None, "lane word counts differ"
    inter = np.stack(exps, axis=1).ravel()
    if not np.array_equal(inter & M32, orig & M32):
        return None, "interleaved lane golden != single-pixel golden (TDATA)"
    eol = (orig >> np.uint64(33)) & np.uint64(1)
    if not np.array_equal((exps[P - 1] >> np.uint64(33)) & np.uint64(1), eol[P - 1::P]):
        return None, "lane P-1 TLAST != single-pixel EOL"
    if not np.array_equal((exps[0] >> np.uint64(32)) & np.uint64(1), (orig[0::P] >> np.uint64(32)) & np.uint64(1)):
        return None, "lane 0 TUSER != single-pixel TUSER"
    ohexp = np.fromfile(src + ".hexp", dtype="<u4")
    dbg = [v & 0xFFFFFF for (a, v) in writes.get(0, []) if (a & 0xFC) == A_DBG]
    if len(fi) == 1 and dbg:
        k = (dbg[-1] % fi[0]["W"]) % P
        h = np.fromfile(f"{dst}.L{k}.hexp", dtype="<u4")
        if not np.array_equal(h, ohexp):
            return None, f"lane {k} debug histogram != single-pixel .hexp"
    return dict(name=c["name"], set=c["set"], prefix=os.path.relpath(dst, ROOT),
                orig_prefix=os.path.relpath(src, ROOT), P=P, lanes=lanes,
                n_pixels=int(n * P), n_depth_words=int(n * P)), None


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--data", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--p", type=int, required=True)
    ap.add_argument("--coates-p", type=int, default=1)
    ap.add_argument("--sets", default="", help="comma list of sets (default: all)")
    ap.add_argument("--max-per-set", type=int, default=0, help="0: all cases")
    a = ap.parse_args(argv)
    man = json.load(open(os.path.join(a.data, "manifest.json")))
    sets = set(a.sets.split(",")) if a.sets else None
    cases, skipped, per = [], [], {}
    for c in man["cases"]:
        if sets and c["set"] not in sets:
            continue
        if a.max_per_set and per.get(c["set"], 0) >= a.max_per_set:
            continue
        r, why = split_case(c, a.data, a.out, a.p, a.coates_p)
        if r is None:
            if "!=" in why or "differ" in why:
                print(f"FAIL {c['name']}: {why}")
                return 1
            skipped.append(dict(name=c["name"], why=why))
            continue
        per[c["set"]] = per.get(c["set"], 0) + 1
        cases.append(r)
    m = dict(generated_by="scripts/gen_flash_cases.py", P=a.p, coates_p=a.coates_p, source=a.data,
             n_cases=len(cases), skipped=skipped, per_set=per,
             self_check="interleaved per-lane golden == single-pixel golden (TDATA, TUSER, EOL, debug hist): PASS",
             cases=cases)
    os.makedirs(a.out, exist_ok=True)
    with open(os.path.join(a.out, "manifest.json"), "w") as f:
        json.dump(m, f, indent=1)
    print(f"flash P={a.p}: {len(cases)} cases ({per}), {len(skipped)} skipped, "
          f"{sum(c['n_pixels'] for c in cases)} pixels; golden self-check PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
