"""Bit-exact Verilator regression of the PCB defect-inspection top (stretch 6, docs/pcb.md,
reports/pcb_regression.md).

usage (repo root):  python3 tb/verilator/run_pcb.py [-j N] [--quick] [--no-build]
                    [--gen rtl/generated/F4_pcb] [--model model/pcb_int.npz] [--report-dir reports]

Same harness (tb/verilator/tb_top.cpp, built with -DSD_PCB: 16-bit s_axis_tdata = {test, ref}) and
stimulus generator (tb/verilator/make_vectors.py, tests pcb_* + the width-independent ones in 16-bit
mode) as the original design; the golden reference is golden.py with the 2-channel PCB model. Every
m_axis beat and every head cell (mon_head, 12 x int16) is compared in order, the CSR counters at the
end of every run. Builds build/verilator/F4_pcb_{fast,sva} (SD_GEN/SD_OUT of tb/verilator/build.sh);
vectors are cached in build/vec_pcb/ keyed by a hash of the model, python/streamdet, the generator and
the stimulus files. Exit status != 0 if any run fails. (Derived from run_shapes.py.)
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "python"))
import numpy as np  # noqa: E402
from streamdet import golden  # noqa: E402
VEC = ROOT / "build" / "vec_pcb"
RUN = ROOT / "build" / "regress_pcb"
STIM = ("pcb_hw",)
FW, FH = 256, 256

BP = {  # input / output patterns of the original back-pressure matrix (run_regress.py)
    1: ["--in", "random", "--in-p", "0.3", "--out", "random", "--out-p", "0.5"],
    2: ["--in", "random", "--in-p", "0.9", "--out", "burst", "--out-p", "0.8", "--burst-p", "0.001",
        "--burst-min", "100", "--burst-max", "5000"],
    3: ["--in", "always", "--out", "burst", "--out-p", "0.5", "--burst-p", "0.00002", "--burst-min", "20000",
        "--burst-max", "300000"],
    4: ["--in", "random", "--in-p", "0.6", "--out", "random", "--out-p", "0.1"],
    5: ["--in", "random", "--in-p", "0.05", "--out", "burst", "--out-p", "0.95", "--burst-p", "0.00001",
        "--burst-min", "50000", "--burst-max", "500000"],
}

# name, variant, make_vectors test args, harness args, checks
RUNS = [
    ("real24", "fast", ["pcb_real"], ["--in", "always", "--out", "one"], {}),
    ("lowthr", "fast", ["pcb_lowthr"], ["--in", "always", "--out", "random", "--out-p", "0.9", "--seed", "2"], {}),
    *[(f"bp_s{s}", "fast", ["pcb_bp", "--seed", str(s)], BP[s] + ["--seed", str(s)], {}) for s in (1, 2, 3, 4, 5)],
    ("stream16", "fast", ["pcb_stream"], ["--in", "periodic", "--out", "one", "--log"], {"zero_stall": True}),
    ("sizes_periodic", "fast", ["pcb_sizes"], ["--in", "periodic", "--out", "one"], {"zero_stall": True}),
    ("sizes_rand", "fast", ["pcb_sizes"], ["--in", "random", "--in-p", "0.7", "--out", "random", "--out-p", "0.7",
                                           "--seed", "11"], {}),
    ("errors_rand", "fast", ["pcb_errors"], ["--in", "random", "--in-p", "0.6", "--out", "random", "--out-p", "0.6",
                                             "--seed", "12"], {}),
    ("errors_always", "fast", ["pcb_errors"], ["--in", "always", "--out", "one", "--seed", "13"], {}),
    ("csr_safety", "fast", ["pcb_csr"], ["--in", "random", "--in-p", "0.7", "--out", "random", "--out-p", "0.6",
                                         "--seed", "47"], {}),
    ("fuzz_s1", "fast", ["pcb_fuzz", "--seed", "1"], ["--in", "random", "--in-p", "0.7", "--out", "random",
                                                      "--out-p", "0.6", "--seed", "41"], {}),
    ("fuzz_s2", "fast", ["pcb_fuzz", "--seed", "2"], ["--in", "always", "--out", "one", "--seed", "42"], {}),
    ("reset_mid", "fast", ["reset"], ["--in", "random", "--in-p", "0.7", "--out", "random", "--out-p", "0.6",
                                      "--seed", "46"], {}),
    ("reset_hold", "fast", ["rsthold"], ["--in", "always", "--out", "random", "--out-p", "0.6", "--seed", "50"], {}),
    ("csr_race", "fast", ["csrrace"], ["--in", "periodic", "--out", "one", "--seed", "49"], {}),
    ("thresh_eq", "fast", ["threq"], ["--in", "always", "--out", "one"], {}),
    ("sva_bp", "sva", ["pcb_bp", "--seed", "3"], BP[3] + ["--seed", "22"], {}),
    ("sva_errors", "sva", ["pcb_errors"], ["--in", "random", "--in-p", "0.8", "--out", "random", "--out-p", "0.5",
                                           "--seed", "21"], {}),
]
QUICK = ("real24", "bp_s1", "stream16", "sizes_periodic", "errors_rand", "csr_safety")


def sh(cmd, **kw):
    return subprocess.run(cmd, cwd=ROOT, **kw)


def dep_hash(model):
    h = hashlib.sha256()
    deps = [ROOT / "tb/verilator/make_vectors.py", Path(model), Path(model).with_suffix(".json"),
            *sorted((ROOT / "python/streamdet").glob("*.py")), *(ROOT / "build/data" / f"{n}.npz" for n in STIM)]
    for f in deps:
        h.update(f.name.encode())
        h.update(f.read_bytes())
    return h.hexdigest()


PKT = None   # packet version of the top under test (params.json "pkt"; set by main)


def gen_vector(vargs, model, dh):
    if PKT is not None:
        vargs = list(vargs) + ["--pkt", str(PKT)]
    name = "_".join(vargs).replace("--seed_", "s").replace("--", "")
    out = VEC / name
    key = hashlib.sha256((dh + json.dumps(vargs)).encode()).hexdigest()
    try:
        meta = json.loads((out / "meta.json").read_text())
        if meta.get("cache_key") == key:
            return out, meta
    except Exception:
        pass
    r = sh([sys.executable, "tb/verilator/make_vectors.py", vargs[0], str(out), *vargs[1:], "--model", str(model)],
           capture_output=True, text=True)
    if r.returncode:
        raise RuntimeError(r.stderr)
    print(f"  vectors {name}: {r.stdout.strip()}", flush=True)
    meta = json.loads((out / "meta.json").read_text())
    meta["cache_key"] = key
    (out / "meta.json").write_text(json.dumps(meta, indent=1))
    return out, meta


def run_one(exe, F, name, vdir, args, chk, base=None):
    d = (base or RUN) / name
    d.mkdir(parents=True, exist_ok=True)
    seed = args[args.index("--seed") + 1] if "--seed" in args else "1"
    cmd = [str(exe), "--dir", str(vdir), "--F", str(F), "--report", str(d / "report.json"), "--logdir", str(d),
           *args, f"+verilator+seed+{seed}", "+verilator+rand+reset+2"]
    t = time.time()
    p = sh(cmd, capture_output=True, text=True)
    wall = time.time() - t
    (d / "stdout.log").write_text(p.stdout + "\n--- stderr ---\n" + p.stderr)
    try:
        rep = json.loads((d / "report.json").read_text())
    except Exception:
        rep = dict(reason="no report (crash?)", cycles=0)
        rep["pass"] = False
    rep["rc"] = p.returncode
    rep["wall_s"] = round(wall, 1)
    problems = []
    if p.returncode != 0 or not rep.get("pass"):
        problems.append(rep.get("reason") or f"rc={p.returncode}")
    if "%Error" in p.stderr or "Assertion failed" in p.stderr:
        problems.append("assertion / %Error in simulator output")
    if chk.get("zero_stall") and (rep.get("in_stall_cycles", 1) != 0 or rep.get("in_stall_csr", 1) != 0):
        problems.append(f"input stalled: harness {rep.get('in_stall_cycles')} / CSR {rep.get('in_stall_csr')}")
    rep["problems"] = problems
    rep["ok"] = not problems
    rep["name"] = name
    print(f"  {name:<15} {'PASS' if rep['ok'] else 'FAIL ' + '; '.join(problems)}  cycles={rep.get('cycles')} "
          f"out={rep.get('out_beats')} head={rep.get('head_cells')} wall={wall:.0f}s", flush=True)
    return rep


def latency(F, d, vdir, meta):
    """Detection latency of the periodic stream run (definition of reports/latency.md): clock of the
    m_axis beat - acceptance clock of the EOL beat of the cell's last input row 8*cell_y+7, in input
    lines of W*F clocks; also from the cell's centre row 8*cell_y+4."""
    ol = np.fromfile(d / "out_log.bin", np.uint64).reshape(-1, 2)
    eol = np.fromfile(d / "acc_eol.bin", np.uint64)
    exp = np.fromfile(vdir / "exp_out.bin", np.uint64).reshape(-1, 2)
    W, H = meta["phases"][0]["W"], meta["phases"][0]["H"]
    lines, lines_ctr, last_row = [], [], []
    for (cyc, _nacc), b in zip(ol, golden.decode_beats(exp[:, 0])):   # dets carry the next footer's frame_id
        if b["type"] != "det":
            continue
        g_last = b["frame_id"] * H + 8 * b["cell_y"] + 7
        lines.append((int(cyc) - int(eol[g_last])) / (W * F))
        lines_ctr.append((int(cyc) - int(eol[g_last - 3])) / (W * F))
        if b["cell_y"] == H // 8 - 1:
            last_row.append(lines[-1])
    return dict(W=W, H=H, detections=len(lines), lines_min=min(lines), lines_mean=float(np.mean(lines)),
                lines_max=max(lines), lines_ctr_max=max(lines_ctr), clk_max=int(max(lines) * W * F),
                last_grid_row_max=max(last_row) if last_row else None)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("-j", type=int, default=4)
    ap.add_argument("--quick", action="store_true")
    ap.add_argument("--no-build", action="store_true")
    ap.add_argument("--gen", default="rtl/generated/F4_pcb")
    ap.add_argument("--model", default="model/pcb_int.npz")
    ap.add_argument("--report-dir", default="reports")
    # v2.3 (tb/mutate_variants.py): prebuilt harness, run subset, separate run directory, no report
    ap.add_argument("--exe", help="prebuilt harness (mutation runs): implies --no-build, no report")
    ap.add_argument("--runs", help="comma list of run names (default: all / --quick subset)")
    ap.add_argument("--tag", help="run directory build/<regress dir>/<tag>/ (with --exe)")
    a = ap.parse_args(argv)
    model = ROOT / a.model
    params = json.loads((ROOT / a.gen / "params.json").read_text())
    global PKT
    PKT = params.get("pkt", 1)
    F, max_w = params["F"], params["max_w"]
    tag = Path(a.gen).name
    exes = {v: ROOT / f"build/verilator/{tag}_{v}/Vstreamdet_top" for v in ("fast", "sva")}
    runs = [r for r in RUNS if r[0] in QUICK] if a.quick else RUNS
    if a.runs:
        runs = [r for r in RUNS if r[0] in a.runs.split(",")]
    base = None
    if a.exe:
        exes = {v: Path(a.exe) for v in ("fast", "sva")}
        a.no_build = True
        base = RUN / (a.tag or "mut")
    if not a.no_build:
        for v in sorted({r[1] for r in runs}):
            env = {**os.environ, "SD_GEN": a.gen, "SD_OUT": f"build/verilator/{tag}_{v}"}
            r = sh(["tb/verilator/build.sh", str(F), v], env=env, capture_output=True, text=True)
            print(r.stdout.strip() or r.stderr[-2000:], flush=True)
            if r.returncode:
                return 1
    dh = dep_hash(model)
    vecs = {}
    for r in runs:
        key = tuple(r[2])
        if key not in vecs:
            vecs[key] = gen_vector(r[2], model, dh)
    t0 = time.time()
    with ThreadPoolExecutor(max_workers=a.j) as ex:
        reps = list(ex.map(lambda r: run_one(exes[r[1]], F, r[0], vecs[tuple(r[2])][0], r[3], r[4], base), runs))
    if a.exe:
        for r in reps:
            if not r["ok"]:
                print(f"  {r['name']:<15} FAIL {'; '.join(r['problems'])[:200]}", flush=True)
        print(f"mutation subset: {sum(r['ok'] for r in reps)}/{len(reps)} runs PASS", flush=True)
        return 0 if all(r["ok"] for r in reps) else 1
    ok = all(r["ok"] for r in reps)
    wall = time.time() - t0
    print(f"PCB 256x256 regression: {sum(r['ok'] for r in reps)}/{len(reps)} runs PASS ({wall:.0f} s)", flush=True)
    tot = dict(runs=len(reps), passed=sum(r["ok"] for r in reps),
               cycles=sum(r.get("cycles", 0) for r in reps),
               in_beats=sum(r.get("in_accepted", 0) for r in reps),
               out_beats=sum(r.get("out_beats", 0) for r in reps),
               head_cells=sum(r.get("head_cells", 0) for r in reps),
               out_mismatch=sum(r.get("out_mismatch", 0) + r.get("extra_out", 0) for r in reps),
               head_mismatch=sum(r.get("head_mismatch", 0) + r.get("extra_head", 0) for r in reps),
               frames=sum(vecs[tuple(r[2])][1]["frames"] for r in runs),
               frames_256x256=sum(sum(1 for f in vecs[tuple(r[2])][1]["frames_meta"] if (f["W"], f["H"]) == (FW, FH))
                                  for r in runs))
    lat = None
    for (name, _v, vargs, _h, _c), rep in zip(runs, reps):
        if name == "stream16" and rep["ok"]:
            lat = latency(F, RUN / name, vecs[tuple(vargs)][0], vecs[tuple(vargs)][1])
            lat["clk_per_px"] = rep.get("clk_per_accepted_px")
    js = dict(F=F, max_w=max_w, gen=a.gen, model=a.model, totals=tot, latency_stream=lat,
              runs=[{k: v for k, v in r.items() if k not in ("seed", "wall_s")} for r in reps])
    rd = ROOT / a.report_dir
    rd.mkdir(parents=True, exist_ok=True)
    (rd / "pcb_regression.json").write_text(json.dumps(js, indent=1))
    (RUN / "timing.json").write_text(json.dumps(dict(wall_s=round(wall), runs={r["name"]: r["wall_s"] for r in reps}), indent=1))
    L = ["# PCB defect-inspection top: full-system regression (Verilator)", "",
         f"Generated by `python3 tb/verilator/run_pcb.py` (`make test-pcb`). Top `{a.gen}` (F = {F}, MAX_W = {max_w}, "
         "2-channel input, 16-bit `s_axis_tdata` = {test, reference}), "
         f"golden reference `golden.py` with `{a.model}`; harness `tb/verilator/tb_top.cpp` built with `-DSD_PCB`, stimulus "
         "`tb/verilator/make_vectors.py` (tests `pcb_*` + the width-independent reset / CSR-race / THRESH tests in 16-bit "
         "mode). "
         f"Every m_axis beat (packet v{PKT}) and every head cell (mon_head, "
         f"{json.loads((ROOT / a.gen / 'params.json').read_text()).get('head_channels', 12)} x int16) is compared in order; CSR counters are "
         "checked at the end of every run. `sva` = build with the SVA bind checkers (tb/sva).", "",
         f"**{tot['passed']}/{tot['runs']} runs PASS; {tot['frames']} frames ({tot['frames_256x256']} of them {FW}x{FH}), "
         f"{tot['cycles'] / 1e6:.1f} M clocks, {tot['in_beats']} input beats, {tot['out_beats']} m_axis beats + "
         f"{tot['head_cells']} head cells compared, mismatches: {tot['out_mismatch']} beats / {tot['head_mismatch']} "
         "head cells.**", "",
         "| run | build | vectors | input / output pattern | frames | clocks | m_axis beats | head cells | mismatches | "
         "input stall clk (harness/CSR) | tready-low clk | clk/px | result |",
         "|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for (name, var, vargs, hargs, chk), rep in zip(runs, reps):
        pat = " ".join(x for x in hargs if x not in ("--log",))
        L.append(f"| {name} | {var} | `{' '.join(vargs)}` | `{pat}` | {vecs[tuple(vargs)][1]['frames']} | {rep.get('cycles')} | "
                 f"{rep.get('out_beats')} | {rep.get('head_cells')} | "
                 f"{rep.get('out_mismatch', 0) + rep.get('extra_out', 0) + rep.get('head_mismatch', 0) + rep.get('extra_head', 0)} | "
                 f"{rep.get('in_stall_cycles')}/{rep.get('in_stall_csr')}{' (gate 0)' if chk.get('zero_stall') else ''} | "
                 f"{rep.get('tready_low_cycles')} | {rep.get('clk_per_accepted_px')} | "
                 f"{'PASS' if rep['ok'] else 'FAIL: ' + '; '.join(rep['problems'])} |")
    L += ["", "Vector sets (`python3 tb/verilator/make_vectors.py <test> <dir> --model ...`; every pixel is a 16-bit "
          "stream word {test, reference}): `pcb_real` 24 held-out 256x256 reference/test pairs (trained THRESH); "
          "`pcb_stream` 16 more (periodic input: zero-stall gate + latency); `pcb_lowthr` 8 pairs with THRESH = -32768 "
          "(every local maximum is a detection); `pcb_bp` PCB + random 256x256 frames, 24 16x16 and 4 256x16 frames, "
          "low THRESH; `pcb_sizes` 256x256, 256x16, 16x256, 248x232, 200x120, 128x128, 16x16, **256x512** (32x64 grid: "
          "largest cell_y), 120x256, 40x24; `pcb_errors` every protocol-error kind at 256x256 and 248x24; `pcb_csr` "
          "IMG_W > MAX_W (264, 272, 320, 512, 2040), non-multiples of 8 and mid-frame / draining writes refused with "
          "SLVERR, 256 accepted; `pcb_fuzz` seeded random protocol-error mix with random 16-bit pixels at 256x16 / "
          "232x24 / 16x16; `reset`, `rsthold`, `csrrace`, `threq` as in reports/regression.md, in 16-bit mode (random "
          "16-bit pixels; their 128x128 frames are quadrant crops of the PCB pairs).", "",
          "Zero-stall runs (`periodic`: one input pixel exactly every F clocks, `m_axis_tready` = 1) must show 0 "
          "input stall clocks (harness count and CSR IN_STALL_CNT).", ""]
    if lat:
        L += [f"## Detection latency (stream16: 16 frames {FW}x{FH} back-to-back, periodic input, tready = 1)", "",
              "Clock of the detection beat on m_axis minus the acceptance clock of the EOL beat of the cell's last "
              f"input row (8*cell_y+7), in input lines of W*F = {lat['W'] * F} clocks (definition of reports/latency.md).", "",
              f"{lat['detections']} detections: min {lat['lines_min']:.2f} / mean {lat['lines_mean']:.2f} / "
              f"**max {lat['lines_max']:.2f} lines** (max {lat['clk_max']} clocks = {lat['clk_max'] / 50e6 * 1e6:.1f} us "
              f"at 50 MHz); measured from the cell's centre row (8*cell_y+4) max {lat['lines_ctr_max']:.2f} lines; "
              + (f"bottom grid row max {lat['last_grid_row_max']:.2f} lines (flushed at frame end). "
                 if lat["last_grid_row_max"] is not None else "") +
              f"Average {lat['clk_per_px']} clk per accepted pixel.", ""]
    (rd / "pcb_regression.md").write_text("\n".join(L))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
