#!/usr/bin/env python3
"""Run the dtof_top stream/bus protocol SymbiYosys tasks (formal/dtof_streams.sby).

Merges key "streams" into reports/json/formal.json (other keys, e.g. "hist_unit", are kept) and
writes reports/formal_streams.log.

Pass rule (`required_ok` in the json, exit status): every task that ran must PASS, and the required
tasks (REQUIRED: the unbounded `prove` (PROTO), the unbounded `prove_framing` (PROTO + FRAMING),
`cover` and `reach_c2` at COATES_P = 0, and the same set at COATES_P = 1 = the default build:
`prove_coates`, `prove_framing_c`, `bmc_c`, `cover_c`, `reach_c2_c`) must have run. TIMEOUT / UNKNOWN is not accepted for any task. Every cover
must be reached (no allow-list): `cover` (smtbmc) reaches C1, C3-C9 (sby FAIL if one is unreached);
C2, the second depth beat at step 77, is found by `reach_c2` (abc bmc3 on the negated cover: its sby
FAIL is the witness and is reported as PASS with the step; an sby PASS = not reached = FAIL).

Not run by default (listed under "not_run" in the json; run via STREAMS_FV_TASKS or arguments):
prove_nounr / bmc_nounr (plain `smtbmc z3`, which stalls on this model) and bmc_deep (abc bmc3 to
depth 100 = 3 depth beats; superseded by prove_framing and far over the time budget).

Tasks run in parallel (STREAMS_FV_JOBS, default 4), so the wall time is about the slowest task.

Environment (defaults in brackets):
  STREAMS_FV_TASKS        task list [DEFAULT_TASKS below]
  STREAMS_FV_PFC_TO       [2400] s prove_framing_c; STREAMS_FV_COVER_C_DEPTH [80], STREAMS_FV_REACH_C_DEPTH [110]
  STREAMS_FV_PF_DEPTH     [24]  STREAMS_FV_PF_TO     [1200] s  prove_framing (k of the k-induction)
  STREAMS_FV_DEEP_DEPTH   [100] STREAMS_FV_DEEP_TO   [3600] s  abc bmc3, >= 3 depth beats
  STREAMS_FV_BMC_DEPTH    [42]  STREAMS_FV_BMC_TO    [900] s   smtbmc --unroll z3
  STREAMS_FV_ABC_DEPTH    [64]  STREAMS_FV_ABC_TO    [900] s   abc bmc3
  STREAMS_FV_COVER_DEPTH  [64]  STREAMS_FV_COVER_TO  [1800] s  (also the reach_c2 limit)
  STREAMS_FV_REACH_DEPTH  [100]
  STREAMS_FV_PROVE_DEPTH  [4]   STREAMS_FV_PROVE_TO  [300] s   (k of the k-induction)
                                STREAMS_FV_NOUNR_TO  [120] s   (prove_nounr / bmc_nounr)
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
SBYFILE = HERE / "dtof_streams.sby"
GENFILE = HERE / ".dtof_streams_run.sby"     # SBYFILE with the depths from the environment
FVSRC = HERE / "dtof_streams_fv.sv"


def env_int(name, default):
    return int(os.environ.get(name, str(default)))


DEPTH = {
    "prove": env_int("STREAMS_FV_PROVE_DEPTH", 4),
    "prove_coates": env_int("STREAMS_FV_PROVE_DEPTH", 4),
    "prove_framing_c": env_int("STREAMS_FV_PF_DEPTH", 24),
    "bmc_c": env_int("STREAMS_FV_BMC_DEPTH", 42),
    "bmc_abc_c": env_int("STREAMS_FV_ABC_C_DEPTH", 72),
    "cover_c": env_int("STREAMS_FV_COVER_C_DEPTH", 80),
    "prove_fourier": env_int("STREAMS_FV_PROVE_DEPTH", 4),
    "prove_framing_f": env_int("STREAMS_FV_PF_DEPTH", 24),
    "bmc_f": env_int("STREAMS_FV_BMC_DEPTH", 42),
    "cover_f": env_int("STREAMS_FV_COVER_DEPTH", 64),
    "bmc_abc_f": env_int("STREAMS_FV_ABC_F_DEPTH", 72),
    "reach_fpush_f": env_int("STREAMS_FV_REACH_F_DEPTH", 230),
    "reach_c2_c": env_int("STREAMS_FV_REACH_C_DEPTH", 110),
    "prove_nounr": env_int("STREAMS_FV_PROVE_DEPTH", 4),
    "prove_framing": env_int("STREAMS_FV_PF_DEPTH", 24),
    "bmc": env_int("STREAMS_FV_BMC_DEPTH", 42),
    "bmc_nounr": env_int("STREAMS_FV_BMC_DEPTH", 42),
    "bmc_abc": env_int("STREAMS_FV_ABC_DEPTH", 64),
    "bmc_deep": env_int("STREAMS_FV_DEEP_DEPTH", 100),
    "cover": env_int("STREAMS_FV_COVER_DEPTH", 64),
    "reach_c2": env_int("STREAMS_FV_REACH_DEPTH", 100),
    "prove_x4": env_int("STREAMS_FV_PROVE_DEPTH", 4),
    "prove_t2": env_int("STREAMS_FV_PROVE_DEPTH", 4),
    "bmc_abc_x4": env_int("STREAMS_FV_ABC_X4_DEPTH", 46),
    "bmc_abc_t2": env_int("STREAMS_FV_ABC_T2_DEPTH", 80),
    "reach_t2c_t2": env_int("STREAMS_FV_REACH_T2_DEPTH", 86),
    "cover_x4": env_int("STREAMS_FV_COVER_X4_DEPTH", 40),
    "reach_t2a_x4": env_int("STREAMS_FV_REACH_X4_DEPTH", 60),
    "reach_t2b_x4": env_int("STREAMS_FV_REACH_X4_DEPTH", 60),
}
# task -> (wall-clock limit [s], what it is)
TASKS = {
    "prove":       (env_int("STREAMS_FV_PROVE_TO", 300),
                    "unbounded, k-induction, smtbmc --unroll z3; PROTO + INV, reset free"),
    "prove_coates": (env_int("STREAMS_FV_PROVE_TO", 300),
                     "COATES_P = 1 (default build): unbounded, k-induction, smtbmc --unroll z3; PROTO + INV, "
                     "reset free"),
    "prove_framing_c": (env_int("STREAMS_FV_PFC_TO", 2400),
                        "COATES_P = 1 (default build): unbounded, k-induction (k=24), smtbmc --unroll z3; "
                        "PROTO + INV + FRAMING + FINV incl. the coates_unit event-chain invariants, reset free"),
    "bmc_c": (env_int("STREAMS_FV_BMC_TO", 900),
              "COATES_P = 1: bounded, smtbmc --unroll z3; PROTO + INV + FRAMING, single reset (shallow: "
              "ends before the first depth beat; the depth beats are covered by prove_framing_c / cover_c)"),
    "bmc_abc_c": (env_int("STREAMS_FV_ABC_C_TO", 2400),
                  "COATES_P = 1: bounded, abc bmc3, depth 72 (steps 0-71: includes the first depth beat at step 69); "
                  "PROTO + INV + FRAMING, single reset"),
    "cover_c": (env_int("STREAMS_FV_COVER_TO", 1800),
                "COATES_P = 1: reachability of covers C1, C3-C9, smtbmc --unroll z3, single reset"),
    "reach_c2_c": (env_int("STREAMS_FV_COVER_TO", 1800),
                   "COATES_P = 1: reachability of C2 (second depth beat) as an abc bmc3 witness search"),
    "prove_fourier": (env_int("STREAMS_FV_PROVE_TO", 300),
                      "FOURIER_P = 1, COATES_P = 1 (stretch 2): unbounded, k-induction, smtbmc --unroll z3; PROTO + INV + "
                      "FOURIER (result FIFO never full on push, no record collision, in-flight conservation, depth word "
                      "<-> result pairing), fourier_unit data path cut, reset free"),
    "prove_framing_f": (env_int("STREAMS_FV_PFF_TO", 2400),
                        "FOURIER_P = 1, COATES_P = 0: unbounded, k-induction (k=24), smtbmc --unroll z3; PROTO + INV + "
                        "FRAMING + FINV + FOURIER, reset free"),
    "bmc_f": (env_int("STREAMS_FV_BMC_TO", 900),
              "FOURIER_P = 1, COATES_P = 1: bounded, smtbmc --unroll z3, depth 42; PROTO + INV + FRAMING + FOURIER, "
              "single reset (shallow: ends before the first depth beat)"),
    "bmc_abc_f": (env_int("STREAMS_FV_ABC_F_TO", 5400),
                  "FOURIER_P = 1, COATES_P = 1: bounded, abc bmc3, depth 72 (steps 0-71: past the first depth beat at "
                  "step 69 with both optional units); PROTO + INV + FRAMING + FOURIER, single reset"),
    "reach_fpush_f": (env_int("STREAMS_FV_REACH_F_TO", 5400),
                      "FOURIER_P = 1, COATES_P = 0: witness search (abc bmc3) for the push of a completed Fourier "
                      "result (negated cover asserted)"),
    "cover_f": (env_int("STREAMS_FV_COVER_TO", 1800),
                "FOURIER_P = 1, COATES_P = 0: reachability of C1, C3-C13 (C10-C13: record held, first beat held by "
                "the Fourier gate, H0 searching a Fourier record, >= 3 pixels in flight), smtbmc --unroll z3, single "
                "reset. A completed Fourier decode (~170 clk at L = 4) is beyond this depth: simulation only"),
    "prove_nounr": (env_int("STREAMS_FV_NOUNR_TO", 120),
                    "unbounded, k-induction, smtbmc z3 (no --unroll); PROTO + INV, reset free"),
    "bmc":         (env_int("STREAMS_FV_BMC_TO", 900),
                    "bounded, smtbmc --unroll z3; PROTO + INV + FRAMING, single reset"),
    "bmc_abc":     (env_int("STREAMS_FV_ABC_TO", 900),
                    "bounded, abc bmc3; PROTO + INV + FRAMING, single reset"),
    "prove_framing": (env_int("STREAMS_FV_PF_TO", 1200),
                      "unbounded, k-induction, smtbmc --unroll z3; PROTO + INV + FRAMING + FINV, "
                      "reset free"),
    "bmc_deep":    (env_int("STREAMS_FV_DEEP_TO", 3600),
                    "bounded, abc bmc3, >= 3 depth beats; FRAMING + INV + PROTO without the "
                    "TDATA/RDATA stability compares (FV_NO_DSTAB; proven unbounded by prove), "
                    "single reset"),
    "bmc_nounr":   (env_int("STREAMS_FV_NOUNR_TO", 120),
                    "bounded, smtbmc z3 (no --unroll); PROTO + INV + FRAMING, single reset"),
    "reach_c2":    (env_int("STREAMS_FV_COVER_TO", 1800),
                    "reachability of C2 (second depth beat) as an abc bmc3 witness search on the "
                    "negated cover, single reset"),
    "cover":       (env_int("STREAMS_FV_COVER_TO", 1800),
                    "reachability, smtbmc --unroll z3, single reset"),
    # stretch 3 (spec §4.T / §5.T)
    "prove_x4": (env_int("STREAMS_FV_PROVE_TO", 300),
                 "BPC_P = 4, TOP2_P = 1, COATES_P = 0 (hist_unit4 + peak_unit4): unbounded, k-induction, smtbmc "
                 "--unroll z3; PROTO + INV (peak_unit4 output FIFO), data path cut, reset free"),
    "prove_t2": (env_int("STREAMS_FV_PROVE_TO", 300),
                 "BPC_P = 1, TOP2_P = 1, COATES_P = 1 (hist_unit + coates_unit + scan_gb14 + peak_unit4): unbounded, "
                 "k-induction, smtbmc --unroll z3; PROTO + INV, data path cut, reset free"),
    "bmc_abc_x4": (env_int("STREAMS_FV_ABC_X4_TO", 3600),
                   "BPC_P = 4, TOP2_P = 1: bounded, abc bmc3, depth 46 (steps 0-45: first depth beat at step 35, the "
                   "C17 / C19 witnesses at 40 / 42; the per-frame time doubles beyond frame 46: 300 s at 47, 550 s "
                   "at 48); PROTO + INV + FRAMING with "
                   "the top-2 model (second word iff the pixel's CTRL.bit2, TUSER on the primary, TLAST on the pixel's "
                   "last word), single reset"),
    "bmc_abc_t2": (env_int("STREAMS_FV_ABC_T2_TO", 3600),
                   "BPC_P = 1, TOP2_P = 1, COATES_P = 1: bounded, abc bmc3, depth 80 (steps 0-79; the per-frame time "
                   "grows past ~150 s from frame 75); PROTO + INV + FRAMING with the top-2 model, single reset"),
    "reach_t2c_t2": (env_int("STREAMS_FV_REACH_T2_TO", 3600),
                     "BPC_P = 1, TOP2_P = 1, COATES_P = 1: witness search (abc bmc3, negated cover asserted) for C16, "
                     "the first second (top-2) word of that build (shows that bmc_abc_t2's depth covers it)"),
    "cover_x4": (env_int("STREAMS_FV_COVER_TO", 1800),
                 "BPC_P = 4, TOP2_P = 1: reachability of C1, C3-C9, smtbmc --unroll z3, single reset"),
    "reach_t2a_x4": (env_int("STREAMS_FV_COVER_TO", 1800),
                     "BPC_P = 4, TOP2_P = 1: witness search (abc bmc3, negated cover asserted) for C17, a second "
                     "(top-2) word with TLAST"),
    "reach_t2b_x4": (env_int("STREAMS_FV_COVER_TO", 1800),
                     "BPC_P = 4, TOP2_P = 1: witness search (abc bmc3) for C19, the next pixel's primary word after "
                     "a second word (third depth beat)"),
}
DEFAULT_TASKS = ("prove prove_framing bmc_abc bmc cover reach_c2 "
                 "prove_coates prove_framing_c bmc_c bmc_abc_c cover_c reach_c2_c "
                 "prove_fourier prove_framing_f bmc_f cover_f bmc_abc_f "
                 "prove_x4 prove_t2 bmc_abc_x4 bmc_abc_t2 cover_x4 reach_t2a_x4 reach_t2b_x4 reach_t2c_t2")
REQUIRED = ["prove", "prove_framing", "cover", "reach_c2",
            "prove_coates", "prove_framing_c", "bmc_c", "bmc_abc_c", "cover_c", "reach_c2_c",
            "prove_fourier", "prove_framing_f", "bmc_f", "cover_f", "bmc_abc_f",
            "prove_x4", "prove_t2", "bmc_abc_x4", "bmc_abc_t2", "cover_x4", "reach_t2a_x4", "reach_t2b_x4",
            "reach_t2c_t2"]
REACH_LABEL = {"reach_c2": "C2 second depth beat", "reach_c2_c": "C2 second depth beat",
               "reach_t2c_t2": "C16 top-2 second word (BPC_P = 1, COATES_P = 1)",
               "reach_t2a_x4": "C17 top-2 second word with TLAST",
               "reach_t2b_x4": "C19 top-2: next pixel's primary after a second word",
               "reach_fpush_f": "C15 push of a completed Fourier result"}
NOT_RUN_NOTE = {
    "reach_fpush_f": "not run by default: a completed Fourier decode needs ~190 steps from reset (L = 4: 16 coarse "
                     "candidates x 8 harmonics + final pair + pipeline); in development abc bmc3 reached frame 105 in "
                     "33 min with growing per-frame cost and was stopped. Completed decodes are covered by simulation "
                     "only (F1, F3, F10); STREAMS_FV_TASKS=reach_fpush_f to run",
    "prove_nounr": "not run by default: plain `smtbmc z3` (no --unroll) stalls on this model and "
                   "only times out (z3 4.8.12, docs/bug_log_hist.md #5); same proof as `prove`",
    "bmc_nounr": "not run by default: plain `smtbmc z3` stalls on this model (as prove_nounr)",
    "bmc_deep": "not run by default: abc bmc3 to depth 100 (3 depth beats) is superseded by the "
                "unbounded prove_framing and costs ~80 s per frame beyond frame 60 (measured: 70 "
                "frames in 957 s, with FV_NO_DSTAB); STREAMS_FV_TASKS=bmc_deep to run",
}


def descendants(pid):
    """All descendant pids (via /proc), so solvers in their own process groups die too."""
    kids = {}
    for d in Path("/proc").iterdir():
        if d.name.isdigit():
            try:
                ppid = int((d / "stat").read_text().rsplit(")", 1)[1].split()[1])
            except (OSError, IndexError, ValueError):
                continue
            kids.setdefault(ppid, []).append(int(d.name))
    out, todo = [], [pid]
    while todo:
        q = todo.pop()
        for c in kids.get(q, []):
            out.append(c)
            todo.append(c)
    return out


def kill_tree(pid):
    for q in [pid] + descendants(pid):
        try:
            os.kill(q, signal.SIGKILL)
        except OSError:
            pass


def gen_sby():
    """SBYFILE with every `<task>: depth N` line replaced by the configured depth."""
    out = []
    for ln in SBYFILE.read_text().splitlines():
        m = re.match(r"^(\w+):\s*depth\s+\d+\s*$", ln)
        if m and m.group(1) in DEPTH:
            ln = f"{m.group(1)}: depth {DEPTH[m.group(1)]}"
        out.append(ln)
    GENFILE.write_text("\n".join(out) + "\n")


def cover_labels():
    """dtof_streams_fv.sv line -> cover label (the `// Cn ...` comment on that line)."""
    lab = {}
    for i, ln in enumerate(FVSRC.read_text().splitlines(), 1):
        m = re.search(r"\bcover\s*\(.*//\s*(C\d+.*)$", ln)
        if m:
            lab[i] = m.group(1).strip()
    return lab


def sby_env():
    # sby / yosys-smtbmc are `#!/usr/bin/env python3` scripts that need the system Python (click,
    # yosys python modules): drop the venv that the Makefile puts first on PATH
    env = dict(os.environ)
    venv = str(ROOT / ".venv")
    env["PATH"] = os.pathsep.join(d for d in env.get("PATH", "").split(os.pathsep)
                                  if not d.startswith(venv))
    env.pop("VIRTUAL_ENV", None)
    return env


def run_task(task, limit, labels):
    wd = HERE / f"dtof_streams_{task}"
    if wd.exists():
        shutil.rmtree(wd)
    t0 = time.time()
    # own process group + explicit tree kill, so a timeout also kills z3 / yosys-smtbmc
    p = subprocess.Popen([str(SBY), "-f", "-d", wd.name, GENFILE.name, task], cwd=HERE,
                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                         start_new_session=True, env=sby_env())
    try:
        out, _ = p.communicate(timeout=limit)
        timed_out = False
    except subprocess.TimeoutExpired:
        kill_tree(p.pid)
        out, _ = p.communicate()
        timed_out = True
    wall = round(time.time() - t0, 1)
    log = (wd / "logfile.txt").read_text() if (wd / "logfile.txt").exists() else out
    m = re.search(r"DONE \((\w+), rc=(\d+)\)", log)
    status = m.group(1) if m else ("TIMEOUT" if timed_out else "ERROR")
    info = dict(task=task, status=status, wall_s=wall, limit_s=limit, what=TASKS[task][1],
                depth=DEPTH[task])
    steps = [int(s) for s in re.findall(r"Checking assertions in step (\d+)", log)]
    if steps:
        info["bmc_steps_checked"] = max(steps) + 1        # steps 0 .. max
    frames = re.findall(r"engine_0: (\d+) \+ :.*?([\d.]+) sec", log)      # abc bmc3
    if frames:
        info["abc_frames_clean"] = int(frames[-1][0]) + 1                 # frames 0 .. N, no cex
        info["abc_last_frame_at_s"] = float(frames[-1][1])
    ind = [int(s) for s in re.findall(r"Trying induction in step (\d+)", log)]
    if ind:
        info["induction_steps_tried"] = len(ind)
    if "successful proof by k-induction" in log:
        info["method"] = "k-induction"
    if "Assert failed" in log or "Assert failed in" in log:
        info["failed_asserts"] = sorted(set(re.findall(r"Assert failed in \S+: (\S+)", log)))[:20]
    covs, step = [], None
    for ln in log.splitlines():
        m2 = re.search(r"Checking cover reachability in step (\d+)", ln)
        if m2:
            step = int(m2.group(1))
        # Yosys reports the cover's span as <line.col>-<line.col>; the end line is the cover's line
        m2 = re.search(r"Reached cover statement at \S*dtof_streams_fv\.sv:[\d.]+-(\d+)\.", ln)
        if m2:
            n = int(m2.group(1))
            covs.append(dict(line=n, label=labels.get(n, "?"), step=step))
    if covs:
        info["covers_reached"] = covs
    unr = sorted(set(int(u) for u in
                     re.findall(r"Unreached cover statement at \S*dtof_streams_fv\.sv:[\d.]+-(\d+)\.",
                                log)))
    if unr:
        info["covers_unreached"] = [dict(line=n, label=labels.get(n, "?")) for n in unr]
    if task.startswith("reach_"):
        # witness search: the negated cover is asserted, so a failed assertion IS the cover witness
        m3 = re.search(r"failed assertion \S+ at \S*dtof_streams_fv\.sv:[\d.]+-(\d+)\.\d+ in step (\d+)",
                       log)
        info["sby_status"] = status
        if status == "FAIL" and m3:
            n = int(m3.group(1))
            info["status"] = "PASS"
            info["covers_reached"] = [dict(line=n, label=REACH_LABEL.get(task, "?"),
                                           step=int(m3.group(2)))]
            info["note"] = "sby FAIL of the negated cover = reachability witness (trace.vcd)"
        elif status == "PASS":
            info["status"] = "FAIL"
            info["covers_unreached"] = [dict(label=REACH_LABEL.get(task, "?"))]
            info["note"] = "no witness within the depth: cover unreached"
    if task.startswith("cover") and status == "FAIL" and unr and "Assert failed" not in log:
        # sby reports FAIL when a cover is not reached within the depth: kept as FAIL (every cover
        # must be reachable within the configured depth; no allow-list)
        info["note"] = "covers listed in covers_unreached were not reached within the depth"
    return info, log


PROPS = [
    "S1 m_axis_depth: TVALID && !TREADY -> next cycle TVALID, TDATA/TUSER/TLAST unchanged",
    "S2 m_axis_hist: TVALID && !TREADY -> next cycle TVALID, TDATA/TLAST unchanged",
    "S3 cycle after rst: no TVALID (depth, hist), no BVALID/RVALID, s_axis_evt TREADY=0",
    "L1 BVALID held until BREADY; BRESP=OKAY",
    "L2 RVALID held until RREADY with RDATA stable; RRESP=OKAY",
    "L3 BVALID only with exactly one accepted AW and one accepted W outstanding; "
    "never >1 outstanding AW/W/AR",
    "L4 RVALID <-> exactly one accepted, unanswered AR",
    "L5 AWREADY/WREADY = !held && !BVALID, ARREADY = !RVALID, B issued the cycle after AW+W held",
    "F1 depth TVALID only with a completed, not yet emitted input pixel; <= OD+2 such "
    "pixels; n-th depth beat only after the n-th pixel's TLAST (tracked pixel = anyconst)",
    "F2 TUSER of the n-th depth beat == SOF on the first beat of the n-th input pixel",
    "F3 TLAST of the n-th depth beat == (column == W_eff-1) of the n-th pixel, "
    "reference model incl. the shadowed W register",
    "F4 m_axis_hist TLAST exactly on every 16th beat",
    "FINV (prove_framing) wrapper reference model == RTL state (first_q, col, W staging/active, "
    "held AW/W payload); pixel count f_in_n-f_out_n == pend + waiting scan + used_q; used_q == "
    "FE + flush + FIR end tokens + done5 + back end + FIFO; SOF/EOL of the tracked pixel in "
    "hold_cfg / sc_cfg / FE / argmax / back end / o_word / FIFO word; hist_unit scan engine vs "
    "FE position; debug FIFO TLAST vs beat count",
    "(bmc_deep, FV_NO_DSTAB: S1/S2/L2 without the TDATA/RDATA equality; those are in prove)",
    "INV dtof_fifo cnt <= D, wp-rp == cnt mod D, out_valid == (cnt != 0) (output/debug FIFOs); "
    "axil_regs aw_have/w_have clear while BVALID",
]


def main():
    t_start = time.time()
    only = sys.argv[1:] or os.environ.get("STREAMS_FV_TASKS", DEFAULT_TASKS).split()
    gen_sby()
    labels = cover_labels()
    jobs = max(1, env_int("STREAMS_FV_JOBS", 4))
    with ThreadPoolExecutor(max_workers=jobs) as ex:
        futs = {t: ex.submit(run_task, t, TASKS[t][0], labels) for t in only}
        done = {t: f.result() for t, f in futs.items()}
    results, logs = [], []
    for t in only:
        info, log = done[t]
        results.append(info)
        logs.append(f"==== {t}: {json.dumps(info)}\n{log}")
        extra = ""
        if "bmc_steps_checked" in info and t.startswith("bmc"):
            extra = f" steps {info['bmc_steps_checked']}"
        if "abc_frames_clean" in info:
            extra = f" frames {info['abc_frames_clean']}"
        if t.startswith("cover") or t.startswith("reach_"):
            extra = f" covers {len(info.get('covers_reached', []))} reached, " \
                    f"{len(info.get('covers_unreached', []))} unreached"
        print(f"formal streams {t}: {info['status']} ({info['wall_s']} s){extra}", flush=True)
    GENFILE.unlink(missing_ok=True)
    status = {r["task"]: r["status"] for r in results}
    failed = [r for r in results if r["status"] in ("FAIL", "ERROR")]
    not_pass = [r["task"] for r in results if r["status"] != "PASS"]
    missing = [t for t in REQUIRED if t not in status]
    ok = not not_pass and not missing
    proved = [r["task"] for r in results if r["status"] == "PASS" and r["task"].startswith("prove")]
    # earliest depth beats (cover C1/C2) -> how many depth beats fit into each bounded task's depth
    def csteps(sfx):
        return {c["label"].split()[0]: c["step"] for r in results
                if r["task"] in ("cover" + sfx, "reach_c2" + sfx) for c in r.get("covers_reached", [])}
    cstep, cstep_c = csteps(""), csteps("_c")
    beats = {}
    for cs, tasks in ((cstep, [t for t in status if t.startswith("bmc") and not t.endswith("_c")]),
                      (cstep_c, [t for t in status if t.startswith("bmc") and t.endswith("_c")])):
        if "C1" in cs and "C2" in cs:
            c1, per = cs["C1"], cs["C2"] - cs["C1"]
            for t in tasks:
                beats[t] = 0 if DEPTH[t] <= c1 else 1 + (DEPTH[t] - 1 - c1) // per
    summary = dict(
        block="dtof_top streams (s_axis_evt, m_axis_depth, m_axis_hist, AXI4-Lite)",
        harness="formal/dtof_streams.sby + formal/dtof_streams_fv.sv",
        generated_unix=round(t_start, 1),
        params=dict(LOG2B_P=4, B=16, OFIFO_LOG2=3,
                    registers="runtime (free AXI4-Lite master)",
                    reset="high in cycle 0; may re-assert at any time in prove*, single reset "
                          "(FV_RST_ONCE) in bmc*/cover"),
        abstraction=("cutpoint (free $anyseq) on dut.g_hist1.u_hist.sc_data (hist_unit4: rd_all, sc_data) and on the "
                     "peak_unit / peak_unit4 result "
                     "wires c_valid, c_conf, h_depth: histogram counts and depth/conf values are "
                     "unconstrained; control is exact. Over-approximation, so PASS of a safety "
                     "property carries over to the RTL. Data values are covered by the Verilator "
                     "bit-exact regressions; histogram counts by the conservation proofs of formal/"
                     "hist_conservation.sby: hist_unit by task kind (A4a), hist_unit4 by task kind4 (T13). The "
                     "hist_unit proof does not cover hist_unit4."),
        assumptions=["A1 rst in cycle 0", "A2 s_axis_evt: no TVALID in reset; TVALID held and "
                     "TDATA/TUSER/TLAST stable until TREADY",
                     "A3 AXI-Lite master: no VALID in reset; AW/W/AR VALID held with stable payload "
                     "until READY", "all TREADY/BREADY/RREADY of the environment free"],
        properties=PROPS,
        unbounded=("PROTO (S1-S3, L1-L5) + INV by prove / prove_coates; PROTO + FRAMING (F1-F4) + INV + "
                   "FINV by prove_framing (COATES_P = 0) / prove_framing_c (COATES_P = 1); all required"),
        timeline=("cycle 0 reset, cycles 1-16 post-reset clear sweep (TREADY=0, 1<<LOG2B_P "
                  "cycles, fixed by the RTL); earliest depth beats at the C1 / C2 cover steps "
                  "(~58 / ~77), then every ~19 cycles"),
        earliest_depth_beat_steps={k: cstep[k] for k in ("C1", "C2") if k in cstep},
        earliest_depth_beat_steps_coates={k: cstep_c[k] for k in ("C1", "C2") if k in cstep_c},
        coates_p=("tasks *_c and prove_coates: COATES_P = 1 (the default build, coates_unit in the scan "
                  "path, its data output cut); the other tasks: COATES_P = 0"),
        depth_beats_within_bmc_depth=beats,
        pass_rule=("every task run must PASS (no TIMEOUT/UNKNOWN, every cover reached); "
                   "required: " + " ".join(REQUIRED)),
        required=REQUIRED,
        required_ok=ok,
        proved_unbounded_by=proved,
        not_run={t: n for t, n in NOT_RUN_NOTE.items() if t not in only},
        tasks=results,
        passed=sum(r["status"] == "PASS" for r in results),
        failed=len(failed),
        unknown=sum(r["status"] not in ("PASS", "FAIL", "ERROR") for r in results),
    )
    (ROOT / "reports" / "json").mkdir(parents=True, exist_ok=True)
    jf = ROOT / "reports" / "json" / "formal.json"
    data = {}
    if jf.exists():
        try:
            data = json.loads(jf.read_text())
        except ValueError:
            data = {}
    if not isinstance(data, dict):
        data = {}
    data["streams"] = summary
    jf.write_text(json.dumps(data, indent=1) + "\n")
    (ROOT / "reports" / "formal_streams.log").write_text("\n\n".join(logs) + "\n")
    print(f"formal streams: {summary['passed']} pass, {summary['failed']} fail, "
          f"{summary['unknown']} unknown; not PASS: {not_pass or 'none'}; required missing: "
          f"{missing or 'none'} -> "
          f"{'OK' if ok else 'FAILED'}")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
