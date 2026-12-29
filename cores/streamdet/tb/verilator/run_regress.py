"""Full-system Verilator regression (gates a-e of docs/verification.md).

usage (repo root):  python3 tb/verilator/run_regress.py [-j N] [--F 16,4] [--quick] [--no-build]
                                                        [--sweep] [--report-dir reports]
--sweep: folding-sweep subset (stretch 2, reports/sweep.md): per F the 200-frame bit-exact run,
the zero-stall periodic stream (32 frames) + latency, the zero-stall size sweep incl. 16x16,
one back-pressure seed, one error run, W=16 latency and one SVA run. Use with --report-dir so the
tracked F=16/F=4 reports are not overwritten.
Builds build/verilator/F<F>_{fast,sva}, generates vectors (tb/verilator/make_vectors.py) into
build/vec/, runs the matrix, writes reports/regression.{md,json}, reports/latency.{md,png},
reports/fifo_occupancy.md. Exit status != 0 if any run fails or any gate condition is violated.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tb" / "verilator"))
sys.path.insert(0, str(ROOT / "python"))
import make_vectors  # noqa: E402
from streamdet import golden  # noqa: E402

VEC = ROOT / "build" / "vec"
RUN = ROOT / "build" / "regress"
REP = ROOT / "reports"


def sh(cmd, **kw):
    return subprocess.run(cmd, cwd=ROOT, **kw)


# ----------------------------------------------------------------------------- matrix
SWEEP_RUNS = ("real200", "stream128", "sizes_periodic", "bp_s1", "errors_rand", "lat16", "sva_fuzz")


def matrix(Fs, quick, sweep=False):
    """(gate, name, F, variant, vector, harness args, extra gate checks)"""
    if sweep:
        return [r for r in matrix(Fs, quick=True) if r[1] in SWEEP_RUNS]
    runs = []
    bp_modes = [  # seed, in-mode args, out-mode args
        (1, ["--in", "random", "--in-p", "0.3"], ["--out", "random", "--out-p", "0.5"]),
        (2, ["--in", "random", "--in-p", "0.9"], ["--out", "burst", "--out-p", "0.8", "--burst-p", "0.001",
                                                  "--burst-min", "100", "--burst-max", "5000"]),
        (3, ["--in", "always"], ["--out", "burst", "--out-p", "0.5", "--burst-p", "0.00002",
                                 "--burst-min", "20000", "--burst-max", "300000"]),
        (4, ["--in", "random", "--in-p", "0.6"], ["--out", "random", "--out-p", "0.1"]),
        (5, ["--in", "random", "--in-p", "0.05"], ["--out", "burst", "--out-p", "0.95", "--burst-p", "0.00001",
                                                  "--burst-min", "50000", "--burst-max", "500000"]),
        (6, ["--in", "always"], ["--out", "random", "--out-p", "0.02"]),
    ]
    for F in Fs:
        runs.append(("a", "real200", F, "fast", "real200", ["--in", "always", "--out", "one"], {}))
        runs.append(("a", "lowthr", F, "fast", "lowthr", ["--in", "always", "--out", "random", "--out-p", "0.9"], {}))
        for s, im, om in (bp_modes[:2] if quick else bp_modes):
            runs.append(("b", f"bp_s{s}", F, "fast", f"bp_s{s}", im + om + ["--seed", str(s)], {}))
        runs.append(("c", "sizes_rand", F, "fast", "sizes", ["--in", "random", "--in-p", "0.7", "--out", "random",
                                                             "--out-p", "0.7", "--seed", "11"], {}))
        runs.append(("c", "errors_rand", F, "fast", "errors", ["--in", "random", "--in-p", "0.6", "--out", "random",
                                                               "--out-p", "0.6", "--seed", "12"], {}))
        runs.append(("c", "errors_always", F, "fast", "errors", ["--in", "always", "--out", "one", "--seed", "13"], {}))
        runs.append(("d", "stream128", F, "fast", "stream", ["--in", "periodic", "--out", "one", "--log"],
                     {"zero_stall": True}))
        runs.append(("d", "sizes_periodic", F, "fast", "sizes", ["--in", "periodic", "--out", "one"],
                     {"zero_stall": True}))
        runs.append(("e", "sva_errors", F, "sva", "errors", ["--in", "random", "--in-p", "0.8", "--out", "random",
                                                            "--out-p", "0.5", "--seed", "21"], {}))
        runs.append(("e", "sva_bp", F, "sva", "bp_s3", ["--in", "always", "--out", "burst", "--out-p", "0.5",
                                                        "--burst-p", "0.00002", "--burst-min", "20000",
                                                        "--burst-max", "300000", "--seed", "22"], {}))
        # review round 1 scenarios (finding 6) + CSR safety (3) + tall frames (1) + latency (4)
        runs.append(("c", "oddw_rand", F, "fast", "oddw", ["--in", "random", "--in-p", "0.7", "--out", "random",
                                                           "--out-p", "0.6", "--seed", "31"], {}))
        runs.append(("d", "oddw_periodic", F, "fast", "oddw_real", ["--in", "periodic", "--out", "one"],
                     {"zero_stall": True}))
        runs.append(("d", "tall_periodic", F, "fast", "tall", ["--in", "periodic", "--out", "one"],
                     {"zero_stall": True}))
        for k in ((1, 2) if quick else (1, 2, 3)):
            runs.append(("c", f"fuzz_s{k}", F, "fast", f"fuzz_s{k}",
                         (["--in", "always", "--out", "one"] if k == 2 else
                          ["--in", "random", "--in-p", "0.7", "--out", "random", "--out-p", "0.6"]) +
                         ["--seed", str(40 + k)], {}))
        runs.append(("c", "wrap_always", F, "fast", "wrap", ["--in", "always", "--out", "one"], {}))
        if not quick:
            runs.append(("c", "wrap_rand", F, "fast", "wrap", ["--in", "always", "--out", "random", "--out-p", "0.3",
                                                               "--seed", "45"], {}))
        runs.append(("c", "reset_mid", F, "fast", "reset", ["--in", "random", "--in-p", "0.7", "--out", "random",
                                                            "--out-p", "0.6", "--seed", "46"], {}))
        runs.append(("c", "csr_safety", F, "fast", "csr", ["--in", "random", "--in-p", "0.7", "--out", "random",
                                                           "--out-p", "0.6", "--seed", "47"], {}))
        # review round 2: start-of-frame CSR race at fixed clock offsets (N1), reset with TVALID held (N2)
        runs.append(("c", "csr_race", F, "fast", "csrrace", ["--in", "periodic", "--out", "one", "--seed", "49"], {}))
        runs.append(("c", "reset_hold", F, "fast", "rsthold", ["--in", "always", "--out", "random", "--out-p", "0.6",
                                                              "--seed", "50"], {}))
        runs.append(("c", "thresh_eq", F, "fast", "threq", ["--in", "always", "--out", "one"], {}))
        runs.append(("e", "sva_fuzz", F, "sva", "fuzz_s1", ["--in", "random", "--in-p", "0.8", "--out", "random",
                                                            "--out-p", "0.5", "--seed", "48"], {}))
        for lw in (16, 24):
            runs.append(("d", f"lat{lw}", F, "fast", f"lat{lw}", ["--in", "periodic", "--out", "one", "--log"],
                         {"zero_stall": True}))
    return runs


def vectors_needed(runs):
    return sorted({r[4] for r in runs})


def vector_args(name):
    if name.startswith("bp_s"):
        return ["bp", "--seed", name[4:]]
    if name.startswith("fuzz_s"):
        return ["fuzz", "--seed", name[6:]]
    return [name]


STIM_FILES = ("hwtest200", "scenes_16x16", "scenes_128x64")   # the data files make_vectors.load_imgs reads
_DEP_HASH = []


def cache_key(name):
    """Hash of everything a vector set depends on (review round 1, finding 5): the generator and
    the golden model sources (all of python/streamdet), the model (npz + json: weights and
    THRESH), the stimulus data files and the generator arguments (test, seed). Any change ->
    the vectors are regenerated."""
    if not _DEP_HASH:
        h = hashlib.sha256()
        deps = [ROOT / "tb/verilator/make_vectors.py", ROOT / "model/streamdet_int.npz",
                ROOT / "model/streamdet_int.json", *sorted((ROOT / "python/streamdet").glob("*.py")),
                *(ROOT / "build/data" / f"{n}.npz" for n in STIM_FILES)]
        for f in deps:
            h.update(str(f.relative_to(ROOT)).encode())
            h.update(f.read_bytes())
        _DEP_HASH.append(h.hexdigest())
    return hashlib.sha256((_DEP_HASH[0] + json.dumps(vector_args(name))).encode()).hexdigest()


def gen_vector(name):
    out = VEC / name
    key = cache_key(name)
    try:
        meta = json.loads((out / "meta.json").read_text())
        if meta.get("cache_key") == key and all((out / f).exists() for f in
                                                ("beats.bin", "exp_out.bin", "exp_head.bin", "script.txt")):
            return meta
    except Exception:
        pass
    a = vector_args(name)
    args = [a[0], str(out), *a[1:]]
    t = time.time()
    r = sh([sys.executable, "tb/verilator/make_vectors.py", *args], capture_output=True, text=True)
    if r.returncode:
        raise RuntimeError(r.stderr)
    print(f"  vectors {name}: {r.stdout.strip()} ({time.time() - t:.0f} s)", flush=True)
    meta = json.loads((out / "meta.json").read_text())
    meta["cache_key"] = key
    (out / "meta.json").write_text(json.dumps(meta, indent=1))
    return meta


def run_one(r):
    gate, name, F, variant, vec, args, chk = r
    d = RUN / f"F{F}_{name}"
    d.mkdir(parents=True, exist_ok=True)
    seed = args[args.index("--seed") + 1] if "--seed" in args else "1"
    cmd = [str(ROOT / f"build/verilator/F{F}_{variant}/Vstreamdet_top"), "--dir", str(VEC / vec), "--F", str(F),
           "--report", str(d / "report.json"), "--logdir", str(d), *args,
           f"+verilator+seed+{int(seed) + 100 * F}", "+verilator+rand+reset+2"]
    t = time.time()
    p = sh(cmd, capture_output=True, text=True)
    wall = time.time() - t
    (d / "stdout.log").write_text(p.stdout + "\n--- stderr ---\n" + p.stderr)
    try:
        rep = json.loads((d / "report.json").read_text())
    except Exception:
        rep = dict(pass_=False, reason="no report (crash?)", cycles=0)
        rep["pass"] = False
    rep["rc"] = p.returncode
    rep["wall_s"] = round(wall, 1)
    rep["cycles_per_s"] = round(rep.get("cycles", 0) / max(wall, 1e-9))
    problems = []
    if p.returncode != 0 or not rep.get("pass"):
        problems.append(rep.get("reason") or f"rc={p.returncode}")
    if "%Error" in p.stderr or "Assertion failed" in p.stderr:
        problems.append("assertion / %Error in simulator output")
    if chk.get("zero_stall") and (rep.get("in_stall_cycles", 1) != 0 or rep.get("in_stall_csr", 1) != 0):
        problems.append(f"input stalled: harness {rep.get('in_stall_cycles')} / CSR {rep.get('in_stall_csr')}")
    rep["problems"] = problems
    rep["ok"] = not problems
    status = "PASS" if rep["ok"] else "FAIL " + "; ".join(problems)
    print(f"  [{gate}] F={F:<2} {name:<15} {status}  cycles={rep.get('cycles')} "
          f"out={rep.get('out_beats')} head={rep.get('head_cells')} wall={wall:.0f}s", flush=True)
    return dict(gate=gate, name=name, F=F, variant=variant, vector=vec, args=" ".join(args), **rep)


# ----------------------------------------------------------------------------- latency
def latency(F, meta, run="stream128", vec="stream"):
    d = RUN / f"F{F}_{run}"
    ol = np.fromfile(d / "out_log.bin", np.uint64).reshape(-1, 2)
    eol = np.fromfile(d / "acc_eol.bin", np.uint64)
    exp = np.fromfile(VEC / vec / "exp_out.bin", np.uint64).reshape(-1, 2)
    assert len(meta["phases"]) == 1
    W, H = meta["phases"][0]["W"], meta["phases"][0]["H"]
    total = W * H * meta["frames"]
    rows = []
    for (cyc, nacc), b in zip(ol, golden.decode_beats(exp[:, 0])):   # dets carry the next footer's frame_id
        if b["type"] != "det":
            continue
        f, cy = b["frame_id"], b["cell_y"]
        g_last = f * H + 8 * cy + 7          # global index of the cell's last input row
        g_ctr = f * H + 8 * cy + 4
        t_lines = (int(cyc) - int(eol[g_last])) / (W * F)
        if nacc < total:
            row_now = int(nacc) // W          # row of the beat being accepted at emission
            l_rows = row_now - g_last
        else:
            l_rows = None
        rows.append(dict(frame=f, cell_y=cy, cell_x=b["cell_x"], lines=l_rows, lines_time=t_lines,
                         lines_time_ctr=(int(cyc) - int(eol[g_ctr])) / (W * F),
                         lines_ctr=None if l_rows is None else row_now - g_ctr,
                         cycles=int(cyc) - int(eol[g_last])))
    return rows


def write_latency(lat, regs, lat_small=None):
    REP.mkdir(exist_ok=True)
    md = ["# Detection latency (gate d)", "",
          "Measured in the Verilator full-system run `stream128` (32 real test frames 128x128 back-to-back,",
          "input offered exactly 1 pixel every F clocks, `m_axis_tready = 1`, trained model, THRESH from",
          "`model/streamdet_int.json`).", "",
          "* **lines** = index of the input row being accepted when the detection beat leaves `m_axis`",
          "  minus the cell's last input row `8*cell_y+7` (global row count across back-to-back frames).",
          "  Detections of the last frame are emitted after the input has ended; for those only the",
          "  time-based value is defined.",
          "* **lines (time)** = (emission clock - acceptance clock of the EOL beat of row `8*cell_y+7`) / (W*F).",
          "* **vs centre row** (informational, review round 2 N10): the same two measures taken from the",
          "  cell's centre row `8*cell_y+4` instead of its last row (= +3 lines; from the upper centre row",
          "  `8*cell_y+3` it would be +4). The requirement does not name the reference row; the gate uses",
          "  the last input row of the cell (the earliest point at which the cell's pixels are all known),",
          "  the centre-row columns show how much margin a stricter reading leaves.", "",
          "| F | detections | lines min / mean / max | lines (time) min / mean / max | vs centre row max (rows / time) | cycles max | gate (< 40 lines) |",
          "|---|---|---|---|---|---|---|"]
    ok = True
    for F, rows in lat.items():
        lr = [r["lines"] for r in rows if r["lines"] is not None]
        lt = [r["lines_time"] for r in rows]
        lc = [r["lines_ctr"] for r in rows if r["lines_ctr"] is not None]
        mx = max(max(lr, default=0), max(lt, default=0))
        g = mx < 40
        ok &= g and len(rows) > 0
        md.append(f"| {F} | {len(rows)} | {min(lr)} / {np.mean(lr):.2f} / {max(lr)} | {min(lt):.2f} / {np.mean(lt):.2f} / "
                  f"{max(lt):.2f} | {max(lc)} / {max(r['lines_time_ctr'] for r in rows):.2f} | "
                  f"{max(r['cycles'] for r in rows)} | {'PASS' if g else 'FAIL'} |")
    if lat_small:
        md += ["", "## Small widths (informational, not part of the gate)", "",
               "The requirement \"< 40 lines\" is specified and gated at 128x128 (table above). Latency in",
               "*input lines* grows as W shrinks: L4/L5 need 64*F clocks per grid pixel whatever W is,",
               "which is 64F/(W*F) = 64/W lines per grid pixel (4 lines at W=16, 0.5 at W=128). Measured",
               "here with the same method, runs `lat16` (16x256) and `lat24` (24x256, not a power of two),",
               "3 random frames each, input exactly 1 px / F clocks, tready = 1, THRESH = -32768 (every",
               "local maximum is a detection, so every grid row is sampled). Margin = 40 - max, in lines",
               "and in clocks (1 line = W*F clocks).", "",
               "| W x H | F | detections | lines (time) min / mean / max | margin to 40 lines | margin [clocks] | < 40 | vs centre row max | < 40 from centre row |",
               "|---|---|---|---|---|---|---|---|---|"]
        for (lw, F), (rows, W, H) in sorted(lat_small.items()):
            lt = [r["lines_time"] for r in rows]
            mx = max(lt)
            mc = max(r["lines_time_ctr"] for r in rows)
            md.append(f"| {W} x {H} | {F} | {len(rows)} | {min(lt):.2f} / {np.mean(lt):.2f} / {mx:.2f} | "
                      f"{40 - mx:.2f} | {(40 - mx) * W * F:.0f} | {'yes' if mx < 40 else '**no**'} | "
                      f"{mc:.2f} | {'yes' if mc < 40 else '**no**'} |")
        md += ["", "At W = 16, F = 4 the margin is only a few clocks (table): a few more pipeline clocks anywhere",
               "between the input and m_axis would cross 40 lines there. This is reported, not gated: the",
               "requirement is stated for 128x128. Measured from the cell centre row (column \"vs centre row\"),",
               ("these configurations exceed 40 lines: " + ", ".join(
                   f"{W}x{H} F={F} ({max(r['lines_time_ctr'] for r in rows):.2f})"
                   for (lw, F), (rows, W, H) in sorted(lat_small.items())
                   if max(r["lines_time_ctr"] for r in rows) >= 40) + "; at such narrow frames the requirement"
                " holds only with the last-row reference."
                if any(max(r["lines_time_ctr"] for r in rows) >= 40 for rows, _, _ in lat_small.values())
                else "every configuration stays below 40 lines."),
               "The input register slice added in review round 1 (finding 8) costs 1 clock of latency."]
    md += ["", "Latency by cell row (time-based lines, mean over detections, 128x128):", "",
           "| cell_y | " + " | ".join(f"F={F}" for F in lat) + " |", "|---|" + "---|" * len(lat)]
    for cy in range(16):
        cells = []
        for F, rows in lat.items():
            v = [r["lines_time"] for r in rows if r["cell_y"] == cy]
            cells.append(f"{np.mean(v):.2f} (n={len(v)})" if v else "-")
        md.append(f"| {cy} | " + " | ".join(cells) + " |")
    md += ["", "Data-dependency floor: the peak unit decides cell row r only when head row r+1 is known",
           "(3x3 NMS). Head row r+1 = L4 output row r+1 needs L4 input (pool3) row r+2 -> L3 output rows",
           "<= 2r+5 -> L3 input (pool2) row 2r+6 -> L2 output <= 4r+13 -> L2 input (pool1) row 4r+14 ->",
           "L1 output <= 8r+29 -> input row 8r+30, i.e. **23 lines** after the cell's last row 8r+7. The",
           "measured 25-32 lines add each conv's compute lag (a conv at 100 % utilisation finishes an output",
           "pixel ~one of its own pixel times after its last input arrives) and the peak/formatter pipeline.",
           "The bottom grid row is flushed at frame end without waiting for the next frame.", "", "![latency](latency.png)", ""]
    (REP / "latency.md").write_text("\n".join(md))
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        fig, ax = plt.subplots(1, 2, figsize=(10, 3.6))
        cols = {16: "#2a6fdb", 4: "#d9822b"}
        for F, rows in lat.items():
            lt = [r["lines_time"] for r in rows]
            ax[0].hist(lt, bins=np.arange(0, 40.5, 0.5), alpha=0.6, label=f"F={F}", color=cols.get(F))
            ax[1].scatter([r["cell_y"] for r in rows], lt, s=10, alpha=0.6, label=f"F={F}", color=cols.get(F))
        for a in ax:
            a.axhline if False else None
        ax[0].axvline(40, color="#b00", ls="--", lw=1, label="gate 40")
        ax[0].set_xlabel("latency [input lines]"); ax[0].set_ylabel("detections"); ax[0].legend(frameon=False)
        ax[1].axhline(40, color="#b00", ls="--", lw=1)
        ax[1].set_xlabel("cell row (cell_y)"); ax[1].set_ylabel("latency [input lines]"); ax[1].set_ylim(0, 42)
        ax[1].legend(frameon=False)
        for a in ax:
            a.spines[["top", "right"]].set_visible(False)
        fig.suptitle("streamdet detection latency, 128x128, 1 px / F clk, tready=1", fontsize=10)
        fig.tight_layout()
        fig.savefig(REP / "latency.png", dpi=120)
    except Exception as e:  # plotting is a nicety
        print("latency plot failed:", e)
    return ok


def write_fifo(results, Fs):
    md = ["# Inter-layer FIFO occupancy vs analytic depth (gate d)", "",
          "Maximum `sd_fifo.level` per inter-layer FIFO (Verilator public probes `lvl_*`), maximum",
          "line-buffer write-ahead `D` of each conv3x3 (`dcnt`), frame-info and detection-FIFO levels,",
          "compared with `rtl/generated/F*/params.json` (analytic model, docs/fifo_sizing.md).",
          "Nominal = input exactly 1 px / F clocks, tready = 1 (`stream128`: 128x128; `sizes_periodic`:",
          "16x16 ... 128x128 incl. W=16). Stress runs (always-valid input, random/burst tready, zero",
          "fill) are *expected* to fill FIFOs to their depth (lossless back-pressure).", ""]
    ok = True
    for F in Fs:
        p = json.loads((ROOT / f"rtl/generated/F{F}/params.json").read_text())
        keys = ["L1->L2", "L2->L3", "L3->L4", "L4->L5"]
        md += [f"## F = {F}", "",
               "| FIFO | depth | expected max (W=128) | expected max (W=16) | measured stream128 | measured sizes_periodic | max over all runs |",
               "|---|---|---|---|---|---|---|"]
        rs = {r["name"]: r for r in results if r["F"] == F}
        for i, k in enumerate(keys):
            fd = p["fifos"][k]
            s128 = rs.get("stream128", {}).get("max_fifo_level", ["?"] * 4)[i]
            sp = rs.get("sizes_periodic", {}).get("max_fifo_level", ["?"] * 4)[i]
            allm = max(r.get("max_fifo_level", [0] * 4)[i] for r in rs.values())
            e128, e16 = fd["expected_max_level"]["at_max_w"], fd["expected_max_level"]["at_min_w"]
            good = isinstance(s128, int) and s128 <= e128 and isinstance(sp, int) and sp <= max(e16, e128)
            ok &= good and allm <= fd["depth"]
            md.append(f"| {k} | {fd['depth']} | {e128} | {e16} | {s128} | {sp} | {allm} |")
        md += ["", "| conv line buffer | W'(128) | peak D model (W=128) | cap 2W'-1 | measured max D stream128 | max D all runs (cap 2W') |",
               "|---|---|---|---|---|---|"]
        for i, k in enumerate(["L1", "L2", "L3", "L4"]):
            wcons = 128 >> i
            if i == 0:
                model_d = "-"
            else:
                model_d = p["fifos"][keys[i - 1]]["peak_D_at_max_w"]
            s128 = rs.get("stream128", {}).get("max_linebuf_D", ["?"] * 4)[i]
            allm = max(r.get("max_linebuf_D", [0] * 4)[i] for r in rs.values())
            md.append(f"| {k} | {wcons} | {model_d} | {2 * wcons - 1} | {s128} | {allm} |")
        md += ["", f"frame-info FIFO (depth {p['frame_info_fifo']['depth']}): max level stream128 "
               f"{rs.get('stream128', {}).get('max_fi_level')}, sizes_periodic {rs.get('sizes_periodic', {}).get('max_fi_level')}, "
               f"all runs {max(r.get('max_fi_level', 0) for r in rs.values())}.  ",
               f"detection output FIFO (depth {p['det_out_fifo']['depth']}): max level stream128 "
               f"{rs.get('stream128', {}).get('max_det_level')}, all runs {max(r.get('max_det_level', 0) for r in rs.values())}.", ""]
    (REP / "fifo_occupancy.md").write_text("\n".join(md))
    return ok


def write_reports(results, metas, lat_ok, fifo_ok, Fs, wall, model_src, thresh):
    gates = {}
    for g in "abcde":
        rr = [r for r in results if r["gate"] == g]
        gates[g] = all(r["ok"] for r in rr) and len(rr) > 0
    gates["d"] = gates["d"] and lat_ok and fifo_ok
    # wall-clock numbers are not reproducible: they go to build/regress/timing.json (untracked), the
    # tracked reports only hold simulation results (review round 2, N9: `make check-clean`)
    VOLATILE = ("wall_s", "cycles_per_s")
    RUN.mkdir(parents=True, exist_ok=True)
    (RUN / "timing.json").write_text(json.dumps(dict(wall_s=round(wall), runs=[
        dict(F=r["F"], name=r["name"], **{k: r.get(k) for k in VOLATILE}) for r in results]), indent=1))
    js = dict(model=model_src, thresh=thresh, F=Fs, gates=gates, latency_ok=lat_ok,
              fifo_ok=fifo_ok, runs=[{k: v for k, v in r.items() if k not in VOLATILE} for r in results], vectors={k: {kk: v for kk, v in m.items() if kk != "frames_meta"}
                                                         for k, m in metas.items()})
    (REP / "regression.json").write_text(json.dumps(js, indent=1))
    md = ["# Full-system regression (Verilator)", "",
          f"Model: `{model_src}` (THRESH {thresh}); generated tops `rtl/generated/F{{{','.join(map(str, Fs))}}}`.",
          "Runner: `tb/verilator/run_regress.sh` (wall-clock times: `build/regress/timing.json`, untracked). Harness: `tb/verilator/tb_top.cpp`.",
          "Every m_axis beat (tdata + tlast) and every head cell (all head channels, int16, via mon_head) is compared in",
          "order against `golden.expected_output` (exact sequence equality = no loss / duplication /",
          "reordering); CSR counters FRAME/DET/ERR/DROP/FOOTER/STATUS are read back and compared.", "",
          "| gate | result |", "|---|---|"]
    names = dict(a="full-network bit-exact (200 real frames + low-THRESH run)", b="back-pressure (random valid / tready / long tready=0 bursts)",
                 c="boundaries: sizes (incl. W 24..120, H up to 512), protocol errors (scripted + seeded fuzz), frame_id wrap, reset mid-frame, CSR size protection, THRESH boundary", d="streaming: zero input stall, clk/px, latency, FIFO occupancy",
                 e="SVA bind checkers in full-system runs")
    for g in "abcde":
        md.append(f"| {g}: {names[g]} | {'PASS' if gates[g] else 'FAIL'} |")
    md += ["", "| gate | F | run | vectors | in mode | out mode | seed | cycles | in beats | frames | m_axis beats (det) | mismatches | head cells | head mism. | in-stall clk (harness/CSR) | tready-low clk | clk/px | max FIFO lvl | result |",
           "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for r in results:
        m = metas[r["vector"]]
        md.append(f"| {r['gate']} | {r['F']} | {r['name']} | {r['vector']} | {r.get('in_mode')} | {r.get('out_mode')} | {r.get('seed')} | "
                  f"{r.get('cycles')} | {r.get('in_accepted')} | {m['frames']} | {r.get('out_beats')} ({m['det_beats']}) | "
                  f"{r.get('out_mismatch')} | {r.get('head_cells')} | {r.get('head_mismatch')} | "
                  f"{r.get('in_stall_cycles')}/{r.get('in_stall_csr')} | {r.get('tready_low_cycles')} | "
                  f"{r.get('clk_per_accepted_px', 0):.3f} | {r.get('max_fifo_level')} | {'PASS' if r['ok'] else 'FAIL: ' + '; '.join(r['problems'])} |")
    md += ["", "Vector sets (`tb/verilator/make_vectors.py`):", "",
           "| vectors | phases (W x H, THRESH) | input beats | frames | det beats | footers | ERR | DROP |", "|---|---|---|---|---|---|---|---|"]
    for k, m in metas.items():
        ph = ", ".join(f"{p['W']}x{p['H']}@{p['thresh']}" for p in m["phases"])
        md.append(f"| {k} | {ph} | {m['in_beats']} | {m['frames']} | {m['det_beats']} | {m['footers']} | {m['err']} | {m['drop']} |")
    tot_beats = sum(r.get("out_beats", 0) or 0 for r in results)
    tot_head = sum(r.get("head_cells", 0) or 0 for r in results)
    tot_cyc = sum(r.get("cycles", 0) or 0 for r in results)
    md += ["", f"Totals: {len(results)} runs, {tot_cyc} simulated clocks, {tot_beats} m_axis beats and {tot_head} head cells compared, "
           f"{sum(r.get('out_mismatch', 0) or 0 for r in results)} + {sum(r.get('head_mismatch', 0) or 0 for r in results)} mismatches.", ""]
    md += ["Always-valid clocks per accepted pixel (`real200`, 200 frames, tready=1): " +
           ", ".join(f"F={r['F']}: {r['clk_per_accepted_px']:.4f}" for r in results if r["name"] == "real200"), "",
           "See also reports/latency.md, reports/fifo_occupancy.md, docs/verification.md.", ""]
    (REP / "regression.md").write_text("\n".join(md))
    return all(gates.values())


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("-j", type=int, default=4)
    ap.add_argument("--F", default="16,4")
    ap.add_argument("--quick", action="store_true")
    ap.add_argument("--no-build", action="store_true")
    ap.add_argument("--sweep", action="store_true", help="folding-sweep subset (see module doc)")
    ap.add_argument("--report-dir", default="reports", help="where regression/latency/fifo reports go")
    a = ap.parse_args()
    global REP
    REP = ROOT / a.report_dir
    Fs = [int(x) for x in a.F.split(",")]
    t0 = time.time()
    if not a.no_build:
        print("== build", flush=True)
        jobs = [(F, v) for F in Fs for v in ("fast", "sva")]
        with ThreadPoolExecutor(min(a.j, 4)) as ex:
            rs = list(ex.map(lambda fv: sh(["tb/verilator/build.sh", str(fv[0]), fv[1]], capture_output=True, text=True), jobs))
        for (F, v), r in zip(jobs, rs):
            if r.returncode:
                print(r.stdout, r.stderr); sys.exit(1)
            print(" ", r.stdout.strip())
    runs = matrix(Fs, a.quick, a.sweep)
    print("== vectors", flush=True)
    with ThreadPoolExecutor(a.j) as ex:
        names = vectors_needed(runs)
        metas = dict(zip(names, ex.map(gen_vector, names)))
    print("== runs", flush=True)
    with ThreadPoolExecutor(a.j) as ex:
        results = list(ex.map(run_one, runs))
    lat, lat_small = {}, {}
    for F in Fs:
        if any(r["name"] == "stream128" and r["F"] == F and r.get("cycles") for r in results):
            lat[F] = latency(F, metas["stream"])
        for lw in (16, 24):
            if any(r["name"] == f"lat{lw}" and r["F"] == F and r.get("cycles") for r in results):
                m = metas[f"lat{lw}"]
                lat_small[(lw, F)] = (latency(F, m, f"lat{lw}", f"lat{lw}"), m["phases"][0]["W"], m["phases"][0]["H"])
    lat_ok = write_latency(lat, results, lat_small) if lat else False
    fifo_ok = write_fifo(results, Fs)
    model_src = json.loads((ROOT / f"rtl/generated/F{Fs[0]}/params.json").read_text())["source"]
    thresh = json.loads((ROOT / "model/streamdet_int.json").read_text())["thresh"]
    ok = write_reports(results, metas, lat_ok, fifo_ok, Fs, time.time() - t0, model_src, thresh)
    print(f"== {'REGRESSION PASS' if ok else 'REGRESSION FAIL'} ({(time.time() - t0) / 60:.1f} min); "
          f"latency ok={lat_ok} fifo ok={fifo_ok}; {(REP / 'regression.md').relative_to(ROOT)}", flush=True)
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
