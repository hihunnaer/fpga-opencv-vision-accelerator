#!/usr/bin/env python3
"""Mutation test of the flash-array glue (rtl/dtof_flash_top.sv, stretch 4).

Each mutant is a one-line change of dtof_flash_top.sv (lane wiring, output join, read-lane select). It is
built as the FLASH_P = 4 Verilator harness (tb/verilator/flash_harness.cpp, dtof_chk bound into every lane)
and run on a few build/flash4 cases with seeds 0 and 1 (seed 1: independent per-lane gaps and stalls).
A mutant is killed by "data" (a depth / debug-hist word or the raster order differs from the golden),
"violation" (harness / dtof_chk / read-back check, no data mismatch), or "crash/timeout"; else it survives.
The unmutated design must pass the same runs. Writes reports/json/mutation_flash.json; exit 1 if a mutant
survives or one that is required to be killed by data is not.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import run_flash  # noqa: E402

P = 4
CASES = ("multiframe/m00", "bulk/b00_b0p05_n1000", "pileup/p_sweep")
SEEDS = (0, 1)
# (id, description, old, new, must be killed by data; None = equivalent for the column-interleaved stimulus:
#  every lane's SOF pixel and its lane-local EOL pixel are on the same P-wide beat by construction, so permuting
#  the TUSER or TLAST lanes changes no output bit here (a gap of the stimulus, not of the design); such a mutant is reported, not required, and is refuted by formal/flash.sby prove_glue4 (G2))
MUTANTS = [
    ("join_off", "output join removed: every lane pops when TREADY", "assign d_ready[k] = m_axis_depth_tready && (&d_valid);",
     "assign d_ready[k] = m_axis_depth_tready;", True),
    ("valid_l0", "P-wide TVALID from lane 0 only", "assign m_axis_depth_tvalid = &d_valid;",
     "assign m_axis_depth_tvalid = d_valid[0];", True),
    ("in_swap", "lane k gets the TDATA of lane k+1", ".s_axis_evt_tdata(s_axis_evt_tdata[16*k +: 16])",
     ".s_axis_evt_tdata(s_axis_evt_tdata[16*((k+1)%FLASH_P) +: 16])", True),
    ("last_l0", "every lane uses lane 0's TLAST", ".s_axis_evt_tlast(s_axis_evt_tlast[k])",
     ".s_axis_evt_tlast(s_axis_evt_tlast[0])", True),
    ("out_rev", "output lanes in reverse order", ".m_axis_depth_tdata(m_axis_depth_tdata[32*k +: 32])",
     ".m_axis_depth_tdata(m_axis_depth_tdata[32*(FLASH_P-1-k) +: 32])", True),
    ("user_rev", "TUSER lanes in reverse order", ".m_axis_depth_tuser(m_axis_depth_tuser[k])",
     ".m_axis_depth_tuser(m_axis_depth_tuser[FLASH_P-1-k])", None),
    ("tlast_rev", "TLAST lanes in reverse order", ".m_axis_depth_tlast(m_axis_depth_tlast[k])",
     ".m_axis_depth_tlast(m_axis_depth_tlast[FLASH_P-1-k])", None),
    ("hready_sw", "lane k's hist uses lane k+1's TREADY", ".m_axis_hist_tready(m_axis_hist_tready[k])",
     ".m_axis_hist_tready(m_axis_hist_tready[(k+1)%FLASH_P])", True),
    ("rsel_live", "read data selected by the live ARADDR, not the one captured at the AR handshake",
     "assign s_axil_rdata   = rdata[32*rsel_q +: 32];", "assign s_axil_rdata   = rdata[32*rsel +: 32];", False),
    ("rsel_l0", "reads always return lane 0", "else if (s_axil_arvalid && s_axil_arready) rsel_q <= rsel;",
     "else if (s_axil_arvalid && s_axil_arready) rsel_q <= '0;", False),
]


def build(src_dir, obj):
    rtl = sorted(os.path.join(src_dir, f) for f in os.listdir(src_dir) if f.endswith(".sv") and "wrapper" not in f)
    cmd = (["verilator", "--cc", "--exe", "--build", "-j", "2", "--x-assign", "fast", "--x-initial", "fast",
            "-Wno-fatal", "-Wno-lint", "-Wno-style", "--top-module", "dtof_flash_top", "-GLOG2B_P=10",
            f"-GFLASH_P={P}", f"-I{src_dir}", "-O3", "-DSIM_ASSERT", "--assert", "-Mdir", obj, "-o", "harness",
            "-CFLAGS", f"-O2 -DFLASH_P={P}"] + rtl +
           [os.path.join(ROOT, "tb/verilator/dtof_chk.sv"), os.path.join(ROOT, "tb/verilator/flash_harness.cpp")])
    r = subprocess.run(cmd, capture_output=True, text=True)
    return r.returncode == 0, (r.stdout + r.stderr)[-1500:]


def evaluate(harness, man, tag="ref"):
    cs = [c for c in man["cases"] if f"{c['set']}/{c['name']}" in CASES]
    assert len(cs) == len(CASES), "mutation cases missing from build/flash4"
    outdir = os.path.join(ROOT, "build", "flash_mut_out", tag)
    os.makedirs(outdir, exist_ok=True)
    rs = [run_flash.run_one((P, harness, c, s, outdir)) for c in cs for s in SEEDS]
    data = sum(r["word_mismatch"] + r["hist_mismatch"] + r["raster_mismatch"] for r in rs)
    viol = sum(r["violations"] or 0 for r in rs if r["violations"] and r["violations"] > 0)
    crash = sum(r["rc"] not in (0, 1) or r["violations"] == -1 for r in rs)
    return dict(runs=len(rs), all_pass=all(r["pass"] for r in rs), data_mismatch=data, violations=viol,
                crash=crash)


def main():
    man = json.load(open(os.path.join(ROOT, "build", "flash4", "manifest.json")))
    src = open(os.path.join(ROOT, "rtl", "dtof_flash_top.sv")).read()
    base = os.path.join(ROOT, "build", "flash_mut")
    os.makedirs(base, exist_ok=True)
    out = dict(block="dtof_flash_top (FLASH_P = 4)", cases=list(CASES), seeds=list(SEEDS), mutants=[])
    def src_copy(text):
        d = tempfile.mkdtemp(dir=base)
        for f in os.listdir(os.path.join(ROOT, "rtl")):
            if f.endswith(".sv"):
                shutil.copy(os.path.join(ROOT, "rtl", f), d)
        open(os.path.join(d, "dtof_flash_top.sv"), "w").write(text)
        return d

    def one(mut):
        mid, desc, old, new, need_data = mut
        assert src.count(old) == 1, f"mutant {mid}: pattern not found exactly once"
        d = src_copy(src.replace(old, new))
        obj = os.path.join(base, f"obj_{mid}")
        try:
            ok, _ = build(d, obj)
            if not ok:
                m = dict(id=mid, desc=desc, killed=True, kill="build error", need_data=need_data)
            else:
                e = evaluate(os.path.join(obj, "harness"), man, mid)
                kill = ("data" if e["data_mismatch"] else "violation" if e["violations"] else
                        "crash/timeout" if e["crash"] or not e["all_pass"] else None)
                m = dict(id=mid, desc=desc, killed=kill is not None, kill=kill, need_data=need_data, **e)
        finally:
            shutil.rmtree(d, ignore_errors=True)
            shutil.rmtree(obj, ignore_errors=True)
        m["sim_equivalent"] = need_data is None
        m["ok"] = m["sim_equivalent"] or (m["killed"] and (m["kill"] == "data" or not need_data))
        print(f"{mid:10s} killed={m['killed']} by {m['kill']}  ({desc})", flush=True)
        return m

    d = src_copy(src)
    try:
        ok, log = build(d, os.path.join(base, "obj_ref"))
        ref = evaluate(os.path.join(base, "obj_ref", "harness"), man) if ok else dict(all_pass=False, log=log)
    finally:
        shutil.rmtree(d, ignore_errors=True)
    out["reference"] = ref
    print("reference:", ref)
    with ThreadPoolExecutor(3) as ex:
        out["mutants"] = list(ex.map(one, MUTANTS))
    ms = out["mutants"]
    out.update(n=len(ms), killed=sum(m["killed"] for m in ms), killed_by_data=sum(m["kill"] == "data" for m in ms),
               required_data=sum(bool(m["need_data"]) for m in ms),
               sim_equivalent=[m["id"] for m in ms if m["sim_equivalent"]],
               killed_non_equivalent=f'{sum(m["killed"] for m in ms if not m["sim_equivalent"])}/'
                                     f'{sum(not m["sim_equivalent"] for m in ms)}')
    out["pass"] = bool(out["reference"].get("all_pass")) and all(m["ok"] for m in ms)
    os.makedirs(os.path.join(ROOT, "reports", "json"), exist_ok=True)
    json.dump(out, open(os.path.join(ROOT, "reports", "json", "mutation_flash.json"), "w"), indent=1)
    print(f"mutation_flash: {out['killed_non_equivalent']} non-equivalent killed ({out['killed_by_data']} by data "
          f"mismatch), sim-equivalent: {out['sim_equivalent']}; "
          f"pass={out['pass']}")
    return 0 if out["pass"] else 1


if __name__ == "__main__":
    sys.exit(main())
