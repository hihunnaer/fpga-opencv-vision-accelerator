"""Full-system Verilator regression of the video-overlay top (STRETCH 1, docs/overlay.md).

usage (repo root):  python3 tb/verilator/run_ovl_regress.py [-j N] [--F 4] [--no-build] [--only name,...]

Builds build/verilator/F<F>_ovl (tb/verilator/build.sh <F> ovl: rtl/generated/F<F>_ovl, harness
with -DSD_OVL), generates vectors with `make_vectors.py <test> --overlay` into build/ovl_vec/,
and runs the matrix below. Every run compares
  * every m_axis_det beat with golden.frame_beats (unchanged detection path, bit-exact),
  * every head cell (mon_head),
  * every m_axis_vid beat (24-bit RGB + TUSER + TLAST) with golden.overlay_frame(frame, golden dets),
and checks AXI stability on both outputs, no loss / duplication, the deadlock watchdog, the final
CSR counters; runs marked zero_stall also require IN_STALL_CNT = 0 and no stalled input clock in
the driver (input exactly 1 px / F clocks, both TREADY = 1).
Writes reports/overlay_regression.{md,json}. Exit status != 0 if any run fails.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
VEC = ROOT / "build" / "ovl_vec"
RUN = ROOT / "build" / "ovl_regress"
REP = ROOT / "reports"

BURST_V = ["--vout", "burst", "--vout-p", "0.7", "--vburst-p", "0.0005"]
BURST_D = ["--out", "burst", "--out-p", "0.7", "--burst-p", "0.0005", "--burst-min", "200", "--burst-max", "20000"]


def matrix():
    """(name, vector test, vector args, harness args, zero_stall)"""
    return [
        ("stream32_periodic", "stream", [], ["--in", "periodic", "--out", "one", "--vout", "one"], True),
        ("lowthr_periodic", "lowthr", [], ["--in", "periodic", "--out", "one", "--vout", "one"], True),
        ("real200_always", "real200", [], ["--in", "always", "--out", "one", "--vout", "one"], False),
        ("lowthr_rand", "lowthr", [], ["--in", "always", "--out", "random", "--out-p", "0.9",
                                       "--vout", "random", "--vout-p", "0.8", "--seed", "3"], False),
        ("bp_s1_both_random", "bp_s1", ["--seed", "1"], ["--in", "random", "--in-p", "0.3", "--out", "random",
                                                          "--out-p", "0.5", "--vout", "random", "--vout-p", "0.5",
                                                          "--seed", "1"], False),
        ("bp_s2_both_burst", "bp_s2", ["--seed", "2"], ["--in", "random", "--in-p", "0.9", *BURST_D, *BURST_V,
                                                         "--seed", "2"], False),
        ("bp_s3_vid_stalled", "bp_s3", ["--seed", "3"], ["--in", "always", "--out", "one", "--vout", "burst",
                                                          "--vout-p", "0.3", "--vburst-p", "0.00005",
                                                          "--burst-min", "20000", "--burst-max", "200000",
                                                          "--seed", "3"], False),
        ("bp_s4_det_stalled", "bp_s4", ["--seed", "4"], ["--in", "always", "--out", "burst", "--out-p", "0.3",
                                                          "--burst-p", "0.00005", "--burst-min", "20000",
                                                          "--burst-max", "200000", "--vout", "random",
                                                          "--vout-p", "0.9", "--seed", "4"], False),
        ("sizes_periodic", "sizes", [], ["--in", "periodic", "--out", "one", "--vout", "one"], True),
        ("sizes_rand", "sizes", [], ["--in", "random", "--in-p", "0.7", "--out", "random", "--out-p", "0.7",
                                     "--vout", "random", "--vout-p", "0.6", "--seed", "11"], False),
        ("errors_rand", "errors", [], ["--in", "random", "--in-p", "0.6", "--out", "random", "--out-p", "0.6",
                                       "--vout", "random", "--vout-p", "0.6", "--seed", "12"], False),
        ("oddw_periodic", "oddw_real", [], ["--in", "periodic", "--out", "one", "--vout", "one"], True),
        ("tall_periodic", "tall", [], ["--in", "periodic", "--out", "one", "--vout", "one"], True),
        ("lat16_periodic", "lat16", [], ["--in", "periodic", "--out", "one", "--vout", "one"], True),
        ("fuzz_s1", "fuzz_s1", ["--seed", "1"], ["--in", "random", "--in-p", "0.7", "--out", "random",
                                                 "--out-p", "0.6", "--vout", "random", "--vout-p", "0.6",
                                                 "--seed", "41"], False),
        ("wrap_always", "wrap", [], ["--in", "always", "--out", "one", "--vout", "random", "--vout-p", "0.9",
                                     "--seed", "44"], False),
        ("csr_safety", "csr", [], ["--in", "random", "--in-p", "0.7", "--out", "random", "--out-p", "0.6",
                                   "--vout", "random", "--vout-p", "0.6", "--seed", "47"], False),
        ("csr_race", "csrrace", [], ["--in", "periodic", "--out", "one", "--vout", "one", "--seed", "49"], False),
    ]


_DEP = []


def cache_key(test, vargs):
    """Hash of everything a vector set depends on: generator, golden sources (python/streamdet), model
    (npz + json), stimulus data and the arguments. v2.2 (docs/bug_log.md V22-1): the vectors used to be reused
    whenever exp_vid.bin existed, so a model / golden / packet-format change silently kept stale expectations."""
    import hashlib
    if not _DEP:
        h = hashlib.sha256()
        deps = [ROOT / "tb/verilator/make_vectors.py", ROOT / "model/streamdet_int.npz", ROOT / "model/streamdet_int.json",
                *sorted((ROOT / "python/streamdet").glob("*.py")),
                *(ROOT / "build/data" / f"{n}.npz" for n in ("hwtest200", "scenes_16x16", "scenes_128x64"))]
        for f in deps:
            h.update(str(f.relative_to(ROOT)).encode())
            h.update(f.read_bytes())
        _DEP.append(h.hexdigest())
    return hashlib.sha256((_DEP[0] + json.dumps([test, *vargs])).encode()).hexdigest()


def make_vec(test, vargs):
    out = VEC / test
    base = test.split("_s")[0] if test.startswith(("bp_s", "fuzz_s")) else test
    key = cache_key(test, vargs)
    if (out / "exp_vid.bin").exists() and (out / "cache_key.txt").exists() and \
            (out / "cache_key.txt").read_text().strip() == key:
        return out
    r = subprocess.run([sys.executable, "tb/verilator/make_vectors.py", base, str(out), "--overlay", *vargs],
                       cwd=ROOT, capture_output=True, text=True)
    if r.returncode:
        raise RuntimeError(f"make_vectors {test} failed:\n{r.stderr[-2000:]}")
    (out / "cache_key.txt").write_text(key + "\n")
    return out


def run_one(F, item):
    name, test, vargs, hargs, zero = item
    vec = make_vec(test, vargs)
    rd = RUN / f"F{F}_{name}"
    rd.mkdir(parents=True, exist_ok=True)
    exe = ROOT / "build" / "verilator" / f"F{F}_ovl" / "Vstreamdet_top"
    t0 = time.time()
    r = subprocess.run([str(exe), "--dir", str(vec), "--F", str(F), *hargs, "--report", str(rd / "result.json"),
                        "+verilator+seed+1", "+verilator+rand+reset+2"],
                       cwd=ROOT, capture_output=True, text=True)
    (rd / "stderr.log").write_text(r.stderr)
    try:
        res = json.loads((rd / "result.json").read_text())
    except Exception:
        res = dict(pass_=False, reason=f"no result (rc={r.returncode}): {r.stderr[-500:]}")
    meta = json.loads((vec / "meta.json").read_text())
    ok = bool(res.get("pass")) and r.returncode == 0
    gate = []
    if ok and zero and (res["in_stall_cycles"] != 0 or res["in_stall_csr"] != 0):
        ok = False
        gate.append("input stalled")
    return dict(name=name, F=F, test=test, args=" ".join(hargs), zero_stall_gate=zero, ok=ok, gate=gate,
                frames=meta["frames"], wall_s=round(time.time() - t0, 1), **{k: v for k, v in res.items()})


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("-j", type=int, default=4)
    ap.add_argument("--F", default="4")
    ap.add_argument("--no-build", action="store_true")
    ap.add_argument("--only", default="")
    a = ap.parse_args(argv)
    Fs = [int(x) for x in a.F.split(",")]
    if not a.no_build:
        for F in Fs:
            r = subprocess.run(["tb/verilator/build.sh", str(F), "ovl"], cwd=ROOT)
            if r.returncode:
                return 1
    items = [it for it in matrix() if not a.only or it[0] in a.only.split(",")]
    # vectors first (sequential: shared cache dirs), then the runs in parallel
    for it in items:
        make_vec(it[1], it[2])
    jobs = [(F, it) for F in Fs for it in items]
    with ThreadPoolExecutor(a.j) as ex:
        res = list(ex.map(lambda j: run_one(*j), jobs))
    tot_px = sum(r.get("vid_beats", 0) for r in res)
    tot_fr = sum(r["frames"] for r in res)
    lines = ["# Overlay full-system regression (generated by tb/verilator/run_ovl_regress.py)", "",
             "Top `rtl/generated/F<F>_ovl/streamdet_top.sv`, Verilator harness `tb/verilator/tb_top.cpp -DSD_OVL`.",
             "Every m_axis_det beat vs `golden.frame_beats`, every head cell, and every m_axis_vid beat",
             "(RGB + TUSER + TLAST) vs `golden.overlay_frame(frame, golden.peaks(head))`; AXI stability on both",
             "outputs; zero-stall runs: input exactly 1 px / F clocks, both TREADY = 1, IN_STALL_CNT must stay 0.", "",
             "| run | F | frames | vid beats (mism.) | det beats (mism.) | head cells | in stall clk | det/vid TREADY low clk | max delay-line / ring level | result |",
             "|---|---|---|---|---|---|---|---|---|---|"]
    for r in res:
        lines.append(f"| {r['name']} | {r['F']} | {r['frames']} | {r.get('vid_beats', '?')} ({r.get('vid_mismatch', '?')}) | "
                     f"{r.get('out_beats', '?')} ({r.get('out_mismatch', '?')}) | {r.get('head_cells', '?')} | "
                     f"{r.get('in_stall_cycles', '?')}{' (gate 0)' if r['zero_stall_gate'] else ''} | "
                     f"{r.get('tready_low_cycles', '?')} / {r.get('vready_low_cycles', '?')} | "
                     f"{r.get('max_ovl_dl_level', '?')} / {r.get('max_ovl_ring_level', '?')} | "
                     f"{'PASS' if r['ok'] else '**FAIL** ' + str(r.get('reason', '')) + ' ' + ' '.join(r['gate'])} |")
    nfail = sum(not r["ok"] for r in res)
    lines += ["", f"**{len(res) - nfail}/{len(res)} runs pass**; {tot_fr} frames, {tot_px} video pixels compared, "
              f"{sum(r.get('vid_mismatch', 0) for r in res)} video mismatches, "
              f"{sum(r.get('out_mismatch', 0) for r in res)} detection mismatches.", ""]
    REP.mkdir(exist_ok=True)
    (REP / "overlay_regression.md").write_text("\n".join(lines))
    keep = ("name", "F", "test", "args", "ok", "frames", "vid_beats", "vid_mismatch", "out_beats", "out_mismatch",
            "head_cells", "head_mismatch", "in_stall_cycles", "in_stall_csr", "tready_low_cycles",
            "vready_low_cycles", "max_ovl_dl_level", "max_ovl_ring_level", "max_det_level", "cycles",
            "axis_protocol_errors", "vid_protocol_errors", "reason")
    (REP / "overlay_regression.json").write_text(json.dumps([{k: r.get(k) for k in keep} for r in res], indent=1))
    print("\n".join(lines))
    return 1 if nfail else 0


if __name__ == "__main__":
    sys.exit(main())
