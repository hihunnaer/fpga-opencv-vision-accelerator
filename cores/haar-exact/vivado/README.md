# vivado/: Zynq-7020 build scripts (not run)

> **NOT RUN: to be executed on a Vivado host (Vivado 2024.1); no results are claimed.**
> **尚未執行，需在裝有 Vivado 的主機上跑（Vivado 2024.1）；此處不宣稱任何結果。**
>
> These files were written on a machine without Vivado. No synthesis, timing or utilization
> numbers from Vivado exist in this repository. All measured numbers come from the open-source
> ECP5 flow (`syn/`, Yosys + nextpnr).
> 這些檔案在沒有 Vivado 的機器上撰寫。本專案沒有任何來自 Vivado 的合成、時序或資源使用數據；
> 所有實測數據都來自開源 ECP5 流程（`syn/`，Yosys + nextpnr）。

## Files / 檔案

| file | purpose |
|---|---|
| `build_zynq.tcl` | Non-project batch flow: reads `rtl/*.sv` (include dirs `rtl/gen`, `rtl`), top `haar_top`, generics NENG/NCOPY/MAX_W/MAX_H/COEF_AW/ROM_FILE, part `xc7z020clg400-1`. Runs `synth_design -mode out_of_context`, then `opt_design`, `place_design`, `phys_opt_design`, `route_design`. Writes checkpoints and reports to `vivado/reports/<tag>/`. |
| `haar_top.xdc` | `create_clock -period 10.000` (100 MHz) on `clk`. All other ports are false paths. **Not pinned to a board**: no PACKAGE_PIN or IOSTANDARD. 未綁定開發板。 |

## How to run (on a Vivado host) / 執行方式

```
cd haar-exact
make rom                                   # makes sure rtl/gen/cascade_rom.hex exists
vivado -mode batch -source vivado/build_zynq.tcl
vivado -mode batch -source vivado/build_zynq.tcl -tclargs NENG=2 NCOPY=1     # smaller config
vivado -mode batch -source vivado/build_zynq.tcl -tclargs IMPL=0             # synthesis only
```

Reports go to `vivado/reports/e<NENG>c<NCOPY>_<W>x<H>/`: `utilization_{synth,route}[_hier].rpt`,
`timing_{synth,route}.rpt`, `ram_utilization_synth.rpt`, `clock_utilization.rpt`, `drc.rpt`,
`methodology.rpt`, `power.rpt`, and `post_{synth,route}.dcp`.

Things that may need a fix on the first run (untested):
- The quoting of the string generic `ROM_FILE` (`-generic {ROM_FILE="/abs/path"}`).
- `report_ram_utilization` is wrapped in `catch` in case its options differ in 2024.1.
- Out-of-context implementation leaves the ports unplaced. This is intended. Some DRC or
  methodology warnings about unplaced or unconstrained ports are expected.

## Why out of context / 為何使用 out-of-context

`haar_top` exposes AXI4-Stream in/out plus an AXI4-Lite CSR port, which is about 170 port bits.
That is more than the 125 user I/Os of the CLG400 package, and on a Zynq these ports would
connect to the PS/DMA on chip anyway. The build therefore estimates resources and
register-to-register timing of the core only. A real system needs a block design (PS7 + AXI DMA +
AXI interconnect) that is not part of this repository.
`haar_top` 的 AXI 埠約 170 bit，超過 CLG400 封裝的 125 個 user I/O；實際系統中這些埠會接到晶片內
的 PS/DMA，因此本流程只估計核心本身的資源與暫存器間時序。

## `(* no_rw_check *)` and expected BRAM mapping / BRAM 對應預期

`(* no_rw_check *)` on the memories in `rtl/haar_ram.sv` is a **Yosys** attribute. It tells
Yosys's memory mapper that read-during-write collisions between the ports need no bypass logic,
so the memory can map onto one ECP5 DP16KD. **Vivado does not use it.** At most it reports or
ignores an unknown attribute. Vivado infers block RAM from the coding templates directly and
never adds collision bypass logic. Cross-port same-address read/write behaviour is the
primitive's (undefined on a collision). The RTL guarantees that such collisions do not occur,
and a simulation assertion checks this.
`(* no_rw_check *)` 是 **Yosys 專用** 屬性（告訴 Yosys 不需產生 read-during-write 旁路邏輯），
Vivado 不會使用它；Vivado 依程式樣板直接推論 BRAM，本來就不加旁路邏輯，RTL 保證不發生同位址讀寫衝突。

Expected inference in Vivado (an **estimate** from the RTL, not measured). 7-series
RAMB36 = 36 Kb. The xc7z020 has 140 RAMB36 and 220 DSP48E1.

| memory (`E4C2`, 320x240) | shape | template | expected mapping |
|---|---|---|---|
| frame buffer `u_fb` | 76800 x 8 | `haar_ram_rw_r`: port A write/read (no-change), port B read | true dual-port BRAM, about 19 RAMB36 (4K x 9) |
| band copies `u_band` (NENG x NCOPY = 8) | 10272 x 18 each | `haar_ram_rw_r` | TDP BRAM, about 5 to 6 RAMB36 each, so about 40 to 48 in total. 10272 is just above 10240, so expect some RAMB18 or LUTRAM leftovers |
| cascade ROM `u_rom` (1 instance for NENG=4, SHARE=2) | 2913 x 159, 2 read ports, `$readmemh` | dual-port ROM | block ROM, about 15 to 18 RAMB36. Initialised from `ROM_FILE`, an absolute path passed by the script |
| coefficient tables `u_coef` | 16384 x 21 | `haar_ram_sdp` | simple dual-port BRAM, about 11 to 12 RAMB36 |
| producer line buffers `u_pdl` / `u_lbii` / `u_csq`, scale table `u_stab` | 7040x8, 321x18, 320x34, 512x32 | `haar_ram_sdp` | `u_pdl` about 2 RAMB36. The small ones may become LUTRAM (distributed RAM) unless `(* ram_style = "block" *)` is added |

The rough total is 80 to 100 RAMB36, so E4C2 at 320x240 should fit the 7020. **640x480 with
the on-chip frame buffer is not expected to fit**: the frame buffer alone is 307200 x 8, about
75 RAMB36, and each band copy grows to 20512 x 18. Use a smaller NENG/NCOPY, or move the frame
buffer to DDR. For comparison, the ECP5 E4C2 build uses 181 DP16KD (18 Kb each) and 39
MULT18X18D (`build/syn_e4c2/stat.txt`). The multipliers should map to DSP48E1.
粗估共需 80 到 100 個 RAMB36，E4C2 / 320x240 應可放入 7020。**640x480 且 frame buffer 放在晶片內時，
預期放不下**（frame buffer 本身約需 75 個 RAMB36）。

Each RAM wrapper has a single registered read output. This maps to the BRAM's synchronous
read (`DO*_REG = 0`). Vivado can absorb an extra pipeline register into `DO*_REG` only if
one follows in the RTL.
