"""Volume & robustness regression of the label-recycling top (ccl_top_rc, product build MAX_W=1024,
MAX_LABELS=1024) with the bound SVA checker (tb/sva/ccl_sva_rc.sv, --assert), random TVALID gaps and TREADY,
against
  * OpenCV cv2.connectedComponentsWithStats (multiset of area, bbox, sum_x, sum_y; independent cv2 front end), and
  * golden/ccl_model_rc.py run as ONE persistent model per harness process (the free list carries over from frame
    to frame): exact record order (= completion order), peak live labels, ALLOCS, overflow, STALL_CYCLES.
Inputs: 10,000 random 64x64 frames, 200 frames of 640x480 from the shape generators, binarized scikit-image
images, synthetic PCB-defect masks, MIN_AREA cases, deep union-find chains, malformed frames, and many-blob frames
far beyond v1's 4,095-label capacity: 1024x64 spacing-2 lattice (16,384 blobs), 640x480 spacing-2 lattice
(76,800), 1024x1024 spacing-2 lattice (262,144 blobs: the 16-bit marker field saturates, BLOB_COUNT is 32 bit),
1024x1024 salt noise, and the bound witness (peak live labels exactly floor((3*1024+1)/4) = 768).
Usage: volume_rc.py [--quick] ; writes reports/volume_rc.json, reports/volume_rc.md, reports/stall_model_vs_rtl_rc.csv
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
sys.path.insert(0, os.path.join(ROOT, "scripts"))
from golden import ccl_model as M  # noqa: E402
from golden import ccl_model_rc as R  # noqa: E402
from golden import stimgen as G  # noqa: E402
import vlio  # noqa: E402
import volume as V1  # noqa: E402  (frame generators shared with the v1 volume run)
import live_bound_proof as LBP  # noqa: E402

HARNESS = os.path.join(ROOT, "build", "vl_rc_sva", "harness")
MAX_LABELS = 1024


def bound_witness(W, H=12):
    """Rows: empty, then the DP argmax triple (P, Q, R) of width W, repeated: peak live == floor((3W+1)/4)."""
    _, (P, Q, Rr) = LBP.witness(W)
    m = np.zeros((H, W), np.uint8)
    for k, y in enumerate(range(1, H)):
        m[y] = (P, Q, Rr)[k % 3]
    return m


def build_frames(quick=False):
    frames = [f for f in V1.build_frames(quick)
              if not f["tag"].startswith(("overflow_lattice", "after_overflow", "capacity_"))]
    # many-blob frames (v1 overflowed beyond 4,095 labels; here: no overflow, every blob reported)
    frames.append(dict(img=G.dot_lattice(64, 1024, 0, 2), mask_mode=1, tag="lattice_1024x64_16384"))
    frames.append(dict(img=G.dot_lattice(480, 640, 0, 2), mask_mode=1, tag="lattice_640x480_76800"))
    frames.append(dict(img=G.random_rects(64, 1024, 99, n=60), mask_mode=1, tag="after_lattice"))
    if not quick:
        frames.append(dict(img=G.dot_lattice(1024, 1024, 0, 2), mask_mode=1, tag="lattice_1024x1024_262144"))
        frames.append(dict(img=G.salt(1024, 1024, 4242, p=0.25), mask_mode=1, tag="salt_1024x1024"))
    frames.append(dict(img=bound_witness(1024), mask_mode=1, tag="bound_witness_1024"))
    frames.append(dict(img=bound_witness(640, 30), mask_mode=1, tag="bound_witness_640"))
    return frames


def cv_blobs(fr, mask):
    import cv2
    img = np.asarray(fr["img"])
    if fr.get("mask_mode", 0):
        cvm = (img & 1).astype(np.uint8)
    else:
        typ = cv2.THRESH_BINARY_INV if fr.get("polarity", 0) else cv2.THRESH_BINARY
        _, cvm = cv2.threshold(img, int(fr.get("thresh", 127)), 1, typ)
    if fr.get("morph_en", 0):
        cvm = cv2.morphologyEx(cvm, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
    assert np.array_equal(cvm, mask), "model front end != cv2 front end"
    return M.opencv_blobs(cvm, fr.get("min_area", 0))


def expected_chunk(frames):
    """Persistent model, frames in harness order. Malformed (non-stray) frames abort in the core -> reinit;
    INJ_MID_SOF re-sends the whole frame after the aborted attempt."""
    core = R.RCCore(MAX_LABELS)
    out = []
    for fr in frames:
        inj = fr.get("inj", 0)
        img = np.asarray(fr["img"])
        mask = M.binarize(img, fr.get("thresh", 127), fr.get("polarity", 0), fr.get("mask_mode", 0))
        if fr.get("morph_en", 0):
            mask = M.morph_open3(mask)
        if inj not in (0, vlio.INJ_STRAY):
            core.reinit()
            if inj != vlio.INJ_MID_SOF:
                out.append(None)
                continue
        r = core.frame(mask, min_area=fr.get("min_area", 0))
        out.append(dict(blobs=r["blobs"], peak=r["peak_live"], allocs=r["allocs"], overflow=int(r["overflow"]),
                        stall=r["stall_cycles"], cv=cv_blobs(fr, mask), fg=int(mask.sum()), W=mask.shape[1],
                        H=mask.shape[0], emit_rows=r["emit_rows"], unions=r["unions"],
                        recycled=r["recycled_allocs"], mal=(inj == vlio.INJ_MID_SOF)))
    return out


def run_chunk(args):
    k, frames, seed, gap, bp = args
    fin = os.path.join(ROOT, "build", "volume_rc", f"in_{k}.bin")
    fout = os.path.join(ROOT, "build", "volume_rc", f"out_{k}.bin")
    vlio.write_frames(fin, frames)
    t0 = time.time()
    p = subprocess.run([HARNESS, "--file", fin, "--out", fout, "--seed", str(seed), "--gap", str(gap),
                        "--bp", str(bp), "--quiet"], capture_output=True, text=True, timeout=7200)
    t_rtl = time.time() - t0
    # an unreadable / truncated result file is NOT an empty result: it is reported (read_err) and fails the run
    read_err = None
    res = []
    if not os.path.exists(fout):
        read_err = "result file missing"
    else:
        try:
            res = vlio.read_results_rc(fout)
        except Exception as ex:  # struct.error (truncated header), ValueError (truncated blob array), bad magic
            read_err = f"result file unreadable: {type(ex).__name__}: {ex}"[:300]
    exp = expected_chunk(frames)
    return k, p.returncode, p.stdout[-2000:] + p.stderr[-2000:], res, exp, t_rtl, read_err


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--quick", action="store_true")
    a = ap.parse_args()
    os.makedirs(os.path.join(ROOT, "build", "volume_rc"), exist_ok=True)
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
        jobs.append((k, c, 2000 + k, gap, bp))
    with Pool(4) as pool:
        outs = pool.map(run_chunk, jobs)
    stats = dict(frames=0, markers=0, blobs=0, mism_opencv=0, mism_model=0, stall_mismatch=0, stall_compared=0,
                 sva_or_harness_fail=0, malformed_ok=0, malformed=0, overflow_frames=0, max_peak_live=0,
                 max_peak_over_bound=0.0, max_blobs_frame=0, recycled_allocs=0, early_records=0, by_tag={},
                 # frames left uncompared on purpose (aborted attempt of a malformed frame: no record set to compare),
                 # frames that could NOT be compared (marker count != 1, results unreadable) and markers without a
                 # frame; the run fails unless uncompared == unexpected_markers == result_read_errors == 0 and
                 # stall_compared == frames - malformed_uncompared
                 malformed_uncompared=0, uncompared=0, unexpected_markers=0, result_read_errors=0,
                 many_blob={}, seeds=[j[2] for j in jobs])
    rows, fails = [], []
    assert len(outs) == len(jobs)
    for (k, rc, log, res, exp, t_rtl, read_err), (_, frames_k, seed, gap, bp) in zip(outs, jobs):
        if rc != 0:
            stats["sva_or_harness_fail"] += 1
            fails.append(f"chunk {k} rc={rc}: {log[-600:]}")
        if read_err:
            stats["result_read_errors"] += 1
            fails.append(f"chunk {k}: {read_err}")
        assert len(exp) == len(frames_k)
        byidx = {}
        for r in res:
            byidx.setdefault(r["idx"], []).append(r)
        extra = sum(len(v) for i, v in byidx.items() if not 0 <= i < len(frames_k))
        if extra:
            stats["unexpected_markers"] += extra
            fails.append(f"chunk {k}: {extra} markers with a frame index outside 0..{len(frames_k) - 1}")
        for i, (f, e) in enumerate(zip(frames_k, exp)):
            stats["frames"] += 1
            tag = f["tag"]
            bt = stats["by_tag"].setdefault(tag, dict(frames=0, blobs=0, bad=0))
            bt["frames"] += 1
            rr = byidx.get(i, [])
            stats["markers"] += len(rr)
            inj = f.get("inj", 0)
            if inj not in (0, vlio.INJ_STRAY):
                # aborted attempt: marker with framing_err; records before the abort are genuine blobs
                stats["malformed"] += 1
                ok = len(rr) >= 1 and rr[0]["framing_err"] == 1
                if ok and rr[0]["blobs"]:
                    full = M.binarize(np.asarray(f["img"]), 127, 0, 1)
                    ref = M.opencv_blobs(full, 0)
                    ok = all(b in ref for b in rr[0]["blobs"])
                if inj == vlio.INJ_MID_SOF:
                    ok = ok and len(rr) == 2
                    rr = rr[1:]
                stats["malformed_ok"] += int(ok)
                if not ok:
                    bt["bad"] += 1; fails.append(f"malformed chunk {k} frame {i}: {[x['framing_err'] for x in rr]}")
                if inj != vlio.INJ_MID_SOF:
                    stats["malformed_uncompared"] += 1
                    continue
            if len(rr) != 1:
                stats["uncompared"] += 1
                bt["bad"] += 1; fails.append(f"chunk {k} frame {i} {tag}: {len(rr)} markers"); continue
            r = rr[0]
            if inj == vlio.INJ_STRAY:
                stats["malformed"] += 1
                ok_st = (r["reg_status"] & 1) == 1
                stats["malformed_ok"] += int(ok_st)
                if not ok_st:
                    fails.append(f"stray beats did not set STATUS.framing chunk {k} frame {i}")
            got = [tuple(b) for b in r["blobs"]]
            bt["blobs"] += len(got); stats["blobs"] += len(got)
            nb = len(e["blobs"])
            ok_model = (got == [tuple(b) for b in e["blobs"]] and r["labels_used"] == e["peak"]
                        and r["overflow"] == e["overflow"] == 0 and r["framing_err"] == 0
                        and r["blob_count"] == min(nb, 0xFFFF) and r["reg_blob_count"] == nb
                        and r["reg_allocs"] == e["allocs"] and r["reg_labels_used"] == e["peak"])
            ok_cv = M.multiset_equal(got, e["cv"])
            stats["stall_compared"] += 1
            ok_stall = r["reg_stall_cycles"] == e["stall"]
            stats["max_peak_live"] = max(stats["max_peak_live"], r["labels_used"])
            stats["max_peak_over_bound"] = max(stats["max_peak_over_bound"], r["labels_used"] / R.live_bound(e["W"]))
            stats["max_blobs_frame"] = max(stats["max_blobs_frame"], len(got))
            stats["recycled_allocs"] += e["recycled"]
            stats["early_records"] += r["early"]
            rows.append((k, i, tag, e["W"], e["H"], e["fg"], len(got), e["peak"], R.live_bound(e["W"]), e["allocs"],
                         e["stall"], r["reg_stall_cycles"], int(ok_stall)))
            if tag.startswith(("lattice_", "salt_1024", "bound_witness", "after_lattice")):
                stats["many_blob"][tag] = dict(blobs=len(got), marker_blob_count=r["blob_count"],
                                               reg_blob_count=r["reg_blob_count"], peak_live=r["labels_used"],
                                               bound=R.live_bound(e["W"]), allocs=r["reg_allocs"],
                                               overflow=r["overflow"], ok=bool(ok_model and ok_cv and ok_stall))
            if not ok_model:
                stats["mism_model"] += 1; bt["bad"] += 1; fails.append(f"model mismatch chunk {k} frame {i} {tag}")
            if not ok_cv:
                stats["mism_opencv"] += 1; bt["bad"] += 1; fails.append(f"opencv mismatch chunk {k} frame {i} {tag}")
            if not ok_stall:
                stats["stall_mismatch"] += 1
                fails.append(f"stall mismatch chunk {k} frame {i} {tag}: rtl {r['reg_stall_cycles']} model {e['stall']}")
            if r["overflow"]:
                stats["overflow_frames"] += 1
    wit = stats["many_blob"].get("bound_witness_1024", {})
    stats["bound_witness_reached"] = bool(wit and wit["peak_live"] == wit["bound"] == 768)
    stats["stall_compared_expected"] = stats["frames"] - stats["malformed_uncompared"]
    stats["all_frames_compared"] = (stats["uncompared"] == 0 and stats["result_read_errors"] == 0
                                    and stats["unexpected_markers"] == 0
                                    and stats["stall_compared"] == stats["stall_compared_expected"])
    stats["seconds"] = round(time.time() - t0, 1)
    stats["fails"] = fails[:50]
    with open(os.path.join(ROOT, "reports", "stall_model_vs_rtl_rc.csv"), "w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["chunk", "frame", "tag", "w", "h", "fg_pixels", "blobs", "peak_live", "bound", "allocs",
                    "stall_model", "stall_rtl", "equal"])
        w.writerows(rows)
    json.dump(stats, open(os.path.join(ROOT, "reports", "volume_rc.json"), "w"), indent=2)
    with open(os.path.join(ROOT, "reports", "volume_rc.md"), "w") as fh:
        fh.write("# Volume regression, label-recycling top (ccl_top_rc, MAX_W=1024, MAX_LABELS=1024, SVA on, "
                 "random TVALID/TREADY)\n\n| set | frames | blobs | mismatching frames |\n|---|---|---|---|\n")
        for t, v in sorted(stats["by_tag"].items()):
            fh.write(f"| {t} | {v['frames']} | {v['blobs']} | {v['bad']} |\n")
        fh.write("\n## Many-blob frames\n\n| frame | blobs | marker blob_count (16 bit, saturating) | BLOB_COUNT reg | "
                 "peak live | bound | ALLOCS | overflow | ok |\n|---|---|---|---|---|---|---|---|---|\n")
        for t, v in stats["many_blob"].items():
            fh.write(f"| {t} | {v['blobs']} | {v['marker_blob_count']} | {v['reg_blob_count']} | {v['peak_live']} | "
                     f"{v['bound']} | {v['allocs']} | {v['overflow']} | {v['ok']} |\n")
        fh.write(f"\nTotal frames {stats['frames']}, markers {stats['markers']}, blobs {stats['blobs']}; mismatches vs "
                 f"OpenCV {stats['mism_opencv']}, vs model (order, peak, allocs, counts) {stats['mism_model']}; "
                 f"STALL_CYCLES mismatches {stats['stall_mismatch']} of {stats['stall_compared']} frames (expected "
                 f"{stats['stall_compared_expected']} = all frames minus {stats['malformed_uncompared']} aborted malformed "
                 f"frames); uncompared frames {stats['uncompared']}, unreadable result files {stats['result_read_errors']}, "
                 f"unexpected markers {stats['unexpected_markers']}; overflow frames "
                 f"{stats['overflow_frames']}; SVA/harness failures {stats['sva_or_harness_fail']}; malformed ok "
                 f"{stats['malformed_ok']}/{stats['malformed']}; max peak live {stats['max_peak_live']} "
                 f"(max peak/bound {stats['max_peak_over_bound']:.3f}); recycled allocations {stats['recycled_allocs']}; "
                 f"records streamed before the frame's last pixel {stats['early_records']}. Seeds {stats['seeds']}. "
                 f"Runtime {stats['seconds']} s.\n")
    print(json.dumps({k: v for k, v in stats.items() if k not in ("by_tag",)}, indent=1))
    bad = (stats["mism_opencv"] or stats["mism_model"] or stats["stall_mismatch"] or stats["sva_or_harness_fail"]
           or stats["overflow_frames"] or stats["malformed_ok"] != stats["malformed"]
           or not stats["bound_witness_reached"] or not stats["all_frames_compared"])
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
