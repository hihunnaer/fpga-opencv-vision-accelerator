"""Memory accounting for the synthesized streamdet top (reports/resources.md, EBR section).

usage: python3 syn/mem_account.py <F> [<generated dir> <syn out dir>]
       (after syn/synth_ecp5.sh <F>; runs one extra yosys pass; the optional dirs select another top,
       e.g. 4 rtl/generated/F4_320 build/syn/F4_320 for the 320x240 shapes top, docs/shapes.md)

1. yosys: read + hierarchy + proc + flatten + `memory -nomap` -> every inferred memory ($mem_v2)
   with its hierarchical name, width, depth and whether it has init data (ROM).
2. Mapped netlist build/syn/F<F>/syn.json: DP16KD (EBR) / TRELLIS_DPR16X4 (LUT-RAM) cells grouped
   by the same hierarchical instance. Memories with neither are LUT-ROM / FF logic.
Writes build/syn/F<F>/mem_account.json.
"""
from __future__ import annotations

import collections
import json
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def classify(name):
    n = name
    rules = [
        (r"u_l(\d)\.u_slot\d", "conv L{} line buffer (row slot)"),
        (r"u_l(\d)\.u_core\.u_wrom", "conv L{} weight ROM"),
        (r"u_l(\d)\.u_core.*q(rom|_rom)?", "conv L{} q-param ROM"),
        (r"u_l(\d)\.u_core\.u_ofifo", "conv L{} output FIFO"),
        (r"u_p(\d)\.lb", "pool P{} line buffer"),
        (r"u_f_(l\d_l\d)", "inter-layer FIFO {}"),
        (r"u_fi\.", "frame-info FIFO"),
        (r"u_fmt", "detection output FIFO"),
        (r"u_peak", "peak row buffer"),
    ]
    for pat, lab in rules:
        m = re.search(pat, n)
        if m:
            return lab.format(*[g.upper() if g and not g.isdigit() else g for g in m.groups()][:1])
    return "other"


def inst_key(name):
    name = name.lstrip("\\")
    name = re.sub(r"\.genblk\d+.*$", "", name)
    name = re.sub(r"\.(mem|lb|rom)(\.\d+|\[.*)?.*$", r".\1", name)
    return name


def main():
    F = int(sys.argv[1])
    gen = sys.argv[2] if len(sys.argv) > 2 else f"rtl/generated/F{F}"
    out = ROOT / (sys.argv[3] if len(sys.argv) > 3 else f"build/syn/F{F}")
    srcs = sorted(str(p.relative_to(ROOT)) for p in (ROOT / "rtl").glob("sd_*.sv"))
    srcs += [f"{gen}/streamdet_top.sv", os.environ.get("SD_WRAP", "syn/streamdet_syn_top.sv")]
    ys = (f"read_verilog -sv {' '.join(srcs)}; hierarchy -top streamdet_syn_top; proc; flatten; opt_clean; "
          f"memory -nomap; opt_clean; write_json {out}/mem_nomap.json")
    subprocess.run(["yosys", "-q", "-p", ys], cwd=ROOT, check=True, stdout=subprocess.DEVNULL)
    j = json.loads((out / "mem_nomap.json").read_text())["modules"]["streamdet_syn_top"]
    mems = []
    for n, c in j["cells"].items():
        if c["type"] not in ("$mem_v2", "$mem"):
            continue
        p = c["parameters"]
        width = int(p["WIDTH"], 2)
        size = int(p["SIZE"], 2)
        init = p.get("INIT", "")
        rom = int(p.get("WR_PORTS", "0"), 2) == 0
        mems.append(dict(name=n.lstrip("\\"), width=width, depth=size, bits=width * size, rom=rom))
    mapped = json.loads((out / "syn.json").read_text())["modules"]["streamdet_syn_top"]["cells"]
    cnt = collections.defaultdict(collections.Counter)
    for n, c in mapped.items():
        if c["type"] in ("DP16KD", "TRELLIS_DPR16X4"):
            cnt[c["type"]][inst_key(n)] += 1
    rows = []
    for m in sorted(mems, key=lambda m: m["name"]):
        k = inst_key(m["name"])
        ebr = sum(v for kk, v in cnt["DP16KD"].items() if kk.startswith(k) or k.startswith(kk))
        lram = sum(v for kk, v in cnt["TRELLIS_DPR16X4"].items() if kk.startswith(k) or k.startswith(kk))
        rows.append(dict(**m, inst=k, kind=classify(m["name"]), dp16kd=ebr, dpr16x4=lram,
                         mapped="EBR" if ebr else ("LUT-RAM" if lram else ("LUT-ROM/logic" if m["rom"] else "FF/logic"))))
    tot_ebr = sum(cnt["DP16KD"].values())
    acc_ebr = sum(r["dp16kd"] for r in rows)
    res = dict(F=F, memories=rows, dp16kd_total=tot_ebr, dp16kd_accounted=acc_ebr,
               dpr16x4_total=sum(cnt["TRELLIS_DPR16X4"].values()),
               dpr16x4_accounted=sum(r["dpr16x4"] for r in rows),
               unmatched={t: {k: v for k, v in c.items() if not any(k.startswith(r["inst"]) or r["inst"].startswith(k) for r in rows)}
                          for t, c in cnt.items()})
    (out / "mem_account.json").write_text(json.dumps(res, indent=1))
    print(f"F={F}: {len(rows)} memories, DP16KD {acc_ebr}/{tot_ebr} accounted, "
          f"DPR16X4 {res['dpr16x4_accounted']}/{res['dpr16x4_total']}, unmatched {res['unmatched']}")


if __name__ == "__main__":
    main()
