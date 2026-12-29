"""Volume & robustness regression of the product build (MAX_W=1024, MAX_LABELS=4096) with the bound SVA
checker (--assert), random TVALID gaps and random TREADY, against
  * OpenCV cv2.connectedComponentsWithStats (multiset of area, bbox, sum_x, sum_y), and
  * golden/ccl_model.py (exact blob order, labels_used, overflow, STALL_CYCLES register).
Inputs: 10,000 random 64x64 frames, 200 frames of 640x480 from the shape generators, binarized
scikit-image images, synthetic PCB-defect masks, MIN_AREA cases, malformed frames, and the 1024x64
spacing-2 dot-lattice overflow frame followed by a normal frame.
Usage: volume.py [--quick] ; writes reports/volume.json, reports/volume.md, reports/stall_model_vs_rtl.csv
"""
import argparse
import csv
import json
import os
import subprocess
import sys
import time
from multiprocessing import Pool

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tb", "verilator"))
from golden import ccl_model as M  # noqa: E402
from golden import stimgen as G  # noqa: E402
import vlio  # noqa: E402

HARNESS = os.path.join(ROOT, "build", "vl_product_sva", "harness")


def skimage_frames():
    from skimage import data, filters
    out = []
    for name in ("coins", "hubble_deep_field", "cell", "microaneurysms", "page", "text"):
        img = getattr(data, name)()
        if img.ndim == 3:
            img = (img[..., :3].astype(np.int64) @ np.array([299, 587, 114]) // 1000).astype(np.uint8)
        img = img[:1024, :1024].astype(np.uint8)
        t = int(filters.threshold_otsu(img))
        pol = 1 if name in ("page", "text") else 0          # dark text / objects on bright paper
        for morph in (0, 1):
            out.append(dict(img=img, thresh=t, polarity=pol, mask_mode=0, morph_en=morph, min_area=0,
                            tag=f"skimage:{name}:morph{morph}"))
        out.append(dict(img=img, thresh=t, polarity=pol, mask_mode=0, morph_en=1, min_area=20,
                        tag=f"skimage:{name}:minarea20"))
    return out


def deep_chain(k):
    """k teeth of growing height (tooth i spans rows k-1-i..k) joined by one row: labels are allocated right
    to left in age order, unions by smaller root build an MT chain, and the find on the joining row walks
    depth ~k-1 (construction from the adversarial review; first-hop compression does not bound it)."""
    W, H = 3 * k + 3, k + 3
    m = np.zeros((H, W), np.uint8)
    for i in range(k):
        m[k - 1 - i:k + 1, 3 * i + 1] = 1
    m[k + 1, :] = 1
    m[k + 2, 0] = 1
    return m

def build_frames(quick=False):
    rng = np.random.default_rng(2026)
    frames = []
    n64 = 1000 if quick else 10000
    names = list(G.SHAPES)
    for i in range(n64):
        if i % 2 == 0:
            m = G.random_density(64, 64, float(rng.uniform(0.02, 0.98)), 70000 + i)
        else:
            m = G.shape(names[i % len(names)], 64, 64, 70000 + i)
        fr = dict(img=m, mask_mode=1, tag="rand64")
        if i % 10 == 3:
            fr["min_area"] = int(rng.integers(1, 9))
        if i % 10 == 7:  # gray path: threshold + polarity (+ morph)
            g = G.blobs_gray(64, 64, 80000 + i)
            fr = dict(img=g, mask_mode=0, thresh=int(rng.integers(40, 200)), polarity=int(rng.integers(0, 2)),
                      morph_en=int(rng.integers(0, 2)), tag="gray64")
        frames.append(fr)
    nvga = 20 if quick else 200
    big = ["random", "salt", "spiral", "comb_up", "comb_down", "rings", "staircase", "u", "w",
           "lattice3", "lattice5", "border", "rects", "pcb", "full", "empty"]
    for i in range(nvga):
        m = G.shape(big[i % len(big)], 480, 640, 90000 + i)
        frames.append(dict(img=m, mask_mode=1, morph_en=int(i % 5 == 0), tag="vga"))
    frames += skimage_frames()
    for i in range(20 if quick else 100):
        h, w = int(rng.integers(32, 257)), int(rng.integers(32, 257))
        frames.append(dict(img=G.pcb_defect_mask(h, w, 95000 + i), mask_mode=1, min_area=int(i % 3),
                           tag="pcb"))
    # overflow: 1024x64 spacing-2 lattice (16,384 labels > 4,095) then a normal frame
    frames.append(dict(img=G.dot_lattice(64, 1024, 0, 2), mask_mode=1, tag="overflow_lattice"))
    frames.append(dict(img=G.random_rects(64, 1024, 99, n=60), mask_mode=1, tag="after_overflow"))
    # label capacity exactly at the limit: 4095 isolated dots (fits), 4096 dots (overflow)
    cap = np.zeros((16, 1024), np.uint8); cap[0:16:2, 0:1024:2] = 1          # 8 x 512 = 4096 dots
    c4095 = cap.copy(); c4095[14, 1022] = 0
    frames.append(dict(img=c4095, mask_mode=1, tag="capacity_4095"))
    frames.append(dict(img=cap, mask_mode=1, tag="capacity_4096_overflow"))
    # deep union-find chains: staircase of k teeth merged by one bottom row (find depth up to k-1)
    for k in (20, 100, 300):
        frames.append(dict(img=deep_chain(k), mask_mode=1, tag=f"deep_chain_k{k}"))
    # malformed frames (expect exactly one marker with framing_err and no blobs, then recovery)
    for i, inj in enumerate([vlio.INJ_EARLY_EOL, vlio.INJ_LATE_EOL, vlio.INJ_MID_SOF, vlio.INJ_STRAY] * 5):
        m = G.random_density(16 + i, 20 + i, 0.4, 97000 + i)
        frames.append(dict(img=m, mask_mode=1, inj=inj, inj_arg=int(rng.integers(1, m.size)), tag=f"malformed{inj}"))
        frames.append(dict(img=G.random_density(16, 16, 0.5, 98000 + i), mask_mode=1, tag="after_malformed"))
    return frames


def expected(fr):
    img = np.asarray(fr["img"])
    mask = M.binarize(img, fr.get("thresh", 127), fr.get("polarity", 0), fr.get("mask_mode", 0))
    if fr.get("morph_en", 0):
        mask = M.morph_open3(mask)
    r = M.ccl_stream(mask, max_labels=4096, min_area=fr.get("min_area", 0))
    cv = None
    if not r["overflow"]:
        # OpenCV oracle with an independent front end: cv2.threshold + cv2.morphologyEx (not the model's code)
        import cv2
        if fr.get("mask_mode", 0):
            cvm = (img & 1).astype(np.uint8)
        else:
            typ = cv2.THRESH_BINARY_INV if fr.get("polarity", 0) else cv2.THRESH_BINARY
            _, cvm = cv2.threshold(img, int(fr.get("thresh", 127)), 1, typ)
        if fr.get("morph_en", 0):
            cvm = cv2.morphologyEx(cvm, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
        assert np.array_equal(cvm, mask), "model front end != cv2 front end"
        cv = M.opencv_blobs(cvm, fr.get("min_area", 0))
    return dict(blobs=r["blobs"], labels_used=r["labels_used"], overflow=int(r["overflow"]),
                stall=r["stall_cycles"], cv=cv, fg=int(mask.sum()))


def run_chunk(args):
    k, frames, seed, gap, bp = args
    fin = os.path.join(ROOT, "build", "volume", f"in_{k}.bin")
    fout = os.path.join(ROOT, "build", "volume", f"out_{k}.bin")
    vlio.write_frames(fin, frames)
    p = subprocess.run([HARNESS, "--file", fin, "--out", fout, "--seed", str(seed), "--gap", str(gap),
                        "--bp", str(bp), "--quiet"], capture_output=True, text=True, timeout=7200)
    try:
        res = vlio.read_results(fout) if os.path.exists(fout) else []
    except ValueError:      # truncated output: the harness stopped (assertion / watchdog)
        res = []
    # stray beats between frames are dropped (STATUS.framing) and the frame itself is valid
    exp = [expected(f) if f.get("inj", 0) in (0, vlio.INJ_STRAY) else None for f in frames]
    return k, p.returncode, p.stdout[-2000:] + p.stderr[-2000:], res, exp


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--quick", action="store_true")
    a = ap.parse_args()
    os.makedirs(os.path.join(ROOT, "build", "volume"), exist_ok=True)
    t0 = time.time()
    frames = build_frames(a.quick)
    chunks, cur, px = [], [], 0
    for f in frames:
        cur.append(f); px += f["img"].size
        if px > 1_500_000:
            chunks.append(cur); cur, px = [], 0
    if cur:
        chunks.append(cur)
    jobs = []
    for k, c in enumerate(chunks):
        gap = [0.0, 0.1, 0.3, 0.5][k % 4]
        bp = [0.0, 0.3, 0.6, 0.9][(k + 1) % 4]
        jobs.append((k, c, 1000 + k, gap, bp))
    with Pool(4) as pool:
        outs = pool.map(run_chunk, jobs)
    stats = dict(frames=0, markers=0, blobs=0, mism_opencv=0, mism_model=0, stall_mismatch=0, sva_or_harness_fail=0,
                 overflow_ok=None, after_overflow_ok=None, malformed_ok=0, malformed=0, by_tag={})
    rows = []
    fails = []
    for (k, rc, log, res, exp), (_, frames_k, seed, gap, bp) in zip(outs, jobs):
        if rc != 0:
            stats["sva_or_harness_fail"] += 1
            fails.append(f"chunk {k} rc={rc}: {log[-600:]}")
        byidx = {}
        for r in res:
            byidx.setdefault(r["idx"], []).append(r)
        for i, (f, e) in enumerate(zip(frames_k, exp)):
            stats["frames"] += 1
            tag = f["tag"]
            bt = stats["by_tag"].setdefault(tag, dict(frames=0, blobs=0, bad=0))
            bt["frames"] += 1
            rr = byidx.get(i, [])
            stats["markers"] += len(rr)
            if e is None:  # malformed: first marker must be framing_err with no blobs
                stats["malformed"] += 1
                ok = len(rr) >= 1 and rr[0]["framing_err"] == 1 and rr[0]["nblobs"] == 0
                stats["malformed_ok"] += int(ok)
                if not ok:
                    bt["bad"] += 1; fails.append(f"malformed chunk {k} frame {i}: {rr[:1]}")
                continue
            if len(rr) != 1:
                bt["bad"] += 1; fails.append(f"chunk {k} frame {i} {tag}: {len(rr)} markers"); continue
            r = rr[0]
            if f.get("inj", 0) == vlio.INJ_STRAY:
                stats["malformed"] += 1
                ok_st = (r["reg_status"] & 1) == 1
                stats["malformed_ok"] += int(ok_st)
                if not ok_st:
                    fails.append(f"stray beats did not set STATUS.framing chunk {k} frame {i}")
            got = [tuple(b) for b in r["blobs"]]
            bt["blobs"] += len(got); stats["blobs"] += len(got)
            ok_model = (got == [tuple(b) for b in e["blobs"]] and r["labels_used"] == e["labels_used"]
                        and r["overflow"] == e["overflow"] and r["framing_err"] == 0)
            ok_cv = e["cv"] is None or M.multiset_equal(got, e["cv"])
            ok_stall = r["reg_stall_cycles"] == e["stall"]
            rows.append((k, i, tag, f["img"].shape[1], f["img"].shape[0], e["fg"], len(got), e["labels_used"],
                         e["stall"], r["reg_stall_cycles"], int(ok_stall)))
            if not ok_model:
                stats["mism_model"] += 1; bt["bad"] += 1; fails.append(f"model mismatch chunk {k} frame {i} {tag}")
            if not ok_cv:
                stats["mism_opencv"] += 1; bt["bad"] += 1; fails.append(f"opencv mismatch chunk {k} frame {i} {tag}")
            if not ok_stall:
                stats["stall_mismatch"] += 1
                fails.append(f"stall mismatch chunk {k} frame {i} {tag}: rtl {r['reg_stall_cycles']} model {e['stall']}")
            if tag == "overflow_lattice":
                stats["overflow_ok"] = bool(r["overflow"] == 1 and r["nblobs"] == 0 and r["labels_used"] == 4095)
            if tag == "after_overflow":
                stats["after_overflow_ok"] = bool(ok_model and ok_cv and r["overflow"] == 0)
    stats["seconds"] = round(time.time() - t0, 1)
    stats["fails"] = fails[:50]
    with open(os.path.join(ROOT, "reports", "stall_model_vs_rtl.csv"), "w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["chunk", "frame", "tag", "w", "h", "fg_pixels", "blobs", "labels_used", "stall_model",
                    "stall_rtl", "equal"])
        w.writerows(rows)
    json.dump(stats, open(os.path.join(ROOT, "reports", "volume.json"), "w"), indent=2)
    with open(os.path.join(ROOT, "reports", "volume.md"), "w") as fh:
        fh.write("# Volume & robustness regression (product build, SVA on, random TVALID/TREADY)\n\n")
        fh.write("| set | frames | blobs | mismatching frames |\n|---|---|---|---|\n")
        for t, v in sorted(stats["by_tag"].items()):
            fh.write(f"| {t} | {v['frames']} | {v['blobs']} | {v['bad']} |\n")
        fh.write(f"\nTotal frames {stats['frames']}, markers {stats['markers']}, blobs {stats['blobs']}; "
                 f"mismatches vs OpenCV {stats['mism_opencv']}, vs model {stats['mism_model']}; "
                 f"STALL_CYCLES mismatches {stats['stall_mismatch']} of {len(rows)} frames; "
                 f"SVA/harness failures {stats['sva_or_harness_fail']}; overflow frame ok {stats['overflow_ok']}, "
                 f"next frame ok {stats['after_overflow_ok']}; malformed ok {stats['malformed_ok']}/{stats['malformed']}. "
                 f"Runtime {stats['seconds']} s.\n")
    print(json.dumps({k: v for k, v in stats.items() if k not in ("by_tag",)}, indent=1))
    bad = (stats["mism_opencv"] or stats["mism_model"] or stats["stall_mismatch"] or stats["sva_or_harness_fail"]
           or not stats["overflow_ok"] or not stats["after_overflow_ok"] or stats["malformed_ok"] != stats["malformed"])
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
