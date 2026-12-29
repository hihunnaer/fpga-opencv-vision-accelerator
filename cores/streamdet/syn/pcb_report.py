"""reports/pcb_resources.{md,json}: ECP5 resources / Fmax / memory of the PCB top (stretch 6, docs/pcb.md).

usage: python3 syn/pcb_report.py   (after `make syn-pcb`: build/syn/F4_pcb/{result,mem_account}.json)
Compared with the regenerated F = 4 / MAX_W = 128 numbers of reports/resources.csv and the 320x240 shapes
top (reports/shapes_resources.json). Derived from syn/shapes_report.py.
"""
from __future__ import annotations

import csv
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "build/syn/F4_pcb"
GEN = ROOT / "rtl/generated/F4_pcb"
KEYS = ("line buffer", "weight ROM", "q-param ROM", "output FIFO", "inter-layer FIFO", "frame-info",
        "detection output", "peak row")


def groups(acc):
    g = {}
    for m in acc["memories"]:
        k = ([key for key in KEYS if key in m["kind"]] or [m["kind"]])[-1]   # last match, as syn/report.py
        v = g.setdefault(k, dict(n=0, bits=0, ebr=0, lram=0))
        v["n"] += 1; v["bits"] += m["bits"]; v["ebr"] += m["dp16kd"]; v["lram"] += m["dpr16x4"]
    return g


def main():
    r = json.loads((OUT / "result.json").read_text())
    acc = json.loads((OUT / "mem_account.json").read_text())
    params = json.loads((GEN / "params.json").read_text())
    F, W, H = params["F"], 256, 256
    shp = json.loads((ROOT / "reports/shapes_resources.json").read_text())
    ref = {int(row["F"]): row for row in csv.DictReader(open(ROOT / "reports/resources.csv"))}[4]
    c, u = r["yosys_cells"], r["pnr_util"]
    fmax = r["fmax_mhz"]
    data_bits = sum(m["bits"] for m in acc["memories"] if not m["rom"])
    g = groups(acc)
    res = dict(F=F, max_w=params["max_w"], timing_met=r["ok"], seed=r["seed"], target_mhz=r["target_mhz"], fmax_mhz=fmax,
               lut4=c.get("LUT4"), ccu2c=c.get("CCU2C"), pfumx=c.get("PFUMX"), l6mux=c.get("L6MUX21"),
               dpr16x4=c.get("TRELLIS_DPR16X4"), ff=c.get("TRELLIS_FF"), ebr=c.get("DP16KD"), dsp=c.get("MULT18X18D"),
               pnr_comb=u.get("TRELLIS_COMB"), fps_256x256_at_fmax=round(fmax * 1e6 / (F * W * H), 1),
               fps_256x256_at_50mhz=round(50e6 / (F * W * H), 1), data_storage_bits=data_bits,
               line_buffer_bits=g.get("line buffer", {}).get("bits", 0), frame_buffer_bits_256x256_2ch=W * H * 16,
               dp16kd_accounted=acc["dp16kd_accounted"], dp16kd_total=acc["dp16kd_total"])
    (ROOT / "reports/pcb_resources.json").write_text(json.dumps(res, indent=1))
    md = ["# PCB defect-inspection top: resources and timing (Lattice ECP5 LFE5U-85F, CABGA381)", "",
          "Flow: `make syn-pcb` = `SD_GEN=rtl/generated/F4_pcb SD_SYN_OUT=build/syn/F4_pcb "
          "SD_WRAP=syn/streamdet_pcb_syn_top.sv syn/synth_ecp5.sh 4` (Yosys 0.33 `synth_ecp5` of the pin wrapper with the "
          "16-bit `s_axis_tdata`, otherwise identical to `syn/streamdet_syn_top.sv`, then `nextpnr-ecp5 --85k "
          "--package CABGA381 --freq 50` **without** `--timing-allow-fail`), `syn/mem_account.py`, this report. "
          "ROM contents: `model/pcb_int.npz`. Reference columns: the regenerated F = 4, MAX_W = 128 MNIST top "
          "(reports/resources.md) and the F = 4, MAX_W = 320 shapes top (reports/shapes_resources.md).", "",
          "| | F = 4, MAX_W = 256, 2-ch input (PCB) | F = 4, MAX_W = 128 (reference) | F = 4, MAX_W = 320 (shapes) |",
          "|---|---|---|---|",
          f"| LUT4 (yosys) | {res['lut4']} | {ref['lut4']} | {shp['lut4']} |",
          f"| CCU2C | {res['ccu2c']} | {ref['ccu2c']} | {shp['ccu2c']} |",
          f"| PFUMX / L6MUX | {res['pfumx']} / {res['l6mux']} | {ref['pfumx']} / {ref['l6mux']} | {shp['pfumx']} / {shp['l6mux']} |",
          f"| LUT-RAM DPR16X4 | {res['dpr16x4']} | {ref['lutram_dpr16x4']} | {shp['dpr16x4']} |",
          f"| FF | {res['ff']} | {ref['ff']} | {shp['ff']} |",
          f"| EBR DP16KD | {res['ebr']} / 208 | {ref['ebr_dp16kd']} / 208 | {shp['ebr']} / 208 |",
          f"| DSP MULT18X18D | {res['dsp']} / 156 | {ref['dsp_mult18']} / 156 | {shp['dsp']} / 156 |",
          f"| P&R TRELLIS_COMB | {res['pnr_comb'][0]} / {res['pnr_comb'][1]} | {ref['pnr_comb']} / {ref['pnr_comb_total']} | {shp['pnr_comb'][0]} / {shp['pnr_comb'][1]} |",
          f"| **Fmax** | **{fmax} MHz** ({'met' if r['ok'] else 'FAILED'} @ 50 MHz, seed {r['seed']}) | {ref['fmax_mhz']} MHz | {shp['fmax_mhz']} MHz |",
          f"| fps 256x256 @ Fmax | **{res['fps_256x256_at_fmax']}** | ({ref['fps_at_fmax']} at 128x128) | ({shp['fps_320x240_at_fmax']} at 320x240) |",
          f"| fps 256x256 @ 50 MHz | {res['fps_256x256_at_50mhz']} | ({ref['fps_at_50mhz']} at 128x128) | ({shp['fps_320x240_at_50mhz']} at 320x240) |", "",
          "fps = Fmax / (F * W * H): one input pixel pair every F clocks, zero input stall (reports/pcb_regression.md).", "",
          "## Memory accounting", "",
          "| memory instance | role | width x depth | bits | ROM | mapped to | DP16KD | DPR16X4 |", "|---|---|---|---|---|---|---|---|"]
    for m in acc["memories"]:
        md.append(f"| `{m['name'].replace('u_top.', '')}` | {m['kind']} | {m['width']} x {m['depth']} | {m['bits']} | "
                  f"{'yes' if m['rom'] else ''} | {m['mapped']} | {m['dp16kd'] or ''} | {m['dpr16x4'] or ''} |")
    md += ["", "| class | instances | bits | DP16KD | DPR16X4 |", "|---|---|---|---|---|"]
    for k, v in sorted(g.items(), key=lambda kv: -kv[1]["bits"]):
        md.append(f"| {k} | {v['n']} | {v['bits']} | {v['ebr']} | {v['lram']} |")
    tb = sum(m["bits"] for m in acc["memories"])
    md += [f"| **total** | {len(acc['memories'])} | {tb} | {acc['dp16kd_accounted']} | {acc['dpr16x4_accounted']} |", "",
           f"DP16KD in the netlist: {acc['dp16kd_total']}, attributed to the memories above: {acc['dp16kd_accounted']} "
           f"(unattributed: {sum(acc['unmatched'].get('DP16KD', {}).values())}); DPR16X4 {acc['dpr16x4_accounted']} / "
           f"{acc['dpr16x4_total']}.", "",
           f"**No frame buffer.** Data storage (everything but ROMs): **{data_bits} bits**, of which line buffers "
           f"{res['line_buffer_bits']}; one 256x256 reference+test frame pair alone would be {W * H * 16} bits "
           f"({data_bits / (W * H * 16) * 100:.1f} % of one pair; {data_bits / (W * H * 8) * 100:.1f} % of a single "
           "8-bit frame). The reference image is streamed with the test image (it is not stored on chip): the "
           "only memory that grows with the second channel is L1's line buffer (3 row slots x MAX_W x 16 bit "
           "instead of 8 bit). Every memory depth is a function of MAX_W or a constant; none depends on the image "
           "height (the 256x512 frames of the regression run on the same hardware).", ""]
    (ROOT / "reports/pcb_resources.md").write_text("\n".join(md))
    print("\n".join(md[:20]))


if __name__ == "__main__":
    main()
