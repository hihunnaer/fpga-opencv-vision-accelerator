#!/usr/bin/env python3
"""Collect the RLE core-path formal results (formal/rle/work/<stamp>/<task>) into reports/rle/formal.json / .md.
Adapted from formal/v2/collect_v2.py. For every task the most recent run whose copied sources (src/*.sv) and
config.sby are byte-identical to the current files is reported; anything else is STALE / NOT RUN. abc bmc3
violations are replayed with `yosys sim` to name the failing assertion. Tasks rle_c_* are covers written as
assert(!c) on a line marked `// COVER`: a violation of exactly that line = REACHED; a violation of any other line
is a FAIL. sby ERROR (or no result) is a FAIL. TIMEOUT = UNKNOWN (not proven), with the last completed step.
Usage: collect_rle.py [workdir-of-this-run]"""
import glob, hashlib, json, os, re, subprocess, time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
import importlib.util
_spec = importlib.util.spec_from_file_location("gen_sby_rle", os.path.join(HERE, "gen_sby.py"))
TASKS = {}
for _ln in open(os.path.join(HERE, "gen_sby.py")):
    m = re.match(r'\s+"(rle_\w+)": \((\d+), (\d+), "([^"]*)", "(\w+)",', _ln)
    if m:
        TASKS[m.group(1)] = None
SRC = {"sdp_ram.sv": os.path.join(ROOT, "rtl", "sdp_ram.sv"), "fwft_fifo.sv": os.path.join(ROOT, "rtl", "fwft_fifo.sv"),
       "eof_scanner.sv": os.path.join(ROOT, "rtl", "eof_scanner.sv"),
       "rle_runs.sv": os.path.join(ROOT, "rtl", "rle", "rle_runs.sv"),
       "cca_rle_core.sv": os.path.join(ROOT, "rtl", "rle", "cca_rle_core.sv"),
       "rle_formal.sv": os.path.join(HERE, "rle_formal.sv")}


def h(p):
    return hashlib.sha256(open(p, "rb").read()).hexdigest()[:16]


def fresh(d, task):
    cfg = os.path.join(d, "config.sby")
    if not os.path.exists(cfg) or open(cfg).read() != open(os.path.join(HERE, task + ".sby")).read():
        return False
    got = {os.path.basename(f): h(f) for f in glob.glob(os.path.join(d, "src", "*.sv"))}
    return got == {k: h(v) for k, v in SRC.items()}


def decode(d):
    yw = os.path.join(d, "engine_0", "trace.yw")
    out = {}
    if not os.path.exists(yw):
        return out
    p = subprocess.run(["yosys", "-p", f"read_rtlil {d}/model/design_prep.il; sim -r {yw}"],
                       capture_output=True, text=True, timeout=1200)
    m = re.findall(r"Assert \S+ \((\S+?)\) failed", p.stdout)
    if m:
        out["assert_src"] = m[0]
        fl = re.match(r"(.+?):(\d+)", m[0])
        if fl and os.path.exists(os.path.join(HERE, os.path.basename(fl.group(1)))):
            src = open(os.path.join(HERE, os.path.basename(fl.group(1)))).read().splitlines()
            out["assert_text"] = src[int(fl.group(2)) - 1].strip()
    return out


def parse(task, d):
    sby = open(os.path.join(HERE, task + ".sby")).read()
    r = {"task": task, "checks": sby.splitlines()[0].split(": ", 1)[-1], "workdir": os.path.relpath(d, ROOT)}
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
    cover = task.startswith("rle_c_")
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
        if cover and "// COVER" in dec.get("assert_text", ""):
            r["status"] = "REACHED"
            r["detail"] = f"witness at step {k}"
        else:
            r["status"] = "FAIL"
            r["detail"] = f"assertion {dec.get('assert_src', '?')} ({dec.get('assert_text', 'not decoded')}) violated at step {k}"
    elif st not in ("UNKNOWN", "TIMEOUT"):
        r["status"] = "FAIL"
        r["depth"] = None
        r["detail"] = f"sby returned {st}: the task did not run to a result (see {r['workdir']}/logfile.txt)"
    else:
        last = max(frames) if frames else None
        r["status"] = "UNKNOWN"
        r["depth"] = last
        r["detail"] = (f"budget ({r['timeout_cfg']} s) exhausted: no violation in steps 0..{last}" if last is not None
                       else "budget exhausted before the first step")
    return r


def main():
    res = []
    for task in TASKS:
        cands = sorted(glob.glob(os.path.join(HERE, "work", "*", task)), reverse=True)
        pick = next((c for c in cands if fresh(c, task) and os.path.exists(os.path.join(c, "logfile.txt"))
                     and "DONE" in open(os.path.join(c, "logfile.txt")).read()), None)
        if pick is None:
            res.append({"task": task, "status": "NOT RUN" if not cands else "STALE",
                        "detail": "no completed run with the current sources/config"})
            continue
        res.append(parse(task, pick))
    hashes = {k: h(v) for k, v in SRC.items()}
    os.makedirs(os.path.join(ROOT, "reports", "rle"), exist_ok=True)
    json.dump({"sha256_16": hashes, "results": res}, open(os.path.join(ROOT, "reports", "rle", "formal.json"), "w"), indent=2)
    md = ["# Formal results, RLE core path (rle_runs -> run FIFO -> cca_rle_core + eof_scanner, MAX_W = 4)", "",
          "Generated by `formal/rle/run_formal_rle.sh` (`formal/rle/collect_rle.py`) on " +
          time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime()) + ". Sources: " +
          ", ".join(f"`{k}` {v}" for k, v in hashes.items()) + ". Properties R1-R4 and the environment: header of "
          "`formal/rle/rle_formal.sv`. Covers (rle_c_*) run as assert(!cover) with abc bmc3; REACHED = the cover line "
          "itself was violated. UNKNOWN = wall-clock budget exhausted, **not proven** (depth = last step completed "
          "without a violation). sby ERROR counts as FAIL.", "",
          "Frame tasks: every symbolic image of the size (anyconst), two pixels per beat as rle_guard delivers them, "
          "MIN_AREA = 0, no aborts; R4 (frame_done within FRAME_MAX cycles of the last beat) is asserted in the "
          "RREADY_ONE tasks, so PASS at the configured depth means the frame(s) completed and the end-of-frame checks "
          "R2 (blob count == 8-connected components, area / sum_x / sum_y sums, labels_used, overflow) ran. "
          "Not in the formal model: rle_guard (binarize, framing errors, aborts), registers, record FIFO; "
          "per-blob feature values are checked only as sums and box bounds (simulation checks them exactly).", "",
          "| Task | Checks | Result | Depth | Time (s) | Detail |", "|---|---|---|---|---|---|"]
    for r in res:
        md.append(f"| `{r['task']}` | {r.get('checks', '-')} | **{r['status']}** | {r.get('depth', '-')} "
                  f"(cfg {r.get('depth_cfg', '-')}) | {r.get('time_s', '-')} | {r.get('detail', '')} |")
    open(os.path.join(ROOT, "reports", "rle", "formal.md"), "w").write("\n".join(md) + "\n")
    print("\n".join(md))


if __name__ == "__main__":
    main()
