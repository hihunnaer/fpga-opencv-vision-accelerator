#!/usr/bin/env python3
"""Run the flash-array formal tasks (formal/flash.sby) and formal mutants of the glue.

  prove_glue4 / prove_glue3  UNBOUNDED (k-induction) glue properties G1-G5, lanes abstracted (flash_lane_stub.sv)
  bmc_lanes                  BOUNDED (abc bmc3, depth FLASH_FV_BMC_DEPTH [62]) per-lane framing L1-L4 + G3 with two
                             real dtof_top lanes (LOG2B_P = 4, COATES_P = 0, data path cut, no AXI-Lite writes)
  reach_lanes                witness search (abc bmc3, depth [72]): a P-wide beat with TUSER in both lanes must be
                             reachable (sby FAIL of the negated cover = PASS, reported with its step)
Glue mutants (same as tb/verilator/mutate_flash.py, applied to a copy of rtl/dtof_flash_top.sv): prove_glue4 must
FAIL for each. Writes reports/json/formal_flash.json and reports/formal_flash.log; exit 1 on any failure.
"""
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
SBY = ROOT / "tools" / "sby" / "bin" / "sby"
sys.path.insert(0, str(ROOT / "tb" / "verilator"))
from mutate_flash import MUTANTS  # noqa: E402

BMC_DEPTH = int(os.environ.get("FLASH_FV_BMC_DEPTH", "62"))
REACH_DEPTH = int(os.environ.get("FLASH_FV_REACH_DEPTH", "72"))
TIMEOUT = int(os.environ.get("FLASH_FV_TO", "2400"))


def gen_sby(dst, rtl_dir=None):
    t = (HERE / "flash.sby").read_text()
    t = t.replace("bmc_lanes: depth 62", f"bmc_lanes: depth {BMC_DEPTH}").replace(
        "reach_lanes: depth 72", f"reach_lanes: depth {REACH_DEPTH}")
    if rtl_dir:
        t = t.replace("../rtl/dtof_flash_top.sv", str(rtl_dir / "dtof_flash_top.sv"))
        t = t.replace("flash_fv.sv\nflash_lane_stub.sv", f"{HERE}/flash_fv.sv\n{HERE}/flash_lane_stub.sv")
        t = re.sub(r"\n\.\./rtl/", f"\n{ROOT}/rtl/", t)
    dst.write_text(t)


def sby_env():
    # sby / yosys-smtbmc need the system Python (click, yosys modules): drop the venv the Makefile puts on PATH
    env = dict(os.environ)
    venv = str(ROOT / ".venv")
    env["PATH"] = os.pathsep.join(d for d in env.get("PATH", "").split(os.pathsep) if not d.startswith(venv))
    env.pop("VIRTUAL_ENV", None)
    return env


def run(sbyfile, task, workdir):
    t0 = time.time()
    p = subprocess.Popen([str(SBY), "-f", "-d", str(workdir), str(sbyfile), task], stdout=subprocess.PIPE,
                         stderr=subprocess.STDOUT, text=True, cwd=str(sbyfile.parent), env=sby_env(),
                         start_new_session=True)
    try:
        out, _ = p.communicate(timeout=TIMEOUT)
    except subprocess.TimeoutExpired:
        os.killpg(p.pid, signal.SIGKILL)
        out, _ = p.communicate()
        out = (out or "") + "\nTIMEOUT"
    st = "TIMEOUT" if out.endswith("TIMEOUT") else ("PASS" if "DONE (PASS" in out else
                                                    "FAIL" if "DONE (FAIL" in out else "ERROR")
    step = None
    m = re.findall(r"Assert failed.*?step (\d+)|failed assertion .* in step (\d+)", out)
    if m:
        step = int([x for x in m[-1] if x][0])
    frames = re.findall(r"engine_0: (\d+) \+ :", out)
    return dict(task=task, status=st, wall_s=round(time.time() - t0, 1), fail_step=step,
                abc_frames=int(frames[-1]) + 1 if frames else None), out


def main():
    gen = HERE / ".flash_run.sby"
    gen_sby(gen)
    res = dict(block="rtl/dtof_flash_top.sv (flash-array glue, stretch 4)", harness="formal/flash.sby + flash_fv.sv",
               tasks={}, mutants=[])
    log = []
    with ThreadPoolExecutor(4) as ex:
        futs = {t: ex.submit(run, gen, t, HERE / f"flash_{t}") for t in
                ("prove_glue4", "prove_glue3", "bmc_lanes", "reach_lanes")}
        for t, f in futs.items():
            r, out = f.result()
            res["tasks"][t] = r
            log.append(f"==== {t}: {json.dumps(r)}\n" + "\n".join(l for l in out.splitlines() if "summary" in l or "DONE" in l))
    tk = res["tasks"]
    tk["prove_glue4"]["kind"] = tk["prove_glue3"]["kind"] = "unbounded (k-induction), lanes abstracted"
    tk["bmc_lanes"]["kind"] = f"bounded, depth {BMC_DEPTH}, 2 real lanes"
    tk["reach_lanes"]["kind"] = "witness search (FAIL expected)"
    # the reach FAIL must come from the witness assertion (FV_REACH) and nothing else
    fv = (HERE / "flash_fv.sv").read_text().splitlines()
    wline = next(i + 1 for i, l in enumerate(fv) if "assert (!(d_valid && m_axis_depth_tready && &d_user))" in l)
    rlog = next((x for x in log if x.startswith("==== reach_lanes")), "")
    failed = re.findall(r"failed assertion \S+ at flash_fv\.sv:(\d+)\.", rlog)
    tk["reach_lanes"]["failed_lines"] = sorted(set(int(x) for x in failed))
    tk["reach_lanes"]["witness_line"] = wline
    tk["reach_lanes"]["reached"] = (tk["reach_lanes"]["status"] == "FAIL" and bool(failed)
                                    and all(int(x) == wline for x in failed))
    tk["reach_lanes"]["cover_step"] = tk["reach_lanes"]["fail_step"]
    # formal mutants of the glue (prove_glue4 must fail)
    mdir = HERE / "flash_mut"
    shutil.rmtree(mdir, ignore_errors=True)
    mdir.mkdir()
    src = (ROOT / "rtl" / "dtof_flash_top.sv").read_text()
    for mid, desc, old, new, _ in MUTANTS:
        d = mdir / mid
        d.mkdir()
        (d / "dtof_flash_top.sv").write_text(src.replace(old, new))
        sby = d / "flash.sby"
        gen_sby(sby, rtl_dir=d)
        r, out = run(sby, "prove_glue4", d / "work")
        killed = r["status"] == "FAIL"
        res["mutants"].append(dict(id=mid, desc=desc, status=r["status"], killed=killed))
        log.append(f"==== mutant {mid}: {r['status']}")
    shutil.rmtree(mdir, ignore_errors=True)
    for t in tk:
        shutil.rmtree(HERE / f"flash_{t}", ignore_errors=True)
    gen.unlink()
    ms = res["mutants"]
    res["mutants_killed"] = f"{sum(m['killed'] for m in ms)}/{len(ms)}"
    res["pass"] = (tk["prove_glue4"]["status"] == "PASS" and tk["prove_glue3"]["status"] == "PASS"
                   and tk["bmc_lanes"]["status"] == "PASS" and tk["reach_lanes"]["reached"]
                   and all(m["killed"] for m in ms))
    res["honesty"] = ("G1-G5 (join, per-lane order, P-wide hold, read routing, lane routing) are proven UNBOUNDED for FLASH_P = 3 "
                      "and 4 with abstract lanes (assumed to obey the stream rules proven for dtof_top in "
                      "formal/dtof_streams.sby). Per-lane framing through the join with REAL lanes (L1-L4) is only "
                      f"BOUNDED: FLASH_P = 2, B = 16, {BMC_DEPTH} steps, in which only the first P-wide beat (beat 0, step 58) "
                      "is reachable, so L3 is exercised only with TLAST = 0 (W = 32, no register writes); data path cut. "
                      "G4's lane agreement holds by construction of the stub and its lane select restates the RTL "
                      "expression. Depth values are covered by the bit-exact simulation, not by formal.")
    (ROOT / "reports" / "json").mkdir(parents=True, exist_ok=True)
    (ROOT / "reports" / "json" / "formal_flash.json").write_text(json.dumps(res, indent=1))
    (ROOT / "reports" / "formal_flash.log").write_text("\n".join(log) + "\n")
    print(json.dumps({k: (v["status"], v["wall_s"]) for k, v in tk.items()}), "mutants", res["mutants_killed"],
          "pass", res["pass"])
    return 0 if res["pass"] else 1


if __name__ == "__main__":
    sys.exit(main())
