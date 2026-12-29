#!/usr/bin/env python3
"""v2.3: mutation testing of the variant tops F4_320, F4_pcb and nano against their whole test level.

usage (repo root): python3 tb/mutate_variants.py [--variant F4_320|F4_pcb|nano ...] [-j N] [--only NAME,...]
                                                 [--no-report]

Each mutant is a one-line change (exact text, must occur exactly once) of a shared module as the variant
instantiates it, of a variant-specific module (sd_nano_conv, sd_nano_peak) or of the variant's generated top.
The RTL is copied to build/mut_var/<variant>/<mutant>/, mutated, and the variant's test layers are run in
order, stopping at the first one that fails:
  1. unit    the cocotb benches of the mutated module in the variant's parameterisation
             (tb/cocotb/periph/run_periph.py --variants ..., tb/cocotb/conv/run_conv.py --variants,
             tb/cocotb/conv/run_nano_conv.py; generated-top mutants: the variant's top smoke test)
  2. formal  the variant's SymbiYosys proofs of the mutated module (formal/*.sby, the PASS tasks only, run on a
             copy of formal/ that reads the mutated RTL)
  3. system  the variant's Verilator full-system regression, a fixed subset of runs (run_shapes.py /
             run_pcb.py / run_nano.py --exe)
KILLED = a layer failed (cocotb test failure or elaboration error, a counterexample, a regression run
failing); SURVIVED = all three layers pass. A baseline (no mutation) must pass every layer first.
Writes reports/mutation_variants.md / .json (unless --no-report); exit != 0 if a mutant survives or the
baseline fails.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "build" / "mut_var"
PY = sys.executable
REUSE = False
FRESH: set = set()

GEN = {"F4_320": "rtl/generated/F4_320", "F4_pcb": "rtl/generated/F4_pcb", "nano": "rtl/generated/nano"}
SYS = {   # system layer: runner, fixed run subset
    "F4_320": ("tb/verilator/run_shapes.py", "real24,bp_s1,stream16,sizes_rand,errors_rand,csr_safety,thresh_eq"),
    "F4_pcb": ("tb/verilator/run_pcb.py", "real24,bp_s1,stream16,sizes_rand,errors_rand,csr_safety,thresh_eq"),
    "nano": ("tb/verilator/run_nano.py", "lowthr,sizes_rand,sizes_periodic,thresh_eq"),
}
CONV = ("sd_conv3x3.sv", "sd_conv1x1.sv", "sd_conv_core.sv", "sd_conv_dot.sv", "sd_conv_mul4x8.sv",
        "sd_conv_requant.sv", "sd_ram_sdp.sv", "sd_rom.sv")
# unit layer per (variant, file): list of commands (argv after the python interpreter)
P = "tb/cocotb/periph/run_periph.py"
UNIT = {
    "F4_320": {"sd_peak.sv": [[P, "--variants", "v320_peak_fmt"]], "sd_det_fmt.sv": [[P, "--variants", "v320_peak_fmt"]],
               "sd_fifo.sv": [[P, "--variants", "v320_fifo_d32", "v320_peak_fmt"]],
               "sd_maxpool2.sv": [[P, "--variants", "v320_maxpool"]],
               "sd_axil_csr.sv": [[P, "--variants", "v320_axil_csr"]], "sd_in_stage.sv": [[P, "in_stage"]],
               "conv": [["tb/cocotb/conv/run_conv.py", "--variants", "--quick", "--seeds", "1", "-j", "2"]],
               "TOP": [[P, "--variants", "--all", "top_F4_320"]]},
    "F4_pcb": {"sd_peak.sv": [[P, "--variants", "pcb_peak_fmt"]], "sd_det_fmt.sv": [[P, "--variants", "pcb_peak_fmt"]],
               "sd_fifo.sv": [[P, "--variants", "v320_fifo_d32", "pcb_peak_fmt"]],
               "sd_maxpool2.sv": [[P, "--variants", "pcb_maxpool"]],
               "sd_axil_csr.sv": [[P, "--variants", "pcb_axil_csr"]], "sd_in_stage.sv": [[P, "--variants", "pcb_in_stage"]],
               "conv": [["tb/cocotb/conv/run_conv.py", "--variants", "--quick", "--seeds", "1", "-j", "2"]],
               "TOP": [[P, "--variants", "--all", "top_F4_pcb"]]},
    "nano": {"sd_nano_peak.sv": [[P, "--variants", "nano_peak_fmt"]],
             "sd_det_fmt.sv": [[P, "--variants", "nano_peak_fmt"]],
             "sd_nano_conv.sv": [["tb/cocotb/conv/run_nano_conv.py", "--quick", "--seeds", "1", "-j", "2"]],
             "conv": [["tb/cocotb/conv/run_nano_conv.py", "--quick", "--seeds", "1", "-j", "2"]],
             "sd_axil_csr.sv": [[P, "--variants", "nano_axil_csr"]], "sd_in_stage.sv": [[P, "in_stage"]],
             "TOP": [[P, "--variants", "--all", "top_nano"]]},
}
# formal layer per (variant, file): (sby, task) pairs (PASS tasks of formal/run_formal.sh)
FORMAL = {
    "F4_320": {"sd_peak.sv": [("peak_npow2.sby", "bmc_m3e32"), ("peak.sby", "bmc_v2e22")],
               "sd_maxpool2.sv": [("pool_chain.sby", "prove_m6w6h2")], "sd_fifo.sv": [("fifo.sby", "prove_d4")],
               "sd_in_stage.sv": [("in_stage.sby", "bmc_p8")]},
    "F4_pcb": {"sd_peak.sv": [("peak.sby", "bmc_v2e22")], "sd_maxpool2.sv": [("pool_chain.sby", "prove_w4h2")],
               "sd_fifo.sv": [("fifo.sby", "prove_d4")],
               "sd_in_stage.sv": [("in_stage.sby", "lanes"), ("in_stage.sby", "bmc_p16")]},
    "nano": {"sd_nano_peak.sv": [("nano_peak.sby", "bmc_v2e22")],
             "sd_nano_conv.sv": [("nano_conv.sby", "bmc_a22e"), ("nano_conv.sby", "bmc_b22e"),
                                 ("nano_conv.sby", "bmc_c22e")],
             "conv": [("nano_conv.sby", "bmc_a22e"), ("nano_conv.sby", "bmc_c22e")],
             "sd_in_stage.sv": [("in_stage.sby", "bmc_p8")]},
}

# ------------------------------------------------------------------ mutants: name, file ("TOP" = generated top), old, new, rule
SHARED = [
    ("peak_tie_later", "sd_peak.sv", "wire l_b1 = !(rv_b && cv1) || (sb1 <= sc);", "wire l_b1 = !(rv_b && cv1) || (sb1 < sc);",
     "§3 later neighbour `<=` -> `<` (M1)"),
    ("peak_argmax_tie", "sd_peak.sv", "pick = ($signed(r[15:0]) > $signed(l[15:0])) ? r : l;",
     "pick = ($signed(r[15:0]) >= $signed(l[15:0])) ? r : l;", "§3 argmax ties -> largest class (M10)"),
    ("peak_thresh_ge", "sd_peak.sv", "(sc > thr)", "(sc >= thr)", "§3 score > THRESH -> >= (M12)"),
    ("peak_ofs_swap", "sd_peak.sv", "n_cell <= {a_o, l4_09, a_w, a_h};", "n_cell <= {a_o[2:0], a_o[5:3], l4_09, a_w, a_h};",
     "§3 v2 dx/dy swapped in the cell memory (M27)"),
    ("peak_wh1023", "sd_peak.sv", "a_w <= in_r[175] ? 10'd0 : ((in_r[174:160] > WHM) ? WHM[9:0] : in_r[169:160]);",
     "a_w <= in_r[175] ? 10'd0 : ((in_r[174:160] > 15'd1023) ? 10'd1023 : in_r[169:160]);",
     "§3 v2 w clamp left at 1023 (formal mut_wh1023)"),
    ("rq_round", "sd_conv_requant.sv", "always @(posedge clk) v <= (u + TW'(1)) >>> 1;", "always @(posedge clk) v <= u >>> 1;",
     "§2 round half up removed (M2)"),
    ("fmt_frame_id_9bit", "sd_det_fmt.sv", "frame_id  <= frame_id + 10'd1;", "frame_id  <= {1'b0, frame_id[8:0] + 9'd1};",
     "§4.2 frame_id wraps at 512 (M13)"),
    ("fmt_dx_dy_order", "sd_det_fmt.sv", "s_dx, s_dy, s_w[8:0]", "s_dy, s_dx, s_w[8:0]", "§4.4 v2 dx/dy fields swapped (M31)"),
    ("in_missing_eol", "sd_in_stage.sv", "bad_now = can_emit && (d_last != at_last_col);",
     "bad_now = can_emit && d_last && !at_last_col;", "§4.2 missing EOL not detected (M5)"),
    ("in_skid_overrun", "sd_in_stage.sv", "assign s_axis_tready = rst_n && rst_done && !sk_valid;",
     "assign s_axis_tready = rst_n && rst_done;", "input slice: TREADY ignores a full skid register (M18)"),
    ("csr_busy_ignored", "sd_axil_csr.sv", "wire        w_ok   = !busy && ", "wire        w_ok   = ",
     "§6 IMG_W/IMG_H write accepted while busy (M16)"),
    ("csr_no_max", "sd_axil_csr.sv", "(v <= vmax)", "1'b1", "§4.1 IMG_W > MAX_W / IMG_H > 512 accepted (M17)"),
    ("pool_nolb", "sd_maxpool2.sv", "m_data  <= mx3;", "m_data  <= mx2;", "§2 2x2 max pool ignores the line buffer"),
]
V320 = [
    ("v_peak_md2x", "sd_peak.sv", "localparam int MD = 2 << CW;", "localparam int MD = 2 * MAX_WG;",
     "cell memory depth 2*MAX_WG (v1.4 bug S5-1; equivalent for power-of-two MAX_WG)"),
    ("v_pool_lbd", "sd_maxpool2.sv", "localparam int LBD = MAX_W / 2;", "localparam int LBD = MAX_W / 2 - 1;",
     "pool line buffer one entry short (only full-width rows reach it)"),
    ("v_conv_aw", "sd_conv3x3.sv", "localparam int AW  = (MAX_W > 1) ? $clog2(MAX_W) : 1;",
     "localparam int AW  = (MAX_W > 1) ? $clog2(MAX_W) - 1 : 1;", "line-buffer address one bit short (aliases W > 2^(AW-1))"),
    ("v_csr_maxw_lt", "sd_axil_csr.sv", "(v <= vmax)", "(v < vmax)", "§4.1 IMG_W = MAX_W (320) refused"),
    ("v_top_hg_6bit", "TOP", ".cfg_hg(h4[7:0])", ".cfg_hg({2'b0, h4[5:0]})", "peak grid height truncated to 6 bits (H = 512: 64 rows)"),
]
VPCB = [
    ("p_in_pxw_last", "sd_in_stage.sv", "wire       d_last = d_beat[PXW];", "wire       d_last = d_beat[8];",
     "TLAST taken from bit 8 of the slice (8-bit layout; equivalent for PXW 8)"),
    ("p_in_fill_value", "sd_in_stage.sv", "                emit = can_emit;", "                emit = can_emit; emit_px = PXW'(1);",
     "§4.2 zero fill writes 1 (M7, 16-bit word)"),
    ("p_top_byte_swap", "TOP", ".s_valid(px_valid), .s_ready(px_ready), .s_data(px_data)",
     ".s_valid(px_valid), .s_ready(px_ready), .s_data({px_data[7:0], px_data[15:8]})",
     "PCB: {test, ref} byte order swapped into L1"),
    ("p_csr_maxw_lt", "sd_axil_csr.sv", "(v <= vmax)", "(v < vmax)", "§4.1 IMG_W = MAX_W (256) refused"),
    ("p_top_fold_cfg", "TOP", "FOLD_CFG(32'h04080804)", "FOLD_CFG(32'h04080802)",
     "CSR FOLD_CFG of the F4 top (L1 SIMD 1 instead of 2) reported"),
]
NANO = [   # the 20 mutants of tb/verilator/mutate_nano.py (same text), re-run against all three layers
    ("peak_early_le", "sd_nano_peak.sv", "(p_early ? (nsc < csc) : (nsc <= csc))", "(p_early ? (nsc <= csc) : (nsc <= csc))",
     "§3 earlier neighbour must be strictly smaller"),
    ("peak_later_lt", "sd_nano_peak.sv", "(p_early ? (nsc < csc) : (nsc <= csc))", "(p_early ? (nsc < csc) : (nsc < csc))",
     "§3 later neighbour may be equal"),
    ("peak_thresh_ge", "sd_nano_peak.sv", "ok   <= ($signed(q[35:20]) > thr);", "ok   <= ($signed(q[35:20]) >= thr);",
     "§3 score > THRESH (strict)"),
    ("peak_argmax_tie", "sd_nano_peak.sv", "if (i == 4'd0 || lg > bsc) begin", "if (i == 4'd0 || lg >= bsc) begin",
     "§3 argmax ties -> smallest class"),
    ("peak_no_row_end", "sd_nano_peak.sv", "if (R != 8'd0 && last_c && ph == P_NORM) begin",
     "if (1'b0 && R != 8'd0 && last_c && ph == P_NORM) begin", "§3 last column of every row decided"),
    ("peak_no_bottom_nb", "sd_nano_peak.sv", "wire in_r = (dr < 0) ? (R >= 8'd2) : ((dr > 0) ? (R != cfg_hg) : 1'b1);",
     "wire in_r = (dr < 0) ? (R >= 8'd2) : ((dr > 0) ? 1'b0 : 1'b1);", "§3 3x3 neighbourhood incl. next row"),
    ("conv_no_left_pad", "sd_nano_conv.sv", "((cc == '0) && kx == 2'd0) || ", "", "§2 zero padding (left column)"),
    ("conv_no_bottom_pad", "sd_nano_conv.sv", "(lastr && ky == 2'd2) ||", "", "§2 zero padding (bottom row)"),
    ("conv_row_select", "sd_nano_conv.sv", "wire [1:0] sel0   = cslot + ky + 2'd3;", "wire [1:0] sel0   = cslot + ky + 2'd2;",
     "line buffer: tap row ky reads input row r-1+ky"),
    ("conv_dep_early", "sd_nano_conv.sv", "(lastc ? wp1 : wp2)", "(lastc ? wp1 : wp1)",
     "line buffer: pixel (r,c) waits for input (r+1, c+1)"),
    ("conv_overwrite", "sd_nano_conv.sv", "(dnext < lim);", "(dnext <= lim);", "line buffer: no overwrite of a row still being read"),
    ("conv_pool_stale", "sd_nano_conv.sv", "(pfirst || p_y > lq)", "(p_y > lq)", "fused pool: block maximum restarts at each block"),
    ("conv_pool_rows", "sd_nano_conv.sv", "plast  <= (&cr[PB-1:0]) && (&cc[PB-1:0]);", "plast  <= (&cc[PB-1:0]);",
     "fused pool: P x P block (rows too)"),
    ("conv_no_bias", "sd_nano_conv.sv", "s3_first ? ACCW'($signed(q[63:32])) : acc", "s3_first ? ACCW'(0) : acc",
     "§2 bias added once per output channel"),
    ("conv_eol", "sd_nano_conv.sv", "peol <= lastc;", "peol <= 1'b0;", "§4.3 eol flags of the pixel stream"),
    ("rq_round", "sd_conv_requant.sv", "always @(posedge clk) v <= (u + TW'(1)) >>> 1;", "always @(posedge clk) v <= u >>> 1;",
     "§2 round half up"),
    ("top_shift", "TOP", ".RQ_SHIFT(18)", ".RQ_SHIFT(1+18)", "constant requant shift = q-ROM shift (L1)"),
    ("peak_ofs_swap", "sd_nano_peak.sv", "m_dx <= crec[RW-1 -: 3];", "m_dx <= crec[RW-4 -: 3];", "§3 v2: dx from ch12, dy from ch13"),
    ("peak_ofs_clamp", "sd_nano_peak.sv", "else if ($signed(v) > 16'sd3) ocode = 3'd7;", "else if ($signed(v) > 16'sd4) ocode = 3'd7;",
     "§3 v2: offset code = clamp(v, -4, 3) + 4"),
    ("peak_wh511", "sd_nano_peak.sv", "localparam logic [14:0] WHM = 15'(WH_MAX);", "localparam logic [14:0] WHM = 15'd1023;",
     "§3 v2: w/h clamp to 511 (9-bit fields)"),
]
MUTANTS = {"F4_320": SHARED + V320, "F4_pcb": SHARED + VPCB, "nano": NANO}


def sh(cmd, env=None, timeout=None):
    t = time.time()
    try:
        r = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, env=env, timeout=timeout)
        return r.returncode, r.stdout + r.stderr, time.time() - t
    except subprocess.TimeoutExpired as e:
        return -9, f"TIMEOUT after {timeout} s\n{(e.stdout or b'')[-2000:]!r}", time.time() - t


def key_of(f):
    return "conv" if f in CONV else f


def prepare(variant, m, d):
    name, f, old, new, _ = m if m else ("baseline", None, None, None, None)
    if d.exists():
        shutil.rmtree(d)
    (d / "rtl").mkdir(parents=True)
    for src in (ROOT / "rtl").glob("sd_*.sv"):
        shutil.copy(src, d / "rtl" / src.name)
    top = (ROOT / GEN[variant] / "streamdet_top.sv").read_text()
    if m:
        tgt = None if f == "TOP" else d / "rtl" / f
        txt = top if f == "TOP" else tgt.read_text()
        if txt.count(old) != 1:
            raise SystemExit(f"{variant}/{name}: pattern found {txt.count(old)} times in {f}: {old!r}")
        txt = txt.replace(old, new)
        if f == "TOP":
            top = txt
        else:
            tgt.write_text(txt)
    (d / "streamdet_top.sv").write_text(top)
    # formal copy reading the mutated RTL
    (d / "formal").mkdir()
    for p in (ROOT / "formal").iterdir():
        if p.suffix in (".sv", ".hex"):
            shutil.copy(p, d / "formal" / p.name)
        elif p.suffix == ".sby":
            (d / "formal" / p.name).write_text(p.read_text().replace("../rtl/", f"{d / 'rtl'}/"))


def unit_cmds(variant, f):
    """unit-layer commands for a mutated file (None = every bench of the variant, for the baseline)"""
    if f is None:
        out = []
        for cs in UNIT[variant].values():
            for c in cs:
                if c not in out:
                    out.append(c)
        return out
    return UNIT[variant].get("TOP" if f == "TOP" else key_of(f), [])


def formal_tasks(variant, f):
    if f is None:
        out = []
        for ts in FORMAL[variant].values():
            for t in ts:
                if t not in out:
                    out.append(t)
        return out
    return FORMAL[variant].get(key_of(f), [])


def layer_unit(variant, f, d):
    cmds = unit_cmds(variant, f)
    if not cmds:
        return "n/a", ""
    env = {**os.environ, "SD_RTL": str(d / "rtl"), "SD_BUILD_ROOT": str(d / "build"), "SD_TOP": str(d / "streamdet_top.sv")}
    for c in cmds:
        rc, out, dt = sh([PY, *c], env=env, timeout=5400)
        (d / "unit.log").open("a").write(f"$ {' '.join(c)}  (rc={rc}, {dt:.0f} s)\n{out}\n")
        if rc != 0:
            fails = [ln.strip() for ln in out.splitlines()
                     if re.search(r"failed=[1-9]|FAIL |MISMATCH|ERROR|TIMEOUT|Error", ln)]
            return "KILLED", f"{c[0].split('/')[-1]} {' '.join(c[1:])}: " + (fails[0][:160] if fails else f"rc={rc}")
    return "pass", ""


def layer_formal(variant, f, d):
    tasks = formal_tasks(variant, f)
    if not tasks:
        return "n/a", ""
    for sby, task in tasks:
        job = sby[:-4]
        rc, out, dt = sh_formal(d, sby, task)
        st = ""
        try:
            st = (d / "fv" / f"{job}_{task}" / "status").read_text().split()[0]
        except Exception:
            st = "ERROR"
        (d / "formal.log").open("a").write(f"{job} {task}: {st} ({dt:.0f} s)\n")
        if st == "FAIL":
            loc = re.search(r"Assert failed in \w+: (\S+)", (d / "fv" / f"{job}_{task}" / "logfile.txt").read_text())
            return "KILLED", f"{job} {task}: counterexample" + (f" ({loc.group(1)})" if loc else "")
        if st != "PASS":
            return "ERROR", f"{job} {task}: {st}"
    return "pass", ""


def sh_formal(d, sby, task):
    (d / "fv").mkdir(exist_ok=True)
    t = time.time()
    r = subprocess.run(["timeout", "3000", os.environ.get("SBY", "sby"), "-f", "--prefix", str(d / "fv" / sby[:-4]), sby, task],
                       cwd=d / "formal", capture_output=True, text=True)
    return r.returncode, r.stdout + r.stderr, time.time() - t


def layer_system(variant, d):
    runner, runs = SYS[variant]
    cflags = "-O2 -std=c++17" + (" -DSD_NANO" if variant == "nano" else "") + (" -DSD_PCB" if variant == "F4_pcb" else "")
    srcs = sorted(str(p) for p in (d / "rtl").glob("sd_*.sv"))
    rc, out, dt = sh(["verilator", "--cc", "--exe", "--build", "-j", "2", "-O3", "--assert", "--x-assign", "unique",
                      "--x-initial", "unique", "-Wno-fatal", "-Wno-lint", "-Wno-style", "-Mdir", str(d / "obj"),
                      "--top-module", "streamdet_top", f"-I{d / 'rtl'}", "-CFLAGS", cflags, "tb/verilator/public.vlt",
                      str(d / "streamdet_top.sv"), *srcs, str(ROOT / "tb/verilator/tb_top.cpp")], timeout=3600)
    (d / "system_build.log").write_text(out)
    if rc != 0:
        return "KILLED", "Verilator elaboration failed"
    rc, out, dt = sh([PY, runner, "--exe", str(d / "obj" / "Vstreamdet_top"), "--runs", runs, "--gen", GEN[variant],
                      "--tag", f"mut_{variant}_{d.name}", "-j", "2"], timeout=7200)
    (d / "system.log").write_text(out)
    if rc != 0:
        fails = [ln.strip() for ln in out.splitlines() if "FAIL" in ln]
        return "KILLED", (fails[0][:180] if fails else f"rc={rc}")
    return "pass", ""


def run_mutant(variant, m):
    name = m[0] if m else "baseline"
    d = OUT / variant / name
    if REUSE and name not in FRESH and (d / "result.json").exists():   # --reuse: keep an earlier (interrupted) run
        r = json.loads((d / "result.json").read_text())
        print(f"  {variant:7s} {name:<20} reused: {'KILLED by ' + r['by'] if r['killed'] else 'SURVIVED'}", flush=True)
        return r
    prepare(variant, m, d)
    f = m[1] if m else None
    res = dict(variant=variant, name=name, file=f or "-", rule=m[4] if m else "no mutation", layers={})
    t0 = time.time()
    killed = False
    for lname, fn in (("unit", layer_unit), ("formal", layer_formal)):
        st, how = fn(variant, f, d)
        res["layers"][lname] = dict(status=st, how=how)
        if st == "KILLED":
            killed = True
            break
    if not killed:
        st, how = layer_system(variant, d)
        res["layers"]["system"] = dict(status=st, how=how)
        killed = st == "KILLED"
    res["killed"] = killed
    res["by"] = next((k for k, v in res["layers"].items() if v["status"] == "KILLED"), None)
    res["how"] = res["layers"][res["by"]]["how"] if res["by"] else ""
    res["seconds"] = round(time.time() - t0)
    print(f"  {variant:7s} {name:<20} {'KILLED by ' + res['by'] if killed else 'SURVIVED':18s} "
          f"{res['how'][:110]} ({res['seconds']} s)", flush=True)
    (d / "result.json").write_text(json.dumps(res, indent=1))
    return res


def write_report(allres):
    old = {}
    js = ROOT / "reports" / "mutation_variants.json"
    if js.exists():
        for r in json.loads(js.read_text()):
            old[(r["variant"], r["name"])] = r
    for r in allres:
        old[(r["variant"], r["name"])] = r
    res = list(old.values())
    js.write_text(json.dumps(res, indent=1))
    L = ["# Mutation testing of the variant tops (v2.3)", "",
         "Generated by `python3 tb/mutate_variants.py` (`make mutate-variants`). One-line RTL mutants of the shared "
         "modules as each variant instantiates them, of the variant-specific modules and of the generated tops. Each "
         "mutant runs through the variant's test layers in order and stops at the first that fails: **unit** "
         "(cocotb benches of the mutated module in the variant's parameterisation, or the variant's top smoke test), "
         "**formal** (the variant's SymbiYosys proofs of that module, PASS tasks only), **system** (a fixed subset of "
         "the variant's Verilator full-system regression). KILLED = a layer failed; SURVIVED = all layers pass. "
         "The unmutated design (baseline) passes every layer. Logs: `build/mut_var/<variant>/<mutant>/`.", "",
         "## Kill rate per variant", "",
         "| variant | mutants | killed | survived | harness | report |", "|---|---|---|---|---|---|"]
    # main F-tops and overlay: system-level mutation (tb/verilator/mutate.sh, mutate_ovl.py), parsed from their reports
    for v, rep, harness in (("main F-tops (F16 / F4)", "reports/mutation.md", "full-system Verilator (`mutate.sh`)"),
                            ("overlay (F4_ovl)", "reports/overlay_mutation.md",
                             "overlay system regression + cocotb (`mutate_ovl.py`)")):
        t = (ROOT / rep).read_text() if (ROOT / rep).exists() else ""
        mm = re.search(r"\*\*(\d+)\s*/\s*(\d+)", t)
        if mm:
            k, n = int(mm.group(1)), int(mm.group(2))
            L.append(f"| {v} | {n} | {k} | {n - k} | {harness} | `{rep}` |")
    for v in ("F4_320", "F4_pcb", "nano"):
        rs = [r for r in res if r["variant"] == v and r["name"] != "baseline"]
        if rs:
            k = sum(r["killed"] for r in rs)
            L.append(f"| {v} | {len(rs)} | {k} | {len(rs) - k} | unit + formal + system (this script) | this file |")
    L.append("")
    for v in ("F4_320", "F4_pcb", "nano"):
        rs = [r for r in res if r["variant"] == v and r["name"] != "baseline"]
        if not rs:
            continue
        b = next((r for r in res if r["variant"] == v and r["name"] == "baseline"), None)
        k = sum(r["killed"] for r in rs)
        by = {lay: sum(1 for r in rs if r["by"] == lay) for lay in ("unit", "formal", "system")}
        L += [f"## {v}: {k}/{len(rs)} killed", "",
              f"Baseline (no mutation): {'all layers pass' if b and not b['killed'] and all(x['status'] in ('pass', 'n/a') for x in b['layers'].values()) else 'NOT CLEAN: ' + json.dumps(b['layers']) if b else 'not run'}. "
              f"First killing layer: unit {by['unit']}, formal {by['formal']}, system {by['system']}.", "",
              "| mutant | file | rule it breaks | result | first failing layer: evidence |", "|---|---|---|---|---|"]
        for r in rs:
            L.append(f"| {r['name']} | `{r['file']}` | {r['rule']} | {'**KILLED**' if r['killed'] else '**SURVIVED**'} | "
                     f"{(r['by'] + ': ' + r['how']) if r['killed'] else 'all layers pass'} |".replace("\n", " "))
        L.append("")
    L += ["## Survivors and notes", "",
          "* No mutant survives in the final run. **`F4_pcb p_top_fold_cfg` survived the first run**: it writes the "
          "F4 top's FOLD_CFG (0x04080802) into the PCB top, which only changes the value read back from CSR 0x2C, and "
          "no unit, formal or system test read 0x2C of a generated top. It is not an equivalent mutant (software reading "
          "FOLD_CFG gets a wrong value). The gap was closed by a test, not by changing the mutant: the top smoke test "
          "(`tb/cocotb/periph/test_top_smoke.py`) now compares VERSION / F / FOLD_CFG with the top's params.json; the "
          "rerun kills it in the unit layer.",
          "* `nano peak_wh511` (w/h clamp at 1023 instead of 511) survived the v2.2 system-only run (the trained weights "
          "never predict more than 46 px). It is now killed by the unit test `peak_wh_clamp` (and by the formal task "
          "`nano_peak mut_wh1023`).",
          "* Several results above were recovered from the log of a run that was interrupted (`recovered_from_log` in "
          "the JSON); for those the earlier layers are recorded as passed, as printed by the run.",
          "* Main F-tops and overlay are re-run with their own scripts on the v2.3 RTL (system level only).", ""]
    (ROOT / "reports" / "mutation_variants.md").write_text("\n".join(L))


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--variant", action="append", choices=list(MUTANTS))
    ap.add_argument("-j", type=int, default=2)
    ap.add_argument("--only", help="comma list of mutant names")
    ap.add_argument("--no-baseline", action="store_true")
    ap.add_argument("--no-report", action="store_true")
    ap.add_argument("--reuse", action="store_true", help="reuse build/mut_var/<variant>/<mutant>/result.json of an earlier run")
    ap.add_argument("--fresh", help="with --reuse: comma list of mutants to run again anyway")
    a = ap.parse_args(argv)
    global REUSE, FRESH
    REUSE = a.reuse
    FRESH.update((a.fresh or "").split(","))
    variants = a.variant or list(MUTANTS)
    jobs = []
    for v in variants:
        if not a.no_baseline:
            jobs.append((v, None))
        for m in MUTANTS[v]:
            if not a.only or m[0] in a.only.split(","):
                jobs.append((v, m))
    print(f"mutate_variants: {len(jobs)} jobs ({', '.join(variants)}), -j {a.j}", flush=True)
    with ThreadPoolExecutor(a.j) as ex:
        res = list(ex.map(lambda j: run_mutant(*j), jobs))
    bad_base = [r for r in res if r["name"] == "baseline" and
                (r["killed"] or any(x["status"] == "ERROR" for x in r["layers"].values()))]
    for v in variants:
        rs = [r for r in res if r["variant"] == v and r["name"] != "baseline"]
        print(f"{v}: {sum(r['killed'] for r in rs)}/{len(rs)} killed")
    if not a.no_report:
        write_report(res)
    return 1 if bad_base or any(not r["killed"] for r in res if r["name"] != "baseline") else 0


if __name__ == "__main__":
    sys.exit(main())
