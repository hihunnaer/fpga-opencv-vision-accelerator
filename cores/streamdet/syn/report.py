"""Collect synthesis / P&R results into reports/resources.{md,csv}.

usage: python3 syn/report.py [F ...]   (default 16 4; needs build/syn/F<F>/{result,mem_account}.json)
"""
from __future__ import annotations

import csv
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REP = ROOT / "reports"


def main():
    Fs = [int(x) for x in sys.argv[1:]] or [16, 4]
    rows, acc, params, times = [], {}, {}, {}
    for F in Fs:
        r = json.loads((ROOT / f"build/syn/F{F}/result.json").read_text())
        a = json.loads((ROOT / f"build/syn/F{F}/mem_account.json").read_text())
        p = json.loads((ROOT / f"rtl/generated/F{F}/params.json").read_text())
        acc[F], params[F] = a, p
        y = r["yosys_cells"]
        u = r.get("pnr_util", {})
        fmax = r.get("fmax_mhz")
        rows.append(dict(
            F=F, model=p["source"], macs_per_clk=p["total_macs_per_clk"],
            lut4=y.get("LUT4", 0), ccu2c=y.get("CCU2C", 0), pfumx=y.get("PFUMX", 0), l6mux=y.get("L6MUX21", 0),
            lutram_dpr16x4=y.get("TRELLIS_DPR16X4", 0), ff=y.get("TRELLIS_FF", 0),
            ebr_dp16kd=y.get("DP16KD", 0), dsp_mult18=y.get("MULT18X18D", 0),
            pnr_comb=u.get("TRELLIS_COMB", [None, None])[0], pnr_comb_total=u.get("TRELLIS_COMB", [None, None])[1],
            pnr_ff=u.get("TRELLIS_FF", [None])[0], pnr_ramw=u.get("TRELLIS_RAMW", [None])[0],
            pnr_io=u.get("TRELLIS_IO", [None])[0],
            fmax_mhz=fmax, target_mhz=r["target_mhz"], timing_met=r["ok"], seed=r["seed"],
            fps_at_fmax=round(fmax * 1e6 / (F * 128 * 128), 1) if fmax else None,
            fps_at_50mhz=round(50e6 / (F * 128 * 128), 1)))
        times[F] = dict(yosys_s=r["yosys_s"], pnr_s=r["pnr_s"])
    REP.mkdir(exist_ok=True)
    # run times are wall-clock (not reproducible): build/syn/timing.json, not the tracked report
    # (review round 2, N9: `make check-clean`)
    (ROOT / "build/syn").mkdir(parents=True, exist_ok=True)
    (ROOT / "build/syn/timing.json").write_text(json.dumps(times, indent=1))
    with open(REP / "resources.csv", "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    md = ["# Resources and timing (Lattice ECP5 LFE5U-85F, CABGA381)", "",
          "Flow: `syn/synth_ecp5.sh <F>` = Yosys 0.33 `synth_ecp5` of `syn/streamdet_syn_top.sv` (the generated",
          "`streamdet_top` with the verification-only `mon_head_*` ports left unconnected — see the wrapper",
          "header; all functional ports are pins), then `nextpnr-ecp5 --85k --package CABGA381 --freq 50`",
          "**without** `--timing-allow-fail` (exit 1 = timing failed). Fmax = last \"Max frequency\" line of the",
          "nextpnr log. fps = Fmax / (F * 128 * 128) for 128x128 frames (one pixel per F clocks).",
          f"ROM contents: `{rows[0]['model']}` (trained model; ROM contents change LUT-ROM size).", "",
          "| F | MAC/clk | LUT4 (yosys) | CCU2C | PFUMX / L6MUX | LUT-RAM DPR16X4 | FF | EBR DP16KD | DSP MULT18X18D | P&R TRELLIS_COMB | Fmax [MHz] | timing @50 MHz | fps @Fmax (128x128) | fps @50 MHz |",
          "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for r in rows:
        md.append(f"| {r['F']} | {r['macs_per_clk']} | {r['lut4']} | {r['ccu2c']} | {r['pfumx']} / {r['l6mux']} | {r['lutram_dpr16x4']} | "
                  f"{r['ff']} | {r['ebr_dp16kd']} / 208 | {r['dsp_mult18']} / 156 | {r['pnr_comb']} / {r['pnr_comb_total']} | "
                  f"{r['fmax_mhz']} | {'met' if r['timing_met'] else '**FAILED**'} (seed {r['seed']}) | {r['fps_at_fmax']} | {r['fps_at_50mhz']} |")
    # per-seed P&R gate (v2.2): every seed's log in build/syn/F<F>/pnr_s*.log (syn/pnr_seeds.sh)
    sys.path.insert(0, str(ROOT / "syn"))
    from pnr_gate import parse_log
    import glob
    import re
    seed_rows = []
    for F in Fs:
        for p in sorted(glob.glob(str(ROOT / f"build/syn/F{F}/pnr_s*.log"))):
            s = int(re.search(r"pnr_s(\d+)\.log$", p).group(1))
            v = parse_log(Path(p))
            seed_rows.append((F, s, v))
    if seed_rows:
        md += ["", "**P&R seed gate** (same yosys netlist, `nextpnr-ecp5 --seed s` for every seed, `syn/pnr_seeds.sh`; "
               "no `--timing-allow-fail`; all seeds: [pnr_seeds.md](pnr_seeds.md)):", "",
               "| F | seed | Fmax [MHz] | 50 MHz | TRELLIS_COMB |", "|---|---|---|---|---|"]
        for F, s, v in seed_rows:
            comb = v["util"].get("TRELLIS_COMB", [None, None])
            md.append(f"| {F} | {s} | {v['fmax_mhz']} | {'PASS' if v['passed'] else '**FAIL**'} | {comb[0]} / {comb[1]} |")
    md += ["", "Run times (wall clock): `build/syn/timing.json` (not tracked).",
           "TRELLIS_COMB counts every LUT4 slot used by logic, carry chains (CCU2C = 2) and LUT-RAM (DPR16X4 = 2 + RAMW).", ""]
    # ---------------------------------------------------------------- memory accounting
    md += ["## Memory accounting (EBR / LUT-RAM / LUT-ROM)", "",
           "Every inferred memory (`syn/mem_account.py`: yosys `memory -nomap` before mapping) and the",
           "primitives the mapped netlist uses for it (matched by hierarchical instance name).",
           "There is **no frame buffer**: the largest RAMs are the 3-slot conv line buffers (MAX_W/2^k words)",
           "and the weight ROMs.", ""]
    for F in Fs:
        a = acc[F]
        md += [f"### F = {F}", "",
               "| memory instance | role | width x depth | bits | ROM | mapped to | DP16KD | DPR16X4 |",
               "|---|---|---|---|---|---|---|---|"]
        groups = {}
        for m in a["memories"]:
            md.append(f"| `{m['name'].replace('u_top.', '')}` | {m['kind']} | {m['width']} x {m['depth']} | {m['bits']} | "
                      f"{'yes' if m['rom'] else ''} | {m['mapped']} | {m['dp16kd'] or ''} | {m['dpr16x4'] or ''} |")
            g = m["kind"].split(" L")[0].split(" P")[0] if False else m["kind"]
            for key in ("line buffer", "weight ROM", "q-param ROM", "output FIFO", "inter-layer FIFO",
                        "frame-info", "detection output", "peak row"):
                if key in m["kind"]:
                    g = key
            gg = groups.setdefault(g, dict(bits=0, ebr=0, lram=0, n=0))
            gg["bits"] += m["bits"]; gg["ebr"] += m["dp16kd"]; gg["lram"] += m["dpr16x4"]; gg["n"] += 1
        md += ["", "| class | instances | bits | DP16KD | DPR16X4 |", "|---|---|---|---|---|"]
        for g, v in sorted(groups.items(), key=lambda kv: -kv[1]["bits"]):
            md.append(f"| {g} | {v['n']} | {v['bits']} | {v['ebr']} | {v['lram']} |")
        tb = sum(m["bits"] for m in a["memories"])
        md += [f"| **total** | {len(a['memories'])} | {tb} | {a['dp16kd_accounted']} | {a['dpr16x4_accounted']} |", "",
               f"DP16KD in the netlist: {a['dp16kd_total']}, attributed to the memories above: {a['dp16kd_accounted']} "
               f"(unattributed: {sum(a['unmatched'].get('DP16KD', {}).values())}). "
               f"DPR16X4: {a['dpr16x4_total']} / {a['dpr16x4_accounted']}. "
               f"Data storage (everything but ROMs): {tb - sum(m['bits'] for m in a['memories'] if m['rom'])} bits, "
               f"of which line buffers {groups.get('line buffer', {}).get('bits', 0)}; for comparison one 128x128 8-bit "
               f"frame buffer alone would be 131072 bits. No memory depth depends on the image height.", ""]
    md += ["Notes:", "",
           "* Line buffers: the 64-word x 64-bit buffers (L2 row slots, pool-1 line buffer) map to DP16KD;",
           "  the 128 x 8-bit L1 row slots and the 16/32-word L3/L4 row slots and pool-2/3 buffers map to",
           "  DPR16X4 LUT-RAM (yosys `memory_bram`/`memory_lutram` choice for `sd_ram_sdp` STYLE=auto).",
           "* Weight ROMs: DP16KD for the deep ones (L3, L4 and L2@F16); L1, L5 and L2@F4 (depth <= 16 or",
           "  4-bit wide) become LUT-ROM logic, like all q-param ROMs (<= 32 words).",
           "* All FIFOs (conv output FIFOs, inter-layer, frame-info, detection) are LUT-RAM.",
           "* v2.2 (14-channel head, packet v2) vs v2.1: F=16 LUT4 20,051 -> 23,067 (+15 %, PFUMX 1,216 -> 3,409),",
           "  F=4 27,349 -> 26,177 (-4 %). The same F=16 top synthesised with `synth_ecp5 -noflatten` (module",
           "  boundaries kept, build/v22/noflat) gives 32,897 (v2.1) vs 32,948 (v2.2) LUT4 (+51, +0.2 %): the new",
           "  logic (offset clamps, wider peak record, L5 fold 192/384 -> 224/448) is small, and the +/- 3k swings",
           "  of the flattened netlists are cross-module optimisation outcomes of new ROM contents, not new logic.", ""]
    (REP / "resources.md").write_text("\n".join(md))
    print((REP / "resources.md").read_text()[:3000])


if __name__ == "__main__":
    main()
