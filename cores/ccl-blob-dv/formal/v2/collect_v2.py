#!/usr/bin/env python3
"""Collect the v2.0 link-core formal results (formal/v2/work/<stamp>/<task>) into reports/v2/formal.json/.md.
(Adapted from formal/rc/collect_rc.py.)
For every task the most recent run whose copied sources (src/*.sv) and config.sby are byte-identical to the
current files is reported; anything else is STALE / NOT RUN. abc bmc3 failures are replayed with `yosys sim`
(failing assertion + witness frame decoded from the VCD). Tasks named lk_c_* are covers written as assert(!c):
a FAIL there means the cover was REACHED at that step.
Usage: collect_v2.py [workdir-of-this-run]"""
import glob, hashlib, json, os, re, subprocess, sys, time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
TASKS = {
    "lk_bmc_2x2": "K1-K5 on every contract-valid 2x2 link frame (left, up and wrap links), MAX_LABELS 8, one symbolic "
                  "frame repeated back to back: objects == components, conservation, roots, cache coherence, completion. "
                  "Depth 110 contains one complete frame (worst 77 cycles); K3 on the second repetition only for frames "
                  "whose two repetitions fit in 110 steps",
    "lk_bmc_2x2_d160": "as lk_bmc_2x2 to depth 160: the second back-to-back repetition of every 2x2 frame (worst "
                       "2 x 77 = 154 cycles) completes, so K3 runs on it (state carried over from the first frame)",
    "lk_bmc_2x2_nmin": "as lk_bmc_2x2 with a symbolic (anyconst) N_MIN, depth 82 (one complete repetition of every "
                       "2x2 frame): emitted objects / points == components of size >= N_MIN, footer filtered count / "
                       "points == components of size < N_MIN",
    "lk_bmc_3x2": "K1-K5 on every contract-valid 3x2 link frame (one symbolic frame, repeated back to back), MAX_LABELS 8 "
                  "(no overflow possible): objects == components, conservation, roots, cache coherence, completion <= FRAME_MAX",
    "lk_bmc_2x3": "K1-K5 as lk_bmc_3x2 on every 2x3 frame",
    "lk_bmc_ovf": "K1-K5 on every 3x2 frame with MAX_LABELS 4 (3 labels: overflow reachable; conservation incl. dropped)",
    "lk_bmc_3x3": "K1-K5 on every 3x3 frame, MAX_LABELS 16 (bounded by the wall-clock budget)",
    "lk_bmc_free": "K1-K4, free environment: input bubbles, object and debug back-pressure, debug stream on, 2x2 frames",
    "lk_bmc_pix": "K1, K2, K4 with per-cycle symbolic pixels (no repeated frame), bubbles, back-pressure, debug on, 3x2",
    "lk_c_wrap": "cover: footer of a frame in which the azimuth-wrap pass performed a union",
    "lk_c_drop": "cover: footer of a frame with a dropped pixel (labels exhausted)",
    "lk_c_compress": "cover: footer of a frame in which a find performed first-hop path compression",
}
SRC = {"sdp_ram.sv": os.path.join(ROOT, "rtl", "sdp_ram.sv"), "cca_link_core.sv": os.path.join(ROOT, "rtl", "v2", "cca_link_core.sv"),
       "lk_formal.sv": os.path.join(HERE, "lk_formal.sv")}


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
    st = m.group(1) if m else "ERROR"
    m = re.search(r"Elapsed clock time \[H:MM:SS \(secs\)\]: \S+ \((\d+)\)", log)
    r["time_s"] = int(m.group(1)) if m else None
    elog = os.path.join(d, "engine_0", "logfile.txt")
    etxt = open(elog).read() if os.path.exists(elog) else ""
    frames = [int(x) for x in re.findall(r"^(\d+) \+ :", etxt, re.M)]
    fail_at = re.search(r"was asserted in frame (\d+)", etxt)
    cover = task.startswith("lk_c_")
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
    elif st not in ("UNKNOWN", "TIMEOUT"):   # ERROR (tool / parse failure) or anything unexpected: never a pass
        r["status"] = "FAIL"
        r["depth"] = None
        r["detail"] = f"sby returned {st}: the task did not run to a result (see {r['workdir']}/logfile.txt)"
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
    if os.path.exists(vcd) and False:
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
    json.dump({"sha256_16": hashes, "results": res}, open(os.path.join(ROOT, "reports", "v2", "formal.json"), "w"), indent=2)
    md = ["# Formal results, v2.0 link core (cca_link_core, small parameters)", "",
          "Generated by `formal/v2/run_formal_v2.sh` (`formal/v2/collect_v2.py`) on " +
          time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime()) + ". Sources: " +
          ", ".join(f"`{k}` {v}" for k, v in hashes.items()) + ". Covers (lk_c_*) are run as assert(!cover) with "
          "abc bmc3; REACHED = witness found. UNKNOWN = wall-clock budget exhausted, **not proven**: depth = last BMC "
          "step completed without a violation. sby ERROR counts as FAIL. Properties K1-K5: formal/v2/lk_formal.sv header.", "",
          "**Environment of the frame tasks** (`lk_bmc_2x2/3x2/2x3/ovf/3x3`): the core is driven directly (no front end) "
          "with one symbolic contract-valid link frame repeated back to back, input always valid, no back-pressure, "
          "debug stream off, N_MIN = 1 (symbolic in `lk_bmc_2x2_nmin`); `lk_bmc_ovf` is the only frame task where labels "
          "can run out (overflow). K5 (footer within FRAME_MAX cycles) is asserted, so a PASS at depth "
          "FRAME_MAX + 10 means every symbolic frame completed and its end-of-frame checks (K3) ran. "
          "`lk_bmc_free` / `lk_bmc_pix` free the handshakes but cannot bound frame completion. "
          "**Not checked by any formal property:** feature values (count per object is checked only as a sum, ring / "
          "column / x / y / z ranges and sums not at all) and the partition itself (K3 compares the number of objects "
          "with the number of components, not which pixels form them); the front end (rimg_fe), registers and top "
          "are not in the formal model. These are covered by simulation only.", "",
          "| Task | Checks | Engine | Result | Depth | Time (s) | Detail |", "|---|---|---|---|---|---|---|"]
    for r in res:
        md.append(f"| `{r['task']}` | {r['checks']} | `{r.get('engine', '-')}` | **{r['status']}** | "
                  f"{r.get('depth', '-')} (cfg {r.get('depth_cfg', '-')}) | {r.get('time_s', '-')} | {r.get('detail', '')} |")
    open(os.path.join(ROOT, "reports", "v2", "formal.md"), "w").write("\n".join(md) + "\n")
    print("\n".join(md))


if __name__ == "__main__":
    main()
