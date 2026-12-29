#!/usr/bin/env python3
"""Collect SymbiYosys results from formal/work/<task>/ into reports/formal.json and reports/formal.md.
Usage: collect.py [workdir]   (default formal/work)"""
import glob, hashlib, json, os, re, shutil, sys, time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
import decode_trace  # noqa: E402

# task -> (property group, what is checked)
TASKS = {
    "p1_order":      ("P1", "MT writes in the pixel phase link downwards (wd<=wa, wd!=0); scanner MT writes only clear; "
                            "tracked label l (anyconst): allocated => 1<=MT[l]<=l; next_label in 1..MAX_LABELS"),
    "p12_strong":    ("P1+P2", "P1 + P2 together plus auxiliary invariants (find unit f_cur<=f_orig, f_q==MT[f_cur], "
                               "speculative-chase read consistency, union registers, legal FSM encoding)"),
    "p12_ml4":       ("P1+P2 (ML=4)", "as p12_strong with MAX_LABELS=4: overflow reachable"),
    "p2_ftroot":     ("P2", "FT writes in the pixel phase hit roots (tracked label, same-cycle MT write respected) and "
                            "allocated labels; window regs allocated and roots (tracked); union links root below root"),
    "p4_stream_pdr": ("P4", "all P4 assertions, fully free environment (frames <=4x4, bubbles, aborts, back-pressure, "
                            "MIN_AREA free)"),
    "p34_worst":     ("P3+P4", "P3 + all P4 assertions on the worst-case 4x4 frame, every r_ready back-pressure "
                               "pattern, complete frame + scan + marker (needs 93 steps)"),
    "ovf8_bmc":      ("P1-P4 (ML=8, overflow)", "P1..P4 on a 6x5 frame that overflows a MAX_LABELS=8 table"),
    "ovf8_cover":    ("overflow cover (ML=8)", "refused allocation + marker with overflow flag"),
    "two4_bmc":      ("P1-P4 (ML=4, 2 frames)", "frame 1 overflows, frame 2 (after MT/FT clear) must be exact"),
    "two4_cover":    ("overflow + 2-frame cover (ML=4)", "refused allocation, overflow marker, second marker"),
    "c1a_cover":     ("C1", "cover: find of depth 2 (MT chain 3->2->1) ending in first-hop compression, directed 6x4 frame"),
    "c1b_pdr":       ("C1", "cover as assert(!c): find of depth >=3 (MT chain l->p->q->root), symbolic frames <=6x6"),
    "c4_worst":      ("P4 depth", "cover: worst-case 4x4 frame reaches its marker; validates frame_depth.py (expect 92+1)"),
}


def _h(path):
    return hashlib.sha256(open(path, "rb").read()).hexdigest()[:16]


def sby_options(path):
    txt = open(path).read()
    sec = {}
    cur = None
    for line in txt.splitlines():
        m = re.match(r"\[(\w+)\]", line.strip())
        if m:
            cur = m.group(1); sec[cur] = []
        elif cur and line.strip() and not line.startswith("#"):
            sec[cur].append(line.strip())
    opts = dict(l.split(None, 1) for l in sec.get("options", []) if len(l.split(None, 1)) == 2)
    defines = " ".join(l for l in sec.get("script", []) if l.startswith("verilog_defines"))
    return opts, " / ".join(sec.get("engines", [])), defines.replace("verilog_defines ", "")


def parse(task, work):
    d = os.path.join(work, task)
    sby = os.path.join(HERE, task + ".sby")
    opts, engine, defines = sby_options(sby)
    r = {"task": task, "group": TASKS.get(task, ("?", ""))[0], "checks": TASKS.get(task, ("?", ""))[1],
         "mode": opts.get("mode"), "engine": engine, "depth_cfg": int(opts["depth"]) if "depth" in opts else None,
         "env": defines, "status": "NOT RUN", "time_s": None, "depth": None, "detail": "", "trace": None}
    log = os.path.join(d, "logfile.txt")
    tfile = os.path.join(work, task + ".time")
    if not os.path.exists(log) or not os.path.exists(tfile):
        return r
    # freshness: a result is reported only if the sources sby copied for THIS run (work/<task>/src/*.sv and
    # config.sby) are byte-identical to the current files; anything else is stale and is not reported
    r["src_sha256_16"] = {os.path.basename(f): _h(f) for f in sorted(glob.glob(os.path.join(d, "src", "*.sv")))}
    cur = {os.path.basename(f): _h(f) for f in
           [os.path.join(ROOT, "rtl", n) for n in ("sdp_ram.sv", "eof_scanner.sv", "cca_core.sv")] +
           [os.path.join(HERE, "ccl_formal.sv")]}
    cfg = os.path.join(d, "config.sby")
    if r["src_sha256_16"] != cur or not os.path.exists(cfg) or open(cfg).read() != open(sby).read():
        r["status"] = "STALE"
        r["detail"] = "result of an older RTL/harness/.sby version: not reported, re-run this task"
        return r
    txt = open(log).read()
    m = re.search(r"DONE \((\w+), rc=(\d+)\)", txt)
    r["status"] = m.group(1) if m else "UNKNOWN (budget)"
    m = re.search(r"Elapsed clock time \[H:MM:SS \(secs\)\]: \S+ \((\d+)\)", txt)
    if m:
        r["time_s"] = int(m.group(1))
    else:
        r["time_s"] = int(open(tfile).read().split()[1])
    eng = os.path.join(d, "engine_0", "logfile.txt")
    etxt = open(eng).read() if os.path.exists(eng) else ""
    if "pdr" in engine:
        frames = re.findall(r"^(\d+) :", etxt, re.M)
        r["depth"] = int(frames[-1]) if frames else None
        if r["status"] == "PASS":
            r["detail"] = f"proved (unbounded); PDR converged at frame {r['depth']}"
        elif r["status"] == "FAIL":
            r["detail"] = "counterexample found"
        else:
            k = (r["depth"] or 1) - 1
            r["depth"] = k
            r["detail"] = (f"inconclusive (budget): PDR working on frame {k + 1}, no convergence, no counterexample "
                           f"=> no violation within {k} steps from reset (BMC-equivalent bound {k})")
    elif r["mode"] == "bmc":
        steps = re.findall(r"Checking assertions in step (\d+)", etxt)
        last = int(steps[-1]) if steps else None
        if r["status"] == "PASS":
            r["depth"] = r["depth_cfg"]
            r["detail"] = f"no violation in steps 0..{r['depth_cfg'] - 1}"
        elif r["status"] == "FAIL":
            r["depth"] = last
            fa = re.findall(r"Assert failed in \S+: (\S+)", etxt)
            r["detail"] = "assertion failed at step %s: %s" % (last, ", ".join(fa))
        else:
            r["depth"] = last
            r["detail"] = f"BMC stopped (timeout) after step {last}: no violation in steps 0..{last}"
    elif r["mode"] == "cover":
        reached = re.findall(r"Reached cover statement at (\S+) .*?in step (\d+)", etxt)
        un = re.findall(r"Unreached cover statement at (\S+)", etxt)
        r["depth"] = max((int(s) for _, s in reached), default=None)
        r["detail"] = "; ".join([f"reached {loc.split(':')[0]}:{loc.split(':')[1].split('.')[0]} at step {s}" for loc, s in reached] +
                                [f"UNREACHED {loc}" for loc in un])
    traces = sorted(glob.glob(os.path.join(d, "engine_0", "trace*.vcd")))
    if traces:
        r["trace"] = [os.path.relpath(t, ROOT) for t in traces]
    return r


def main():
    work = sys.argv[1] if len(sys.argv) > 1 else os.path.join(HERE, "work")
    outdir = os.path.join(ROOT, "reports", "formal")
    os.makedirs(outdir, exist_ok=True)
    rtl = {f: hashlib.sha256(open(os.path.join(ROOT, "rtl", f), "rb").read()).hexdigest()[:16]
           for f in ("cca_core.sv", "eof_scanner.sv", "sdp_ram.sv")}
    rtl["ccl_formal.sv"] = hashlib.sha256(open(os.path.join(HERE, "ccl_formal.sv"), "rb").read()).hexdigest()[:16]
    sel = list(TASKS)      # every task; stale/missing ones are marked, never reported as results
    res = [parse(t, work) for t in sel]
    # copy traces (cover witnesses and counterexamples) + ASCII decodes; drop copies from earlier invocations
    for r in res:
        if r["status"] in ("STALE", "NOT RUN"):
            continue
        for old in glob.glob(os.path.join(outdir, r["task"] + "_trace*")):
            os.remove(old)
    for r in res:
        if r["status"] in ("STALE", "NOT RUN"):
            continue
        for i, t in enumerate(r["trace"] or []):
            dst = os.path.join(outdir, f"{r['task']}_{os.path.basename(t)}")
            shutil.copy(os.path.join(ROOT, t), dst)
            with open(dst[:-4] + ".txt", "w") as f:
                f.write(decode_trace.decode(dst, events=True) + "\n")
            r.setdefault("trace_copy", []).append(os.path.relpath(dst, ROOT))
    json.dump({"sha256_16": rtl, "results": res}, open(os.path.join(ROOT, "reports", "formal.json"), "w"), indent=2)
    md = ["# Formal results (cca_core + eof_scanner, MAX_W=6, MAX_LABELS=16)", "",
          "Generated by `formal/run_formal.sh` (`formal/collect.py`) on " + time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime()) +
          ". A task is reported only if the sources/config sby copied for its run are byte-identical to the current files "
          "(else STALE); current hashes: " +
          ", ".join(f"`{k}` {v}" for k, v in rtl.items()), "",
          "| Task | Property | Mode | Engine | Result | Depth / frames | Time (s) | Detail |",
          "|---|---|---|---|---|---|---|---|"]
    for r in res:
        md.append(f"| `{r['task']}` | {r['group']} | {r['mode']} | `{r['engine']}` | **{r['status']}** | "
                  f"{r['depth'] if r['depth'] is not None else '-'}"
                  f"{' (cfg ' + str(r['depth_cfg']) + ')' if r['depth_cfg'] else ''} | {r['time_s'] if r['time_s'] is not None else '-'} | "
                  f"{r['detail']} |")
    md += ["", "Environment defines per task:", ""]
    md += [f"* `{r['task']}`: `{r['env']}` - {r['checks']}" for r in res]
    extra = os.path.join(HERE, "README.md")
    md += ["", f"See `formal/README.md` for the method, the per-property argument, the depth computation and the "
               f"decoded C1 cover frame. Traces + ASCII decodes: `reports/formal/`."]
    open(os.path.join(ROOT, "reports", "formal.md"), "w").write("\n".join(md) + "\n")
    print("\n".join(md))


if __name__ == "__main__":
    main()
