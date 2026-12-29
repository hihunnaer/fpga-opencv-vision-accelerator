#!/usr/bin/env python3
"""Formal column for mutation survivors: re-applies a mutant to the formal build of cca_core
(-DFORMAL, MAX_W=6, MAX_LABELS=16, with the f_* observation ports) and runs the BMC tasks of formal/*.sby
(p3_area, p4_stream as written; p1_order / p2_ftroot, which are PDR proofs in formal/, are run here as
smtbmc BMC to a bounded depth so a survivor costs minutes, not hours).

Mapping 64/256 -> 6/16: the mutated cell is located in the formal design by (cell type, src attribute) and the
port bit is kept if it exists at the narrower width (label bits >= 4 / coordinate bits >= 3 do not exist in the
formal build -> "not-run (no formal analogue)").

Usage: formal_mutants.py --ids 0,12,40 [--depth-p12 30] [--timeout 1800]
Writes build/mutation/m<id>/formal/<task>/ and build/mutation/m<id>/formal.json
"""
import argparse, json, os, re, subprocess, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import gen_mutants as G  # noqa: E402

ROOT, BUILD = G.ROOT, G.BUILD
SBY = os.path.join(ROOT, "tools", "sby", "bin", "sby")
FD = os.path.join(BUILD, "formal_ref")
TASKS = {
    # name: (mode, depth, defines)
    "p3_area": ("bmc", None, "-DFORMAL -DCHECK_P3 -DMIN_AREA_ZERO -DWMAX=4 -DHMAX=4"),
    "p4_stream": ("bmc", None, "-DFORMAL -DCHECK_P4 -DWMAX=4 -DHMAX=4"),
    "p1_order": ("bmc", "p12", "-DFORMAL -DCHECK_P1"),
    "p2_ftroot": ("bmc", "p12", "-DFORMAL -DCHECK_P2"),
}


def run_group(cmd, timeout):
    """subprocess.run with the whole process group killed on timeout (sby leaves z3/abc children otherwise)."""
    import signal
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, start_new_session=True)
    try:
        out, _ = p.communicate(timeout=timeout)
        return out
    except subprocess.TimeoutExpired:
        os.killpg(p.pid, signal.SIGKILL)
        p.communicate()
        raise


def prep_formal():
    """Always rebuilt (seconds): both JSON views must come from the current rtl/ and the current prepped.il."""
    os.makedirs(FD, exist_ok=True)
    base = ("read_verilog -DFORMAL -sv rtl/sdp_ram.sv rtl/eof_scanner.sv rtl/cca_core.sv; "
            "chparam -set MAX_W 6 -set MAX_LABELS 16 cca_core; prep -top cca_core")
    mods = os.path.join(FD, "mods.txt")
    G.yosys(base + f"; tee -q -o {mods} ls", os.path.join(FD, "prep0.log"))
    ren, k = [], 0
    for n in [l.strip() for l in open(mods) if l.startswith("  ")]:
        if n.endswith("\\eof_scanner"):
            ren.append(f"rename {n} eof_scanner; chtype -map {n} eof_scanner")
        elif n.endswith("\\sdp_ram"):
            ren.append(f"rename {n} sdp_ram_{k}; chtype -map {n} sdp_ram_{k}"); k += 1
    G.yosys(base + "; " + "; ".join(ren) + f"; write_rtlil {FD}/prepped.il; write_json {FD}/prepped.json",
            os.path.join(FD, "prep.log"))
    if True:
        G.yosys(f"read_rtlil {BUILD}/prepped.il; write_json {BUILD}/prepped.json", os.path.join(BUILD, "json.log"))


def cells(js, mod):
    return js["modules"][mod]["cells"]


def map_mutation(line):
    """Return the mutate line for the formal design, or (None, reason)."""
    big = json.load(open(os.path.join(BUILD, "prepped.json")))
    small = json.load(open(os.path.join(FD, "prepped.json")))
    mod, cell, port = G.field(line, "module"), G.field(line, "cell"), G.field(line, "port")
    bit, ctrl = G.field(line, "portbit"), G.field(line, "ctrlbit")
    c = cells(big, mod).get(cell)
    if c is None:
        return None, "cell not found in 64/256 design"
    src = c["attributes"].get("src", "")
    cands = [(n, cc) for n, cc in cells(small, mod).items()
             if cc["type"] == c["type"] and cc["attributes"].get("src", "") == src
             and port in cc["connections"]]
    same = cells(small, mod).get(cell)
    if (same is not None and same["type"] == c["type"] and port in same["connections"]
            and same["attributes"].get("src", "") == src):
        cands = [(cell, same)]   # identical name (instances, or $-cells numbered alike)
    if not cands and c["type"].startswith("sdp_ram_") and cell in cells(small, mod):
        cands = [(cell, cells(small, mod)[cell])]   # RAM instance: renamed module numbering differs, match by name
    if not cands:
        return None, f"no {c['type']} with src {src} in formal design"
    if len(cands) > 1:
        # disambiguate by port width ratio / connection names is not possible in general: take the first, note it
        pass
    n, cc = cands[0]
    w = len(cc["connections"][port])
    if int(bit) >= w or (ctrl and int(ctrl) >= w):
        return None, f"bit {bit} of {port} does not exist at formal width {w}"
    out = f"mutate -mode {G.field(line, 'mode')} -module {mod} -cell {n} -port {port} -portbit {bit}"
    if ctrl:
        out += f" -ctrlbit {ctrl}"
    note = "" if len(cands) == 1 else f" (ambiguous: {len(cands)} cells share src, took first)"
    return out, "mapped" + note


def write_netlist(mid, mline):
    d = os.path.join(BUILD, f"m{mid}", "formal")
    os.makedirs(d, exist_ok=True)
    out = os.path.join(d, "cca_core_mut.v")
    mut = "" if mline is None else mline + "; "
    G.yosys(f"read_rtlil {FD}/prepped.il; {mut}write_verilog -noattr {out}", os.path.join(d, "yosys.log"))
    txt = open(out).read()
    hdr = {"cca_core": "#(parameter MAX_W = 6, parameter MAX_LABELS = 16) ",
           "eof_scanner": "#(parameter LW = 4, parameter XB = 3, parameter FW = 37) "}
    for mod, h in hdr.items():
        txt, k = re.subn(rf"^module {mod}\(", f"module {mod} {h}(", txt, flags=re.M)
        assert k == 1
    open(out, "w").write(txt)
    return d


def run_task(d, task, depth12, timeout, depth34=60):
    mode, depth, defs = TASKS[task]
    depth = depth12 if depth == "p12" else depth34
    td = os.path.join(d, task)
    sby = os.path.join(d, f"{task}.sby")
    open(sby, "w").write(f"""[options]
mode {mode}
depth {depth}
multiclock off

[engines]
smtbmc z3

[script]
verilog_defines {defs}
read -formal cca_core_mut.v ccl_formal.sv
prep -top ccl_formal

[files]
{os.path.join(d, 'cca_core_mut.v')}
{os.path.join(ROOT, 'formal', 'ccl_formal.sv')}
""")
    try:
        out = run_group([SBY, "-f", "-d", td, sby], timeout)
    except subprocess.TimeoutExpired:
        return {"status": "timeout", "depth": depth}
    st = "pass" if "DONE (PASS" in out else "fail" if "DONE (FAIL" in out else "error"
    m = re.search(r"Assert failed in \S+: (\S+)", out)
    step = re.search(r"BMC failed at step (\d+)|Assert failed.*step (\d+)", out)
    return {"status": st, "depth": depth, "detail": (m.group(1) if m else ""), "tail": out.strip().splitlines()[-1:]}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--ids", required=True)
    ap.add_argument("--depth-p12", type=int, default=30)
    ap.add_argument("--depth-p34", type=int, default=60,
                    help="BMC depth for p3/p4 (formal/*.sby use 100; 60 keeps a survivor at minutes)")
    ap.add_argument("--timeout", type=int, default=900)
    ap.add_argument("--jobs", type=int, default=3)
    ap.add_argument("--force", action="store_true")
    a = ap.parse_args()
    from concurrent.futures import ThreadPoolExecutor
    prep_formal()
    muts = G.read_list()
    ids = [int(x) for x in a.ids.split(",")]
    plan, done = {}, {}
    for mid in ids:
        fp = os.path.join(BUILD, f"m{mid}", "formal.json")
        if os.path.exists(fp) and not a.force:          # resume
            done[mid] = json.load(open(fp))
    for mid in [i for i in ids if i not in done]:
        line = None if mid == 0 else muts[mid - 1]
        res = {"id": mid}
        if line is None:
            mline, why = None, "reference"
        else:
            mline, why = map_mutation(line)
            if mline is None:
                res.update(column="not-run", reason=f"no formal analogue: {why}")
                json.dump(res, open(os.path.join(BUILD, f"m{mid}", "formal.json"), "w"), indent=1)
                print(mid, res, flush=True)
                continue
        res["mapped"] = mline; res["map_note"] = why
        plan[mid] = (res, write_netlist(mid, mline))
    jobs = [(mid, t) for mid in plan for t in TASKS]
    with ThreadPoolExecutor(a.jobs) as ex:
        outs = list(ex.map(lambda j: run_task(plan[j[0]][1], j[1], a.depth_p12, a.timeout, a.depth_p34), jobs))
    for (mid, t), o in zip(jobs, outs):
        plan[mid][0].setdefault("tasks", {})[t] = o
    ref = plan[0][0] if 0 in plan else done.get(0)
    ref_ok = ref is None or all(v["status"] == "pass" for v in ref.get("tasks", {}).values())
    for mid, (res, _) in plan.items():
        sts = [v["status"] for v in res["tasks"].values()]
        res["column"] = ("killed" if "fail" in sts else "survived" if all(x == "pass" for x in sts)
                         else "inconclusive")
        if mid and not ref_ok:
            res["column"] = "not-run"
            res["reason"] = "reference (mutant 0) does not pass the formal tasks"
        json.dump(res, open(os.path.join(BUILD, f"m{mid}", "formal.json"), "w"), indent=1)
        print(mid, res["column"], {k: v["status"] for k, v in res["tasks"].items()}, res["map_note"], flush=True)


if __name__ == "__main__":
    main()
