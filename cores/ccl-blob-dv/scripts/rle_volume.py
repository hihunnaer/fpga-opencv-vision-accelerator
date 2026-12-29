"""Volume regression and throughput measurement of the 2 px/clk run-length build (rle_top, MAX_W=1024,
MAX_LABELS=4096, run FIFO 512, SVA bound: build/vl_rle_sva), docs/spec_rle.md.

Frames: the v1 volume set (scripts/volume.py build_frames: 10,000 64x64, 200 640x480, scikit-image, PCB masks,
MIN_AREA, overflow lattice + next frame, 4,095 / 4,096 capacity, deep chains, malformed) with MORPH_EN forced to 0
(no morphology at 2 px/clk), plus 300 odd-width frames and 20 frames whose run count is exactly at / over capacity.

Pass 1 (functional, random TVALID gaps and TREADY back-pressure per chunk): every frame vs OpenCV (independent
cv2.threshold front end) and vs golden/rle_model.py (exact record order, labels_used, overflow, STALL_CYCLES =
labeller work cycles); malformed frames -> exactly the framing marker without records, then recovery.
Pass 2 (throughput, TVALID always 1, TREADY always 1): every well-formed frame again; input stall cycles and the
accept span compared with the pipeline cycle model (rle_model.pipeline_cycles) on every frame; stall statistics.
No frame may be left uncompared: unreadable result files, missing / extra markers and harness failures fail the run.
Writes reports/rle/volume.json, reports/rle/volume.md, reports/rle/throughput.csv.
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
from golden import rle_model as R  # noqa: E402
from golden import stimgen as G  # noqa: E402
import vlio  # noqa: E402
import vlio_rle  # noqa: E402
from volume import build_frames as v1_frames  # noqa: E402

HARNESS = os.path.join(ROOT, "build", "vl_rle_sva", "harness")
OUT = os.path.join(ROOT, "build", "rle_volume")


def build_frames(quick=False):
    frames = []
    for f in v1_frames(quick):
        f = dict(f)
        f["morph_en"] = 0
        frames.append(f)
    rng = np.random.default_rng(4242)
    names = list(G.SHAPES)
    for i in range(30 if quick else 300):
        h = int(rng.integers(1, 120))
        w = 2 * int(rng.integers(0, 300)) + 1
        m = G.shape(names[i % len(names)], h, w, 61000 + i) if i % 2 else G.random_density(h, w, float(rng.uniform(0.05, 0.95)), 61000 + i)
        frames.append(dict(img=m, mask_mode=1, tag="odd_width", min_area=int(i % 4 == 1)))
    # run-label capacity: 4,095 isolated runs (fits) / 4,096 (overflow), with runs longer than one pixel
    for L in (1, 2, 3):
        pitch = L + 1
        per_row = 1024 // pitch
        rows = -(-4096 // per_row)
        m = np.zeros((2 * rows, 1024), np.uint8)
        n = 0
        for r in range(rows):
            for c in range(per_row):
                if n < 4096:
                    m[2 * r, c * pitch:c * pitch + L] = 1
                    n += 1
        m95 = m.copy()
        (xs,) = np.nonzero(m95[2 * (rows - 1)])
        m95[2 * (rows - 1), xs[-L:]] = 0
        frames.append(dict(img=m95, mask_mode=1, tag=f"runcap_4095_L{L}"))
        frames.append(dict(img=m, mask_mode=1, tag=f"runcap_4096_L{L}_overflow"))
        frames.append(dict(img=G.random_rects(40, 1023, 7 + L, n=30), mask_mode=1, tag="after_runcap"))
    return frames


def expected(fr):
    img = np.asarray(fr["img"])
    mask = M.binarize(img, fr.get("thresh", 127), fr.get("polarity", 0), fr.get("mask_mode", 0))
    r = R.rle_label(mask, max_labels=4096, min_area=fr.get("min_area", 0))
    cv = None
    if not r["overflow"]:
        import cv2
        if fr.get("mask_mode", 0):
            cvm = (img & 1).astype(np.uint8)
        else:
            typ = cv2.THRESH_BINARY_INV if fr.get("polarity", 0) else cv2.THRESH_BINARY
            _, cvm = cv2.threshold(img, int(fr.get("thresh", 127)), 1, typ)
        assert np.array_equal(cvm, mask), "model front end != cv2 front end"
        cv = M.opencv_blobs(cvm, fr.get("min_area", 0))
    return dict(mask=mask, res=r, blobs=r["blobs"], labels_used=min(r["labels_used"], 4095), overflow=int(r["overflow"]),
                stall=r["stall_cycles"], cv=cv, fg=int(mask.sum()))


def run_harness(tag, frames, seed, gap, bp):
    fin = os.path.join(OUT, f"in_{tag}.bin")
    fout = os.path.join(OUT, f"out_{tag}.bin")
    if os.path.exists(fout):
        open(fout, "wb").close()          # never read a previous run's results
    vlio.write_frames(fin, frames)
    p = subprocess.run([HARNESS, "--file", fin, "--out", fout, "--seed", str(seed), "--gap", str(gap),
                        "--bp", str(bp), "--quiet"], capture_output=True, text=True, timeout=7000)
    err = None
    try:
        res = vlio_rle.read_results_rle(fout)
    except (ValueError, OSError) as e:
        res, err = [], str(e)
    return p.returncode, p.stdout[-1500:] + p.stderr[-1500:], res, err


def functional_chunk(args):
    k, frames, seed, gap, bp = args
    rc, log, res, err = run_harness(f"f{k}", frames, seed, gap, bp)
    exp = [expected(f) if f.get("inj", 0) in (0, vlio.INJ_STRAY) else None for f in frames]
    for e in exp:
        if e is not None:
            e.pop("mask"); e.pop("res")
    return k, rc, log, res, err, exp


def throughput_chunk(args):
    k, frames = args
    rc, log, res, err = run_harness(f"t{k}", frames, 1, 0.0, 0.0)
    rows = []
    for i, f in enumerate(frames):
        e = expected(f)
        c = R.pipeline_cycles(e["mask"], res=e["res"])
        rows.append(dict(i=i, tag=f["tag"], w=f["img"].shape[1], h=f["img"].shape[0], beats=c["beats"],
                         model_stall=c["in_stall"], model_span=c["span"], label_cycles=c["label_cycles"],
                         entries=e["res"]["entries"], overflow=e["overflow"]))
    return k, rc, log, res, err, rows


def chunked(frames, limit=1_500_000):
    chunks, cur, px = [], [], 0
    for f in frames:
        cur.append(f)
        px += f["img"].size
        if px > limit:
            chunks.append(cur)
            cur, px = [], 0
    if cur:
        chunks.append(cur)
    return chunks


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--quick", action="store_true")
    ap.add_argument("--procs", type=int, default=4)
    a = ap.parse_args()
    if not os.path.exists(HARNESS):
        sys.exit(f"{HARNESS} missing (make rle_builds)")
    os.makedirs(OUT, exist_ok=True)
    t0 = time.time()
    frames = build_frames(a.quick)
    for f in frames:
        f.setdefault("tag", "?")
    st = dict(frames=0, markers=0, blobs=0, mism_opencv=0, mism_model=0, stall_mismatch=0, stall_compared=0,
              harness_fail=0, result_read_errors=0, uncompared=0, extra_markers=0, overflow_frames=0,
              overflow_ok=None, after_overflow_ok=None, runcap_ok=0, runcap=0, malformed=0, malformed_ok=0,
              by_tag={})
    fails = []
    # ---------------- pass 1: functional, random handshakes
    jobs = []
    for k, c in enumerate(chunked(frames)):
        jobs.append((k, c, 2000 + k, [0.0, 0.1, 0.3, 0.5][k % 4], [0.0, 0.3, 0.6, 0.9][(k + 1) % 4]))
    with Pool(a.procs) as pool:
        outs = pool.map(functional_chunk, jobs)
    for (k, rc, log, res, err, exp), (_, fk, seed, gap, bp) in zip(outs, jobs):
        if rc != 0:
            st["harness_fail"] += 1
            fails.append(f"chunk {k} rc={rc}: {log[-500:]}")
        if err:
            st["result_read_errors"] += 1
            fails.append(f"chunk {k} result file: {err}")
        byidx = {}
        for r in res:
            byidx.setdefault(r["idx"], []).append(r)
        extra = set(byidx) - set(range(len(fk)))
        st["extra_markers"] += sum(len(byidx[i]) for i in extra)
        for i, (f, e) in enumerate(zip(fk, exp)):
            st["frames"] += 1
            tag = f["tag"]
            bt = st["by_tag"].setdefault(tag, dict(frames=0, blobs=0, bad=0))
            bt["frames"] += 1
            rr = byidx.get(i, [])
            st["markers"] += len(rr)
            if e is None:
                st["malformed"] += 1
                ok = (len(rr) in (1, 2) and rr[0]["framing_err"] == 1 and rr[0]["nblobs"] == 0
                      and (len(rr) == 1 or f.get("inj") == vlio.INJ_MID_SOF))
                st["malformed_ok"] += int(ok)
                if not ok:
                    bt["bad"] += 1
                    fails.append(f"malformed chunk {k} frame {i}: {len(rr)} markers")
                continue
            if len(rr) != 1:
                st["uncompared"] += 1
                bt["bad"] += 1
                fails.append(f"chunk {k} frame {i} {tag}: {len(rr)} markers")
                continue
            r = rr[0]
            if f.get("inj", 0) == vlio.INJ_STRAY:
                st["malformed"] += 1
                ok_st = (r["reg_status"] & 1) == 1
                st["malformed_ok"] += int(ok_st)
                if not ok_st:
                    fails.append(f"stray beats did not set STATUS.framing chunk {k} frame {i}")
            got = [tuple(b) for b in r["blobs"]]
            bt["blobs"] += len(got)
            st["blobs"] += len(got)
            st["overflow_frames"] += e["overflow"]
            ok_model = (got == [tuple(b) for b in e["blobs"]] and r["labels_used"] == e["labels_used"]
                        and r["overflow"] == e["overflow"] and r["framing_err"] == 0
                        and r["reg_labels_used"] == e["labels_used"] and r["reg_blob_count"] == len(got))
            ok_cv = e["cv"] is None or M.multiset_equal(got, e["cv"])
            st["stall_compared"] += 1
            ok_stall = r["reg_stall_cycles"] == e["stall"]
            if not ok_model:
                st["mism_model"] += 1; bt["bad"] += 1
                fails.append(f"model mismatch chunk {k} frame {i} {tag}")
            if not ok_cv:
                st["mism_opencv"] += 1; bt["bad"] += 1
                fails.append(f"opencv mismatch chunk {k} frame {i} {tag}")
            if not ok_stall:
                st["stall_mismatch"] += 1
                fails.append(f"STALL_CYCLES chunk {k} frame {i} {tag}: rtl {r['reg_stall_cycles']} model {e['stall']}")
            if tag == "overflow_lattice":
                st["overflow_ok"] = bool(r["overflow"] == 1 and r["nblobs"] == 0 and r["labels_used"] == 4095)
            if tag == "after_overflow":
                st["after_overflow_ok"] = bool(ok_model and ok_cv and r["overflow"] == 0)
            if tag.startswith("runcap"):
                st["runcap"] += 1
                want_ovf = tag.endswith("overflow")
                st["runcap_ok"] += int(ok_model and r["overflow"] == int(want_ovf) and r["labels_used"] == 4095)
    # ---------------- pass 2: throughput, back to back, no back-pressure
    good = [f for f in frames if f.get("inj", 0) == 0]
    tjobs = list(enumerate(chunked(good)))
    with Pool(a.procs) as pool:
        touts = pool.map(throughput_chunk, tjobs)
    trows = []
    tp = dict(frames=0, compared=0, stall_model_mismatch=0, span_model_mismatch=0, harness_fail=0, read_errors=0,
              uncompared=0, zero_stall_frames=0, beats=0, accept_cycles=0, in_stall=0, pixels=0, by_tag={})
    for (k, rc, log, res, err, rows) in touts:
        if rc != 0:
            tp["harness_fail"] += 1
            fails.append(f"throughput chunk {k} rc={rc}: {log[-400:]}")
        if err:
            tp["read_errors"] += 1
            fails.append(f"throughput chunk {k} result file: {err}")
        byidx = {}
        for r in res:
            byidx.setdefault(r["idx"], []).append(r)
        for row in rows:
            tp["frames"] += 1
            rr = byidx.get(row["i"], [])
            if len(rr) != 1:
                tp["uncompared"] += 1
                fails.append(f"throughput chunk {k} frame {row['i']}: {len(rr)} markers")
                continue
            r = rr[0]
            tp["compared"] += 1
            row["rtl_stall"], row["rtl_span"] = r["in_stall"], r["accept_span"]
            if r["in_stall"] != row["model_stall"]:
                tp["stall_model_mismatch"] += 1
                fails.append(f"in_stall chunk {k} frame {row['i']} {row['tag']}: rtl {r['in_stall']} model {row['model_stall']}")
            if r["accept_span"] != row["model_span"]:
                tp["span_model_mismatch"] += 1
                fails.append(f"span chunk {k} frame {row['i']}: rtl {r['accept_span']} model {row['model_span']}")
            if r["beats_accepted"] != row["beats"]:
                tp["uncompared"] += 1
                fails.append(f"throughput chunk {k} frame {row['i']}: {r['beats_accepted']} beats accepted, {row['beats']} sent")
            tp["zero_stall_frames"] += int(r["in_stall"] == 0)
            tp["beats"] += row["beats"]
            tp["accept_cycles"] += r["accept_span"] + 1
            tp["in_stall"] += r["in_stall"]
            tp["pixels"] += row["w"] * row["h"]
            bt = tp["by_tag"].setdefault(row["tag"], dict(frames=0, zero_stall=0, pixels=0, cycles=0, max_stall=0))
            bt["frames"] += 1
            bt["zero_stall"] += int(r["in_stall"] == 0)
            bt["pixels"] += row["w"] * row["h"]
            bt["cycles"] += r["accept_span"] + 1
            bt["max_stall"] = max(bt["max_stall"], r["in_stall"])
            trows.append(row)
    tp["px_per_clk_overall"] = round(tp["pixels"] / max(1, tp["accept_cycles"]), 4)
    for bt in tp["by_tag"].values():
        bt["px_per_clk"] = round(bt["pixels"] / max(1, bt["cycles"]), 4)
    st["throughput"] = tp
    st["seconds"] = round(time.time() - t0, 1)
    st["fails"] = fails[:60]
    st["pass"] = bool(
        st["frames"] > 0 and st["mism_opencv"] == 0 and st["mism_model"] == 0 and st["stall_mismatch"] == 0
        and st["harness_fail"] == 0 and st["result_read_errors"] == 0 and st["uncompared"] == 0 and st["extra_markers"] == 0
        and st["overflow_ok"] and st["after_overflow_ok"] and st["malformed_ok"] == st["malformed"]
        and st["runcap"] == 6 and st["runcap_ok"] == 6
        and st["stall_compared"] == st["frames"] - sum(1 for f in frames if f.get("inj", 0) not in (0, vlio.INJ_STRAY))
        and tp["compared"] == tp["frames"] == len(good) and tp["stall_model_mismatch"] == 0 and tp["span_model_mismatch"] == 0
        and tp["harness_fail"] == 0 and tp["read_errors"] == 0 and tp["uncompared"] == 0)
    od = os.path.join(ROOT, "reports", "rle")
    os.makedirs(od, exist_ok=True)
    with open(os.path.join(od, "throughput.csv"), "w", newline="") as fh:
        w = csv.writer(fh)
        keys = ["tag", "w", "h", "beats", "entries", "label_cycles", "model_stall", "rtl_stall", "model_span", "rtl_span"]
        w.writerow(keys)
        for row in trows:
            w.writerow([row.get(k) for k in keys])
    json.dump(st, open(os.path.join(od, "volume.json"), "w"), indent=1)
    with open(os.path.join(od, "volume.md"), "w") as fh:
        fh.write("# RLE 2 px/clk volume regression and throughput (rle_top product build, SVA on)\n\n")
        fh.write(f"Pass: **{'PASS' if st['pass'] else 'FAIL'}**. Runtime {st['seconds']} s.\n\n")
        fh.write("## Pass 1: functional (random TVALID gaps / TREADY back-pressure per chunk)\n\n")
        fh.write(f"{st['frames']} frames, {st['markers']} markers, {st['blobs']} blobs; mismatches vs OpenCV "
                 f"{st['mism_opencv']}, vs model (exact order, labels_used, overflow) {st['mism_model']}; STALL_CYCLES "
                 f"(labeller work cycles) mismatches {st['stall_mismatch']} of {st['stall_compared']} compared; "
                 f"overflow frames {st['overflow_frames']} (lattice ok {st['overflow_ok']}, next frame ok "
                 f"{st['after_overflow_ok']}, run-capacity frames ok {st['runcap_ok']}/{st['runcap']}); malformed ok "
                 f"{st['malformed_ok']}/{st['malformed']}; uncompared {st['uncompared']}, extra markers "
                 f"{st['extra_markers']}, unreadable result files {st['result_read_errors']}, harness failures "
                 f"{st['harness_fail']}.\n\n| set | frames | blobs | bad |\n|---|---|---|---|\n")
        for t, v in sorted(st["by_tag"].items()):
            fh.write(f"| {t} | {v['frames']} | {v['blobs']} | {v['bad']} |\n")
        fh.write("\n## Pass 2: throughput (TVALID = 1, TREADY = 1; every well-formed frame)\n\n")
        fh.write(f"{tp['compared']}/{tp['frames']} frames compared with the cycle model: input stall cycles "
                 f"mismatches {tp['stall_model_mismatch']}, accept-span mismatches {tp['span_model_mismatch']}.\n"
                 f"Frames accepted at 2 px/clk without a single stall cycle: **{tp['zero_stall_frames']} / "
                 f"{tp['compared']}**. Overall {tp['pixels']:,} pixels in {tp['accept_cycles']:,} accept cycles "
                 f"(first to last beat of each frame) = **{tp['px_per_clk_overall']} px/clk**; input stall cycles "
                 f"{tp['in_stall']:,}. (Odd widths carry one padding pixel per row, so their stall-free rate is "
                 f"W/ceil(W/2)/... < 2 px/clk; frame-to-frame gaps for the EOF scan are not included.)\n\n")
        fh.write("| set | frames | stall-free frames | px/clk (accept span) | max stall cycles in a frame |\n|---|---|---|---|---|\n")
        for t, v in sorted(tp["by_tag"].items()):
            fh.write(f"| {t} | {v['frames']} | {v['zero_stall']} | {v['px_per_clk']} | {v['max_stall']} |\n")
        if fails:
            fh.write("\n## Failures (first 60)\n\n```\n" + "\n".join(fails[:60]) + "\n```\n")
    print(json.dumps({k: v for k, v in st.items() if k not in ("by_tag", "throughput", "fails")}))
    print(json.dumps({k: v for k, v in tp.items() if k != "by_tag"}))
    for f_ in fails[:10]:
        print(f_)
    return 0 if st["pass"] else 1


if __name__ == "__main__":
    sys.exit(main())
