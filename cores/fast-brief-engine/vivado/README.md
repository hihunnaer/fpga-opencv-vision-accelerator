# Vivado out-of-context build (Zynq-7020)

> **NOT RUN — must be executed on the Vivado host (Vivado 2024.1); no results are claimed.**
> Vivado is not available in the environment where this repository was developed. Every
> resource, timing and power figure for Xilinx parts must come from actually running these
> scripts; none are quoted anywhere in this project until that has happened.

## What it does
`build_ooc.tcl` synthesizes and implements `fbe_top` (all `rtl/*.sv`, include dir `rtl/`,
`SYNTHESIS` defined) **out of context** for `xc7z020clg400-1` with a 150 MHz clock on `clk`, then
writes:

| file (build/vivado/p<PATCH>/) | content |
|---|---|
| `util_synth.rpt`, `util_impl.rpt` (+ `_hier`) | LUT / FF / BRAM / DSP utilisation |
| `timing_summary.rpt`, `timing_paths.rpt` | WNS/TNS, worst paths |
| `power.rpt` | vectorless power estimate (rough; no SAIF) |
| `ram.rpt`, `drc.rpt` | BRAM mapping, DRC |
| `summary.txt` | one line: WNS and the Fmax estimate `1000/(period - WNS)` |
| `post_synth.dcp`, `post_route.dcp` | checkpoints |

OOC caveats: no I/O buffers or pin placement; I/O paths get a half-period input/output delay.
Results describe the IP block, not a complete Zynq PS+PL system.

## How to run (on the Vivado host)
```bash
source /tools/Xilinx/Vivado/2024.1/settings64.sh
vivado/run.sh            # PATCH=25 and 31 at 150 MHz
vivado/run.sh 200        # other target clock
# single run:
vivado -mode batch -source vivado/build_ooc.tcl -tclargs 25 150
```
For a 640x480-sized build (fewer line-buffer BRAMs), add `-generic MAX_W=640 -generic MAX_H=480`
to `synth_design` in `build_ooc.tcl`.

## Vitis Vision `xf::cv::fast` comparison (plan, NOT RUN)
The plan is written out at the end of `build_ooc.tcl`: an HLS wrapper around
`xf::cv::fast<NMS=1, XF_8UC1, 480, 640, XF_NPPC1>` built with vitis_hls 2024.1 for the same part
and clock, C-simulated on the same frames as `model/check_fast_vs_cv2.py`, and compared on
resources, Fmax, throughput, latency and keypoint parity with OpenCV. Known differences (mask
output with no score stream; possibly different NMS, border and score conventions) are to be
measured and reported, not assumed away.

## Status
| item | status |
|---|---|
| build_ooc.tcl / run.sh | written, **never executed** |
| Vitis Vision comparison | plan only, **never executed** |
| Xilinx resource / timing / power numbers | **none claimed** |

The open-source ECP5 flow (`syn/synth_ecp5.sh`, Yosys + nextpnr) is the one that has been run in
this repository; see `build/reports/synth.md`.
