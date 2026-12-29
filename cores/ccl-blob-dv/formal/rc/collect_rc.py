#!/usr/bin/env python3
"""Collect the label-recycling formal results (formal/rc/work/<stamp>/<task>) into reports/formal_rc.json/.md.
For every task the most recent run whose copied sources (src/*.sv) and config.sby are byte-identical to the
current files is reported; anything else is STALE / NOT RUN. abc bmc3 failures are replayed with `yosys sim`
(failing assertion + witness frame decoded from the VCD). Tasks named rc_c_* are covers written as assert(!c):
a FAIL there means the cover was REACHED at that step.
Usage: collect_rc.py [workdir-of-this-run]"""
import glob, hashlib, json, os, re, subprocess, sys, time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
TASKS = {
    "rc_bmc_frame": "R1-R5 (label life cycle, release, live count, NO OVERFLOW, live <= floor((3W+1)/4), frame-end "
                    "all free, area conservation, record stability) on every frame <= 2x3 incl. complete frames with "
                    "label reuse, consecutive frames, input always valid, free r_ready",
    "rc_bmc_reuse": "R1-R5 on every frame <= 1x3 incl. the complete label-reuse frame (depth 66 > witness step 59), "
                    "consecutive frames, input always valid, no back-pressure",
    "rc_bmc_w2": "R1-R5 on every frame <= 2x3, input always valid, no back-pressure, depth 100",
    "rc_bmc_w3": "R1-R5 on every frame <= 3x3 (unions, pending release, reuse), input always valid, no back-pressure, "
                 "no aborts, depth 110 > step 103 = marker of the longest 3x3 frame (101/101/101), so R4 is reached for all 512 images",
    "rc_bmc_w4": "R1-R5 as rc_bmc_frame on every frame <= 4x3 (bounded by the wall-clock budget)",
    "rc_bmc_free": "R1-R5, fully free environment: per-cycle pixel bits, bubbles, abort beats, back-pressure, frames <= 4x4",
    "rc_c_reuse": "cover: a complete frame in which a label is freed and re-allocated (marker reached)",
    "rc_c_early": "cover: a record streamed before the frame's last pixel was accepted (marker reached)",
    "rc_c_rel": "cover: pending (union-killed) labels released at a row end",
}
SRC = {"sdp_ram.sv": os.path.join(ROOT, "rtl", "sdp_ram.sv"), "cca_core_rc.sv": os.path.join(ROOT, "rtl", "cca_core_rc.sv"),
       "ccl_formal_rc.sv": os.path.join(HERE, "ccl_formal_rc.sv")}


def h(p):
    return hashlib.sha256(open(p, "rb").read()).hexdigest()[:16]


def fresh(d, task):
    cfg = os.path.join(d, "config.sby")
    if not os.path.exists(cfg) or open(cfg).read() != open(os.path.join(HERE, task + ".sby")).read():
        return False
    got = {os.path.basename(f): h(f) for f in glob.glob(os.path.join(d, "src", "*.sv"))}
    return got == {k: h(v) for k, v in SRC.items()}


def vcd_values(path, names):
    """Last value of top-level signals by short name (cfg_w/cfg_h/img are constant during the witness frame)."""
    ids, vals = {}, {}
    for ln in open(path):
        if ln.startswith("$var"):
            p = ln.split()
            if p[4] in names and p[3] not in ids:
                ids[p[3]] = p[4]
        elif ln.startswith("b"):
            v, i = ln[1:].split()
            if i in ids:
                vals[ids[i]] = int(v.replace("x", "0"), 2)
        elif len(ln) > 1 and ln[0] in "01" and ln[1:].strip() in ids:
            vals[ids[ln[1:].strip()]] = int(ln[0])
    return vals


def parse(task, d):
    r = {"task": task, "checks": TASKS[task], "workdir": os.path.relpath(d, ROOT)}
    sby = open(os.path.join(HERE, task + ".sby")).read()
    r["engine"] = re.search(r"\[engines\]\s*\n(.*)", sby).group(1).strip()
    r["depth_cfg"] = int(re.search(r"^depth (\d+)", sby, re.M).group(1))
    r["timeout_cfg"] = int(re.search(r"^timeout (\d+)", sby, re.M).group(1))
    r["defines"] = re.search(r"verilog_defines (.*)", sby).group(1)
    log = open(os.path.join(d, "logfile.txt")).read() if os.path.exists(os.path.join(d, "logfile.txt")) else ""
    m = re.search(r"DONE \((\w+), rc=(\d+)\)", log)
    st = m.group(1) if m else "UNKNOWN"
    m = re.search(r"Elapsed clock time \[H:MM:SS \(secs\)\]: \S+ \((\d+)\)", log)
    r["time_s"] = int(m.group(1)) if m else None
    elog = os.path.join(d, "engine_0", "logfile.txt")
    etxt = open(elog).read() if os.path.exists(elog) else ""
    frames = [int(x) for x in re.findall(r"^(\d+) \+ :", etxt, re.M)]
    fail_at = re.search(r"was asserted in frame (\d+)", etxt)
    cover = task.startswith("rc_c_")
    if st == "PASS":
        r["status"] = "UNREACHED" if cover else "PASS"
        r["depth"] = r["depth_cfg"]
        r["detail"] = (f"cover not reachable within {r['depth_cfg']} steps" if cover
                       else f"no assertion violation in steps 0..{r['depth_cfg'] - 1}")
    elif st == "FAIL":
        k = int(fail_at.group(1)) if fail_at else None
        r["depth"] = k
        dec = decode(d)
        r.update(dec)
        if cover:
            r["status"] = "REACHED"
            r["detail"] = f"witness at step {k}: {dec.get('frame_ascii', '')}"
        else:
            r["status"] = "FAIL"
            r["detail"] = f"assertion {dec.get('assert_src', '?')} violated at step {k}"
    else:   # TIMEOUT / UNKNOWN: report the last completed BMC frame
        last = max(frames) if frames else None
        r["status"] = "UNKNOWN"
        r["depth"] = last
        r["detail"] = (f"budget ({r['timeout_cfg']} s) exhausted: no violation in steps 0..{last}" if last is not None
                       else "budget exhausted before the first step")
        if cover:
            r["detail"] = f"budget exhausted: cover not reached in steps 0..{last}"
    return r


def decode(d):
    yw = os.path.join(d, "engine_0", "trace.yw")
    out = {}
    if not os.path.exists(yw):
        return out
    vcd = os.path.join(d, "engine_0", "trace_sim.vcd")
    p = subprocess.run(["yosys", "-p", f"read_rtlil {d}/model/design_prep.il; sim -r {yw} -vcd {vcd}"],
                       capture_output=True, text=True, timeout=600)
    m = re.findall(r"Assert \S+ \((\S+?)\) failed", p.stdout)
    if m:
        out["assert_src"] = m[0]
        fl = re.match(r"(.+?):(\d+)", m[0])
        if fl:
            src = open(os.path.join(HERE, fl.group(1))).read().splitlines()
            out["assert_text"] = src[int(fl.group(2)) - 1].strip()
    if os.path.exists(vcd):
        v = vcd_values(vcd, {"img", "cfg_w", "cfg_h"})
        out["trace_vcd"] = os.path.relpath(vcd, ROOT)
        if "cfg_w" in v and "cfg_h" in v and "img" in v:
            W, H = v["cfg_w"], v["cfg_h"]
            m = re.search(r"-DWMAX=(\d+)", open(os.path.join(d, "config.sby")).read())
            WM = int(m.group(1)) if m else W
            rows = ["".join("#" if (v["img"] >> (y * WM + x)) & 1 else "." for x in range(W)) for y in range(H)]
            out["frame_ascii"] = f"{W}x{H} frame " + " / ".join(rows)
    return out


def main():
    res = []
    for task in TASKS:
        cands = sorted(glob.glob(os.path.join(HERE, "work", "*", task)), reverse=True)
        pick = next((c for c in cands if fresh(c, task) and os.path.exists(os.path.join(c, "logfile.txt"))
                     and "DONE" in open(os.path.join(c, "logfile.txt")).read()), None)
        if pick is None:
            res.append({"task": task, "checks": TASKS[task], "status": "NOT RUN" if not cands else "STALE",
                        "detail": "no completed run with the current sources/config"})
            continue
        res.append(parse(task, pick))
    hashes = {k: h(v) for k, v in SRC.items()}
    json.dump({"sha256_16": hashes, "results": res}, open(os.path.join(ROOT, "reports", "formal_rc.json"), "w"), indent=2)
    md = ["# Formal results, label-recycling core (cca_core_rc, MAX_W=4, MAX_LABELS=4, LABEL_CAP=3)", "",
          "Generated by `formal/rc/run_formal_rc.sh` (`formal/rc/collect_rc.py`) on " +
          time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime()) + ". Sources: " +
          ", ".join(f"`{k}` {v}" for k, v in hashes.items()) + ". Covers (rc_c_*) are run as assert(!cover) with "
          "abc bmc3; REACHED = witness found. UNKNOWN = wall-clock budget exhausted, depth = last BMC step completed "
          "without a violation.", "",
          "**Environment restrictions of the PASS tasks** (`rc_bmc_reuse`, `rc_bmc_w2`, `rc_bmc_w3`; defines in each "
          ".sby): one symbolic image and geometry per run, input always valid (VALID_ONE: no bubbles), no back-pressure "
          "(R_READY_ONE: r_ready = 1), no abort beats (NO_ABORT). Back-pressure is checked only in `rc_bmc_frame` / "
          "`rc_bmc_w4` (free r_ready, still valid input and no aborts) and bubbles / aborts only in `rc_bmc_free` "
          "(everything free); all three are UNKNOWN. "
          "LABEL_CAP = 3 equals the live-label bound floor((3W+1)/4) only at W = 4 (bound 1, 1, 2 at W = 1, 2, 3), so "
          "the R3 check 'an allocation is never refused' is tight only in the W = 4 tasks (UNKNOWN); the R3 check "
          "'live <= floor((3W+1)/4)' uses the per-width bound and is tight at every W. A BMC PASS covers only the "
          "steps 0..depth-1: `rc_bmc_w3` uses depth 110 because the longest 3x3 frame (101/101/101) reaches its "
          "end-of-frame check (R4, marker handshake) at step 103.", "",
          "| Task | Checks | Engine | Result | Depth | Time (s) | Detail |", "|---|---|---|---|---|---|---|"]
    for r in res:
        md.append(f"| `{r['task']}` | {r['checks']} | `{r.get('engine', '-')}` | **{r['status']}** | "
                  f"{r.get('depth', '-')} (cfg {r.get('depth_cfg', '-')}) | {r.get('time_s', '-')} | {r.get('detail', '')} |")
    open(os.path.join(ROOT, "reports", "formal_rc.md"), "w").write("\n".join(md) + "\n")
    print("\n".join(md))


if __name__ == "__main__":
    main()
