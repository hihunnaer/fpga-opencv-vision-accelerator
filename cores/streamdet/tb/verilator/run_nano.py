"""Bit-exact Verilator regression of the iCE40 nano top (docs/nano.md, reports/nano_regression.md).

usage (repo root):  python3 tb/verilator/run_nano.py [-j N] [--quick] [--no-build]
                    [--gen rtl/generated/nano] [--model model/nano_int.npz] [--report-dir reports]
                    [--exe PATH] [--runs a,b,...] [--tag NAME]   (--exe/--runs/--tag: mutation script)

Same harness (tb/verilator/tb_top.cpp, built with -DSD_NANO) and the same stimulus generator
(tb/verilator/make_vectors.py) as the full design, with the nano integer model as the golden
reference: every m_axis beat and every head cell is compared with golden.py, the input is driven
by random / periodic / always-valid sources, m_axis TREADY by random and long-burst patterns.
Vectors are cached in build/vec_nano/ (keyed by a hash of the model, python/streamdet and the
generator). Exit status != 0 if any run fails.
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

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "python"))
import numpy as np  # noqa: E402
from streamdet import golden  # noqa: E402
VEC = ROOT / "build" / "vec_nano"
RUN = ROOT / "build" / "regress_nano"

# name, make_vectors test args, harness args, checks
RUNS = [
    ("real200", ["real200"], ["--in", "always", "--out", "one"], {}),
    ("lowthr", ["lowthr"], ["--in", "always", "--out", "random", "--out-p", "0.9", "--seed", "2"], {}),
    ("bp_s1", ["bp", "--seed", "1"], ["--in", "random", "--in-p", "0.3", "--out", "random", "--out-p", "0.5",
                                      "--seed", "1"], {}),
    ("bp_s2", ["bp", "--seed", "2"], ["--in", "random", "--in-p", "0.9", "--out", "burst", "--out-p", "0.8",
                                      "--burst-p", "0.001", "--burst-min", "100", "--burst-max", "5000",
                                      "--seed", "2"], {}),
    ("bp_s3", ["bp", "--seed", "3"], ["--in", "always", "--out", "burst", "--out-p", "0.5", "--burst-p",
                                      "0.00002", "--burst-min", "20000", "--burst-max", "300000",
                                      "--seed", "3"], {}),
    ("bp_s4", ["bp", "--seed", "4"], ["--in", "random", "--in-p", "0.6", "--out", "random", "--out-p", "0.1",
                                      "--seed", "4"], {}),
    ("sizes_rand", ["sizes"], ["--in", "random", "--in-p", "0.7", "--out", "random", "--out-p", "0.7",
                               "--seed", "11"], {}),
    ("errors_rand", ["errors"], ["--in", "random", "--in-p", "0.6", "--out", "random", "--out-p", "0.6",
                                 "--seed", "12"], {}),
    ("errors_always", ["errors"], ["--in", "always", "--out", "one", "--seed", "13"], {}),
    ("stream128", ["stream"], ["--in", "periodic", "--out", "one", "--log"], {"zero_stall": True}),
    ("sizes_periodic", ["sizes"], ["--in", "periodic", "--out", "one"], {"zero_stall": True}),
    ("oddw_rand", ["oddw"], ["--in", "random", "--in-p", "0.7", "--out", "random", "--out-p", "0.6",
                             "--seed", "31"], {}),
    ("tall_periodic", ["tall"], ["--in", "periodic", "--out", "one"], {"zero_stall": True}),
    ("fuzz_s1", ["fuzz", "--seed", "1"], ["--in", "random", "--in-p", "0.7", "--out", "random", "--out-p", "0.6",
                                          "--seed", "41"], {}),
    ("fuzz_s2", ["fuzz", "--seed", "2"], ["--in", "always", "--out", "one", "--seed", "42"], {}),
    ("wrap_always", ["wrap"], ["--in", "always", "--out", "one"], {}),
    ("reset_mid", ["reset"], ["--in", "random", "--in-p", "0.7", "--out", "random", "--out-p", "0.6",
                              "--seed", "46"], {}),
    ("csr_safety", ["csr"], ["--in", "random", "--in-p", "0.7", "--out", "random", "--out-p", "0.6",
                             "--seed", "47"], {}),
    ("csr_race", ["csrrace"], ["--in", "periodic", "--out", "one", "--seed", "49"], {}),
    ("reset_hold", ["rsthold"], ["--in", "always", "--out", "random", "--out-p", "0.6", "--seed", "50"], {}),
    ("thresh_eq", ["threq"], ["--in", "always", "--out", "one"], {}),
]
QUICK = ("real200", "lowthr", "bp_s1", "bp_s2", "sizes_rand", "errors_rand", "stream128", "sizes_periodic",
         "fuzz_s1", "reset_mid", "csr_safety", "thresh_eq")


def sh(cmd, **kw):
    return subprocess.run(cmd, cwd=ROOT, **kw)


def dep_hash(model):
    h = hashlib.sha256()
    deps = [ROOT / "tb/verilator/make_vectors.py", Path(model), Path(model).with_suffix(".json"),
            *sorted((ROOT / "python/streamdet").glob("*.py")),
            *(ROOT / "build/data" / f"{n}.npz" for n in ("hwtest200", "scenes_16x16", "scenes_128x64"))]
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


def run_one(exe, F, name, vdir, args, chk, tag):
    d = RUN / tag / name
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
    """Detection latency of the periodic stream128 run (same definition as reports/latency.md):
    clock of the m_axis beat - acceptance clock of the EOL beat of the cell's last input row
    8*cell_y+7, in input lines (W*F clocks)."""
    ol = np.fromfile(d / "out_log.bin", np.uint64).reshape(-1, 2)
    eol = np.fromfile(d / "acc_eol.bin", np.uint64)
    exp = np.fromfile(vdir / "exp_out.bin", np.uint64).reshape(-1, 2)
    W, H = meta["phases"][0]["W"], meta["phases"][0]["H"]
    lines = []
    for (cyc, _nacc), b in zip(ol, golden.decode_beats(exp[:, 0])):   # dets carry the next footer's frame_id
        if b["type"] != "det":
            continue
        g_last = b["frame_id"] * H + 8 * b["cell_y"] + 7
        lines.append((int(cyc) - int(eol[g_last])) / (W * F))
    return dict(detections=len(lines), lines_min=min(lines), lines_mean=float(np.mean(lines)),
                lines_max=max(lines), clk_max=int(max(lines) * W * F), W=W)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("-j", type=int, default=4)
    ap.add_argument("--quick", action="store_true")
    ap.add_argument("--no-build", action="store_true")
    ap.add_argument("--gen", default="rtl/generated/nano")
    ap.add_argument("--model", default="model/nano_int.npz")
    ap.add_argument("--report-dir", default="reports")
    ap.add_argument("--exe", help="prebuilt harness (mutation runs); implies --no-build, no report")
    ap.add_argument("--runs", help="comma list of run names (default: all / --quick subset)")
    ap.add_argument("--tag", default="nano")
    a = ap.parse_args(argv)
    model = ROOT / a.model
    params = json.loads((ROOT / a.gen / "params.json").read_text())
    global PKT
    PKT = params.get("pkt", 1)
    F = params["F"]
    exe = Path(a.exe) if a.exe else ROOT / "build/verilator/nano_fast/Vstreamdet_top"
    if not a.exe and not a.no_build:
        r = sh(["tb/verilator/build.sh", "nano"], env={**__import__("os").environ, "NANO_GEN": a.gen},
               capture_output=True, text=True)
        print(r.stdout.strip() or r.stderr[-2000:], flush=True)
        if r.returncode:
            return 1
    runs = RUNS
    if a.runs:
        sel = a.runs.split(",")
        runs = [r for r in RUNS if r[0] in sel]
    elif a.quick:
        runs = [r for r in RUNS if r[0] in QUICK]
    dh = dep_hash(model)
    vecs = {}
    for r in runs:
        key = tuple(r[1])
        if key not in vecs:
            vecs[key] = gen_vector(r[1], model, dh)
    t0 = time.time()
    with ThreadPoolExecutor(max_workers=a.j) as ex:
        reps = list(ex.map(lambda r: run_one(exe, F, r[0], vecs[tuple(r[1])][0], r[2], r[3], a.tag), runs))
    ok = all(r["ok"] for r in reps)
    print(f"nano regression: {sum(r['ok'] for r in reps)}/{len(reps)} runs PASS "
          f"({time.time() - t0:.0f} s)", flush=True)
    if a.exe:
        return 0 if ok else 1
    tot = dict(runs=len(reps), passed=sum(r["ok"] for r in reps),
               cycles=sum(r.get("cycles", 0) for r in reps),
               out_beats=sum(r.get("out_beats", 0) for r in reps),
               head_cells=sum(r.get("head_cells", 0) for r in reps),
               out_mismatch=sum(r.get("out_mismatch", 0) + r.get("extra_out", 0) for r in reps),
               head_mismatch=sum(r.get("head_mismatch", 0) + r.get("extra_head", 0) for r in reps),
               frames=sum(vecs[tuple(r[1])][1]["frames"] for r in runs))
    lat = None
    for (name, vargs, _h, _c), rep in zip(runs, reps):
        if name == "stream128" and rep["ok"]:
            lat = latency(F, RUN / a.tag / name, vecs[tuple(vargs)][0], vecs[tuple(vargs)][1])
    js = dict(F=F, gen=a.gen, model=a.model, totals=tot, latency_stream128=lat,
              runs=[{k: v for k, v in r.items() if k not in ("seed",)} for r in reps])
    rd = ROOT / a.report_dir
    rd.mkdir(parents=True, exist_ok=True)
    (rd / "nano_regression.json").write_text(json.dumps(js, indent=1))
    L = ["# Nano (iCE40 UP5K) full-system regression", "",
         f"Generated by `python3 tb/verilator/run_nano.py` (`make test-nano`). Top `{a.gen}` (F = {F}), golden "
         f"reference `golden.py` with `{a.model}`; harness `tb/verilator/tb_top.cpp` built with `-DSD_NANO`. "
         f"Every m_axis beat (packet v{PKT}) and every head cell (mon_head, {params.get('head_channels', 12)} x int16) "
         "is compared in order; CSR counters "
         "are checked at the end of every run.", "",
         f"**{tot['passed']}/{tot['runs']} runs PASS; {tot['frames']} frames, {tot['cycles'] / 1e6:.1f} M clocks, "
         f"{tot['out_beats']} m_axis beats + {tot['head_cells']} head cells compared, "
         f"mismatches: {tot['out_mismatch']} beats / {tot['head_mismatch']} head cells.**", "",
         "| run | input / output pattern | frames | clocks | m_axis beats | head cells | mismatches | input stall clk | result |",
         "|---|---|---|---|---|---|---|---|---|"]
    for (name, vargs, hargs, chk), rep in zip(runs, reps):
        pat = " ".join(x for x in hargs if not x.startswith("--seed"))
        L.append(f"| {name} | `{pat}` | {vecs[tuple(vargs)][1]['frames']} | {rep.get('cycles')} | {rep.get('out_beats')} | "
                 f"{rep.get('head_cells')} | {rep.get('out_mismatch', 0) + rep.get('head_mismatch', 0)} | "
                 f"{rep.get('in_stall_cycles')}{' (gate 0)' if chk.get('zero_stall') else ''} | "
                 f"{'PASS' if rep['ok'] else 'FAIL: ' + '; '.join(rep['problems'])} |")
    L += ["", "Zero-stall runs (`periodic`: one input pixel exactly every F clocks, TREADY always 1) must show 0 "
          "input stall clocks (harness count and CSR IN_STALL_CNT).", ""]
    if lat:
        L += ["## Detection latency (stream128, periodic input, 128x128)", "",
              "Clock of the detection beat on m_axis minus the acceptance clock of the EOL beat of the cell's last "
              "input row (8*cell_y+7), in input lines of W*F clocks (definition of reports/latency.md).", "",
              f"{lat['detections']} detections: min {lat['lines_min']:.2f} / mean {lat['lines_mean']:.2f} / "
              f"max {lat['lines_max']:.2f} lines (max {lat['clk_max']} clocks = "
              f"{lat['clk_max'] / 24e6 * 1e3:.2f} ms at 24 MHz).", ""]
    (rd / "nano_regression.md").write_text("\n".join(L))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
