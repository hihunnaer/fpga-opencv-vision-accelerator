#!/usr/bin/env python3
"""Mutant generator for cca_core + eof_scanner (Yosys 0.33 `mutate`).

Flow
  1. prep: read rtl/sdp_ram.sv rtl/eof_scanner.sv rtl/cca_core.sv, chparam cca_core to the coverage build
     (MAX_W=64, MAX_LABELS=256), `prep -top cca_core` (hierarchical, no flatten, no -purge: public names
     such as st, A, B, C, D, mt_we, next_label survive), rename the $paramod modules to plain names
     (eof_scanner, sdp_ram_0..2) and save build/mutation/prepped.il.
  2. list: `mutate -list N -seed S cca_core eof_scanner` (sdp_ram excluded), then a stratified pick of
     --count mutants over (module, mode) with distinct source locations preferred -> mutation/mutants.txt
     (one `mutate ...` line per mutant, id = line number, id 0 = unmutated reference).
  3. netlists: for every id, `read_rtlil prepped.il; mutate <line>; write_verilog -noattr` into
     build/mutation/m<id>/cca_core_mut.v, then the module headers of cca_core / eof_scanner get their
     parameter declarations back (the netlist is fixed at 64/256 but ccl_top and the SVA bind pass
     MAX_W/MAX_LABELS/LW parameters, so the names must exist).

Usage: gen_mutants.py [--count 80] [--seed 7] [--pool 3000] [--jobs 3] [--only-netlists]
"""
import argparse, collections, os, random, re, subprocess, sys
from concurrent.futures import ThreadPoolExecutor

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BUILD = os.path.join(ROOT, "build", "mutation")
LIST = os.path.join(ROOT, "mutation", "mutants.txt")
MAX_W, MAX_LABELS = 64, 256
LW = (MAX_LABELS - 1).bit_length()
XB = (MAX_W - 1).bit_length()
FW = (2 * XB + 1) + 4 * XB + 2 * (3 * XB)


def yosys(script, log):
    r = subprocess.run(["yosys", "-q", "-l", log, "-p", script], cwd=ROOT, capture_output=True, text=True)
    if r.returncode:
        sys.stderr.write(r.stdout + r.stderr)
        raise RuntimeError(f"yosys failed, see {log}")


def prep():
    os.makedirs(BUILD, exist_ok=True)
    base = ("read_verilog -sv rtl/sdp_ram.sv rtl/eof_scanner.sv rtl/cca_core.sv; "
            f"chparam -set MAX_W {MAX_W} -set MAX_LABELS {MAX_LABELS} cca_core; prep -top cca_core")
    mods = os.path.join(BUILD, "mods.txt")
    yosys(base + f"; tee -q -o {mods} ls", os.path.join(BUILD, "prep0.log"))
    names = [l.strip() for l in open(mods) if l.startswith("  ")]
    ren, k = [], 0
    for n in names:
        if n.endswith("\\eof_scanner"):
            ren.append(f"rename {n} eof_scanner; chtype -map {n} eof_scanner")
        elif n.endswith("\\sdp_ram"):
            ren.append(f"rename {n} sdp_ram_{k}; chtype -map {n} sdp_ram_{k}"); k += 1
    yosys(base + "; " + "; ".join(ren) + f"; write_rtlil {BUILD}/prepped.il", os.path.join(BUILD, "prep.log"))


def src_of(line):
    m = re.findall(r"-src (\S+)", line)
    m = [s for s in m if not s.endswith(":0.0-0.0")]
    return m[0].replace("../../", "").replace(ROOT + "/", "") if m else "?"


def field(line, key):
    m = re.search(rf"-{key} (\S+)", line)
    return m.group(1) if m else ""


def make_list(count, seed, pool):
    allf = os.path.join(BUILD, "candidates.txt")
    yosys(f"read_rtlil {BUILD}/prepped.il; mutate -list {pool} -seed {seed} -o {allf} cca_core eof_scanner",
          os.path.join(BUILD, "list.log"))
    cands = [l.strip() for l in open(allf) if l.startswith("mutate")]
    rnd = random.Random(seed)
    # strata: (module, mode); quota by module (65% cca_core / 35% eof_scanner), then even over modes
    strata = collections.defaultdict(list)
    for c in cands:
        strata[(field(c, "module"), field(c, "mode"))].append(c)
    for v in strata.values():
        rnd.shuffle(v)
    modes = ["inv", "const0", "const1", "cnot0", "cnot1"]
    quota = {"cca_core": round(count * 0.65), "eof_scanner": count - round(count * 0.65)}
    picked, used_src = [], set()
    for mod, q in quota.items():
        per = [q // len(modes) + (1 if i < q % len(modes) else 0) for i in range(len(modes))]
        for mode, n in zip(modes, per):
            pool_ = strata[(mod, mode)]
            # first pass: distinct source locations; second pass: anything left
            for c in pool_:
                if n == 0: break
                if src_of(c) in used_src: continue
                used_src.add(src_of(c)); picked.append(c); n -= 1
            for c in pool_:
                if n == 0: break
                if c not in picked: picked.append(c); n -= 1
    with open(LIST, "w") as f:
        f.write(f"# mutants for cca_core+eof_scanner @ MAX_W={MAX_W} MAX_LABELS={MAX_LABELS}; "
                f"yosys mutate -list {pool} -seed {seed}, stratified pick of {len(picked)}; id = line index (1-based)\n")
        for c in picked:
            f.write(c + "\n")
    print(f"{len(cands)} candidates -> {len(picked)} mutants in {LIST}")


def read_list():
    return [l.strip() for l in open(LIST) if l.startswith("mutate")]


HDR = {
    "cca_core": f"#(parameter MAX_W = {MAX_W}, parameter MAX_LABELS = {MAX_LABELS}) ",
    "eof_scanner": f"#(parameter LW = {LW}, parameter XB = {XB}, parameter FW = {FW}) ",
}


def netlist(mid, line):
    d = os.path.join(BUILD, f"m{mid}")
    os.makedirs(d, exist_ok=True)
    out = os.path.join(d, "cca_core_mut.v")
    # mutate ignores -src/-wire/-wirebit (documentation only); strip them so no value needs quoting
    mut = "" if line is None else re.sub(r" -(src|wire|wirebit) \S+", "", line) + "; "
    yosys(f"read_rtlil {BUILD}/prepped.il; {mut}write_verilog -noattr {out}", os.path.join(d, "yosys.log"))
    txt = open(out).read()
    for mod, hdr in HDR.items():
        txt, n = re.subn(rf"^module {mod}\(", f"module {mod} {hdr}(", txt, flags=re.M)
        assert n == 1, (mid, mod)
    open(out, "w").write(f"// mutant {mid}: {line or 'none (reference netlist)'}\n" + txt)
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--count", type=int, default=80)
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--pool", type=int, default=3000)
    ap.add_argument("--jobs", type=int, default=3)
    ap.add_argument("--only-netlists", action="store_true")
    a = ap.parse_args()
    prep()
    if not a.only_netlists or not os.path.exists(LIST):
        make_list(a.count, a.seed, a.pool)
    muts = read_list()
    jobs = [(0, None)] + [(i + 1, l) for i, l in enumerate(muts)]
    with ThreadPoolExecutor(a.jobs) as ex:
        for p in ex.map(lambda j: netlist(*j), jobs):
            pass
    print(f"wrote {len(jobs)} netlists under {BUILD}/m*/cca_core_mut.v")


if __name__ == "__main__":
    main()
