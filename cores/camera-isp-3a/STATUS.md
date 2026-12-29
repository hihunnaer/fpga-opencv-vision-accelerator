# STATUS — camera-isp-3a

Version: **v2.6** (2026-12-22). This is the public summary. The detailed development log is not part of
this repository.

**Evidence:** `make all`: **52/52 gates passed**, in the development tree and again in a clean directory with
identical results. One JSON file per gate is in `reports/gates/`; `reports/summary.json` collects them.

**Never run on hardware.** No board, sensor or display was used. **Vivado / Vitis scripts are NOT RUN.**

## What is done

| Version | Content |
|---|---|
| v1.0-v1.2 | 1 px/clk ISP (BLC, DPC, AWB statistics, WB, MHC / bilinear demosaic, CCM, gamma, CSC), bit-exact Python twin, formal, ECP5 P&R; two review rounds |
| v1.3 | AE histogram and an AE + AWB loop through a sensor model |
| v1.4 | Lens-shading correction, YCbCr 4:2:2 output |
| v1.5 | 2 px/clk stripe wrapper (timing met at 74.25 MHz = 1080p60, simulation only) |
| v1.6 | ULX3S DVI demo top (bitstream generated, not tested on hardware) |
| v1.7 | AF statistics and firmware; AE + AWB + AF closed together on the RTL |
| v2.0 | MIPI CSI-2 receiver: 1/2/4 lanes, RAW8/10/12, ECC, CRC, async FIFO |
| v2.1-v2.4 | Embedded data (DT 0x12), YUV422 8-bit, ULX3S CSI-2 self-test build, xc7z020 Vivado TCL (NOT RUN) |
| v2.5 | Hardening: line-coverage gate for the CSI-2 receiver (98.71 %), ISP line coverage 100.00 % |
| v2.6 | VCX mode (4-bit virtual channel, 26-bit header ECC): implemented, off by default (`CTRL[8]` = 0), **wire format UNVERIFIED** |

Results are in the README. Bugs found on the way are in `docs/bug_log.md`.

## Limitations

* No hardware test of any kind. All timing numbers are nextpnr-ecp5 post-route results.
* The ECP5 D-PHY front end (`rtl/board/dphy_rx_ecp5.sv`) synthesizes, but nextpnr-ecp5 0.6 aborts while
  packing it. There is no PHY timing result.
* **VCX wire format UNVERIFIED.** The ECC columns of D24 / D25 are inferred, not taken from the
  specification. If their order is wrong, error-free VC 4-11 packets are dropped and counted in `ECC_BAD`.
  The tests cannot settle this, because the transmitter model uses the same inference. Check the ECC table
  of the CSI-2 v2.x specification before real use. Details: `docs/csi2.md`, "VCX".
* The 1 px/clk core (82.47 MHz, slowest seed) covers 1080p30. 1080p60 needs the 2 px/clk wrapper
  (79.01 MHz, slowest seed, against 74.25 MHz); no bitstream was generated for that wrapper.
* The receiver accepts one packet per HS burst (CSI-2 v1.x behaviour).
* Synthetic RAW flatters PSNR / dE, because the synthesizer and the pipeline share the CCM model.
* Gamma tables are not shadowed; firmware should write them between frames.
* The shadow-latch proof covers frame_guard + pipe_track + shadow_regs, not the whole `isp_top`.
* `docs/walkthrough.zh-TW.md` and docs/design-decisions.md
  may quote numbers from the version in which they were written. `reports/` and the README are current.

## Not done

* **LRTE (several packets without returning to LP):** not implemented. The byte-to-lane rules at packet boundaries were not
  found in a public source.
* deltaE2000 on the real ColorChecker with a fitted CCM, and a head-to-head with Infinite-ISP's Python
  pipeline.
* Any Vivado / Vitis run.

## Design choices worth knowing

* `m_axis` TDATA follows Xilinx UG934: `[7:0]=Y [15:8]=Cb [23:16]=Cr`; RGB is `[7:0]=G [15:8]=B [23:16]=R`.
* An aborted frame is zero-filled with a `drop` flag, so the line buffers stay frame-aligned; its AWB
  statistics are discarded. The model is `golden/isp_ref.py::guard_stream`.
* Statistics are acknowledged by writing 1 to STATUS[9] (`stats_ready`); reading has no side effect.
* Real crops use each crop's gray-world fixed point for WB, and Infinite-ISP's CCM converted to Q10.
* Licence holder: "Copyright (c) 2026 the author".
