"""Mutation testing of the nano RTL (docs/nano.md, reports/nano_regression.md section "mutants").

usage (repo root): python3 tb/verilator/mutate_nano.py [-j N] [--gen rtl/generated/nano]
                                                       [--model model/nano_int.npz]

Each mutant is a one-line change of a nano-specific module (sd_nano_conv, sd_nano_peak), of a
shared module as used by the nano top, or of the generated top. The RTL is copied to
build/mut_nano/<name>/, mutated, built with the same Verilator flags as tb/verilator/build.sh and
run on a short subset of the nano regression (tb/verilator/run_nano.py --exe ... --runs ...).
A mutant is KILLED when at least one run fails (mismatch, protocol / assertion error, stall gate
or deadlock watchdog). Writes reports/nano_mutation.md / .json; exit != 0 if a mutant survives.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "build" / "mut_nano"
RUNS = "lowthr,sizes_rand,sizes_periodic,thresh_eq"

# name, file (relative to rtl/ or "TOP"), old, new, rule
MUTANTS = [
    ("peak_early_le", "sd_nano_peak.sv", "(p_early ? (nsc < csc) : (nsc <= csc))",
     "(p_early ? (nsc <= csc) : (nsc <= csc))", "§3 earlier neighbour must be strictly smaller"),
    ("peak_later_lt", "sd_nano_peak.sv", "(p_early ? (nsc < csc) : (nsc <= csc))",
     "(p_early ? (nsc < csc) : (nsc < csc))", "§3 later neighbour may be equal"),
    ("peak_thresh_ge", "sd_nano_peak.sv", "ok   <= ($signed(q[35:20]) > thr);",
     "ok   <= ($signed(q[35:20]) >= thr);", "§3 score > THRESH (strict)"),
    ("peak_argmax_tie", "sd_nano_peak.sv", "if (i == 4'd0 || lg > bsc) begin",
     "if (i == 4'd0 || lg >= bsc) begin", "§3 argmax ties -> smallest class"),
    ("peak_no_row_end", "sd_nano_peak.sv", "if (R != 8'd0 && last_c && ph == P_NORM) begin",
     "if (1'b0 && R != 8'd0 && last_c && ph == P_NORM) begin", "§3 last column of every row decided"),
    ("peak_no_bottom_nb", "sd_nano_peak.sv", "wire in_r = (dr < 0) ? (R >= 8'd2) : ((dr > 0) ? (R != cfg_hg) : 1'b1);",
     "wire in_r = (dr < 0) ? (R >= 8'd2) : ((dr > 0) ? 1'b0 : 1'b1);", "§3 3x3 neighbourhood incl. next row"),
    ("conv_no_left_pad", "sd_nano_conv.sv", "((cc == '0) && kx == 2'd0) || ", "",
     "§2 zero padding (left column)"),
    ("conv_no_bottom_pad", "sd_nano_conv.sv", "(lastr && ky == 2'd2) ||", "",
     "§2 zero padding (bottom row)"),
    ("conv_row_select", "sd_nano_conv.sv", "wire [1:0] sel0   = cslot + ky + 2'd3;",
     "wire [1:0] sel0   = cslot + ky + 2'd2;", "line buffer: tap row ky reads input row r-1+ky"),
    ("conv_dep_early", "sd_nano_conv.sv", "(lastc ? wp1 : wp2)", "(lastc ? wp1 : wp1)",
     "line buffer: pixel (r,c) waits for input (r+1, c+1)"),
    ("conv_overwrite", "sd_nano_conv.sv", "(dnext < lim);", "(dnext <= lim);",
     "line buffer: no overwrite of a row still being read"),
    ("conv_pool_stale", "sd_nano_conv.sv", "(pfirst || p_y > lq)", "(p_y > lq)",
     "fused pool: block maximum restarts at each block"),
    ("conv_pool_rows", "sd_nano_conv.sv", "plast  <= (&cr[PB-1:0]) && (&cc[PB-1:0]);",
     "plast  <= (&cc[PB-1:0]);", "fused pool: P x P block (rows too)"),
    ("conv_no_bias", "sd_nano_conv.sv", "s3_first ? ACCW'($signed(q[63:32])) : acc",
     "s3_first ? ACCW'(0) : acc", "§2 bias added once per output channel"),
    ("conv_eol", "sd_nano_conv.sv", "peol <= lastc;", "peol <= 1'b0;", "§4.3 eol flags of the pixel stream"),
    ("rq_round", "sd_conv_requant.sv", "always @(posedge clk) v <= (u + TW'(1)) >>> 1;",
     "always @(posedge clk) v <= u >>> 1;", "§2 round half up"),
    ("top_shift", "TOP", ".RQ_SHIFT(", ".RQ_SHIFT(1+", "constant requant shift = q-ROM shift"),
    # v2.2 offset path (packet v2 nano top only: NCH = 14; with NCH = 12 these lines are not elaborated)
    ("peak_ofs_swap", "sd_nano_peak.sv", "m_dx <= crec[RW-1 -: 3];", "m_dx <= crec[RW-4 -: 3];",
     "§3 v2: dx from ch12, dy from ch13"),
    ("peak_ofs_clamp", "sd_nano_peak.sv", "else if ($signed(v) > 16'sd3) ocode = 3'd7;",
     "else if ($signed(v) > 16'sd4) ocode = 3'd7;", "§3 v2: offset code = clamp(v, -4, 3) + 4"),
    ("peak_wh511", "sd_nano_peak.sv", "localparam logic [14:0] WHM = 15'(WH_MAX);",
     "localparam logic [14:0] WHM = 15'd1023;", "§3 v2: w/h clamp to 511 (9-bit fields)"),
]


def sh(cmd, **kw):
    return subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, **kw)


def build(m, gen):
    name, f, old, new, _ = m
    d = OUT / name
    (d / "rtl").mkdir(parents=True, exist_ok=True)
    for src in (ROOT / "rtl").glob("sd_*.sv"):
        (d / "rtl" / src.name).write_text(src.read_text())
    top = (ROOT / gen / "streamdet_top.sv").read_text()
    if f == "TOP":
        assert old in top, (name, old)
        top = top.replace(old, new, 1)
    else:
        txt = (d / "rtl" / f).read_text()
        assert txt.count(old) == 1, (name, txt.count(old))
        (d / "rtl" / f).write_text(txt.replace(old, new))
    (d / "streamdet_top.sv").write_text(top)
    srcs = sorted(str(p) for p in (d / "rtl").glob("sd_*.sv"))
    r = sh(["verilator", "--cc", "--exe", "--build", "-j", "2", "-O3", "--assert",
            "--x-assign", "unique", "--x-initial", "unique", "-Wno-fatal", "-Wno-lint", "-Wno-style",
            "-Mdir", str(d / "obj"), "--top-module", "streamdet_top", f"-I{d / 'rtl'}",
            "-CFLAGS", "-O2 -std=c++17 -DSD_NANO", "tb/verilator/public.vlt", str(d / "streamdet_top.sv"),
            *srcs, str(ROOT / "tb/verilator/tb_top.cpp")])
    (d / "build.log").write_text(r.stdout + r.stderr)
    return r.returncode == 0, d / "obj" / "Vstreamdet_top"


def run_mutant(m, gen, model):
    ok, exe = build(m, gen)
    if not ok:
        return dict(name=m[0], killed=True, how="build failed (elaboration)", rule=m[4])
    r = sh([sys.executable, "tb/verilator/run_nano.py", "--exe", str(exe), "--runs", RUNS, "--gen", gen,
            "--model", model, "--tag", f"mut_{m[0]}", "-j", "2"])
    lines = [ln.strip() for ln in r.stdout.splitlines() if "FAIL" in ln]
    killed = r.returncode != 0
    res = dict(name=m[0], killed=killed, rule=m[4], file=m[1],
               how=(lines[0][:160] if lines else ("all runs pass" if not killed else r.stderr[-200:])))
    print(f"  {m[0]:<20} {'KILLED' if killed else 'SURVIVED'}  {res['how']}", flush=True)
    return res


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("-j", type=int, default=2)
    ap.add_argument("--gen", default="rtl/generated/nano")
    ap.add_argument("--model", default="model/nano_int.npz")
    ap.add_argument("--only", help="comma list of mutant names")
    a = ap.parse_args(argv)
    ms = MUTANTS if not a.only else [m for m in MUTANTS if m[0] in a.only.split(",")]
    with ThreadPoolExecutor(max_workers=a.j) as ex:
        res = list(ex.map(lambda m: run_mutant(m, a.gen, a.model), ms))
    k = sum(r["killed"] for r in res)
    print(f"nano mutants: {k}/{len(res)} killed")
    if not a.only:
        (ROOT / "reports" / "nano_mutation.json").write_text(json.dumps(res, indent=1))
        L = ["# Nano mutation testing", "",
             "Generated by `python3 tb/verilator/mutate_nano.py` (`make mutate-nano`). One-line RTL mutants of the "
             f"nano top, each run on the nano regression subset `{RUNS}`; KILLED = at least one run fails.", "",
             f"**{k}/{len(res)} killed.**", "", "| mutant | file | rule it breaks | result |", "|---|---|---|---|"]
        for r in res:
            L.append(f"| {r['name']} | {r.get('file', '')} | {r['rule']} | "
                     f"{'KILLED' if r['killed'] else 'SURVIVED'}: {r['how'].replace('|', '/')} |")
        (ROOT / "reports" / "nano_mutation.md").write_text("\n".join(L) + "\n")
    return 0 if k == len(res) else 1


if __name__ == "__main__":
    sys.exit(main())
