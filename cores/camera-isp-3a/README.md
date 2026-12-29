# camera-isp-3a — streaming camera ISP in SystemVerilog, verified bit for bit

[繁體中文版 README](README.zh-TW.md)

**A 1-pixel/clock RTL camera ISP (RAW10/12 Bayer → YCbCr 4:4:4) with defect-pixel correction, Malvar-He-Cutler demosaic and a firmware-in-the-loop auto white balance. Every output pixel is bit-exact to a NumPy twin under five random back-pressure profiles. Two stages are bit-identical to OpenCV. The AWB loop closes through the simulated register file on a real 12-bit sensor capture. It places and routes at 82.5 MHz (slowest of 3 seeds) with open tools (nextpnr-ecp5). v1.7 completes 3A: AF contrast statistics in RTL, a lens/defocus model and a hill-climb firmware, with AE + AWB + AF closed together through the register file. v2.0 adds a MIPI CSI-2 receiver (1/2/4 lanes, RAW8/10/12, ECC/CRC, async FIFO): a real 1080p 12-bit capture sent as CSI-2 lane bytes comes out of the ISP bit-exact, byte clock 114 MHz (slowest of 3 seeds) on ECP5. Everything here is simulation, formal proof and open-tool place-and-route: the design has never run on a physical board, and the Vivado / Vitis scripts are NOT RUN.**

![Real 12-bit RAW through the simulated RTL](docs/img/hero_real_raw_to_rgb.png)

| Evidence | Result | Source |
|---|---|---|
| RTL vs Python twin | **0 mismatches** in 54.9 M pixels / 283 runs (2×2 … 2048×2048, 1920×1080, 21 directed corner tests), 4 CFA phases, both demosaic modes, 5 TREADY profiles, TVALID 50–100 %, 36 runs on real 12-bit captures | `reports/bitexact_matrix.csv` |
| Bilinear demosaic vs `cv2.cvtColor(COLOR_Bayer*2RGB)` | **0 mismatches** (interior): golden 22.8 M samples (8/10/16-bit, 4 phases); RTL tap 13/13 frames | `reports/oracle_checks.md`, `reports/gates/rtl_opencv.json` |
| CSC vs `cv2.COLOR_RGB2YCrCb` | **0 mismatches on all 16,777,216 colours**; RTL m_axis 53.5 M / 53.5 M pixels | same |
| AWB firmware loop (cocotb, Icarus) | statistics, gains and all output beats equal the twin on 16/16 frames × 2 scenes (the substantive check), plus a pipelined variant where the firmware writes gains **mid-frame** and the shadow registers apply them exactly one frame later (`dir_awb_pipelined_*`, bit-exact); gains within 1 LSB of the fixed point 7–8 frames after an illuminant step, which is structurally guaranteed by pre-WB statistics + a halving update, not independent evidence of loop quality | `reports/awb_convergence.csv` |
| Error injection (early/late EOL, missing/mid-frame SOF) | **32/32** cases: sticky bits, counters, emitted prefix and next good frame match the model | `reports/gates/error_injection.json` |
| P&R, LFE5U-85F-6 (nextpnr-ecp5) | 50 MHz gate met on 3/3 seeds; **Fmax 88.77 / 90.03 / 82.47 MHz** (74.25 MHz target met) | `reports/ppa.md` |
| Resources | 7,422 LUT4 · 7,158 FF · 30 DP16KD · 20 MULT18X18D · 128 LUT-RAM (AF) | `reports/ppa.md` |
| Formal (SymbiYosys) | skid buffer, frame_guard (MAX_W = 8), shadow latch: **BMC depth 24 + unbounded proof (abc pdr) + k-induction PASS**; 24/24 mutants killed; found 2 real RTL bugs (fixed) | `reports/gates/formal.json` |

![AWB loop: RTL output frames while the firmware converges](docs/img/awb_loop.gif)

*The real Indoor1 crop (160×120) streamed through the RTL in cocotb. After each frame the test reads the AWB statistics over AXI4-Lite, runs `golden/awb_fw.py`, and writes the WB gains. The gains take effect at the next SOF through the shadow registers. At frame 4 the raw R is scaled ×0.8 and B ×1.5 to simulate an illuminant change.*

![AWB convergence](docs/img/awb_convergence.png)

---

## 1. External-oracle exactness

Matching a twin you wrote yourself only proves that two things agree; both can share the same misconception. So the twin itself was checked against independent references **before** any RTL existed (`make golden`, `reports/oracle_checks.md`):

* **Bilinear demosaic interior == OpenCV** `cv2.cvtColor` with `COLOR_BayerRGGB2RGB / GRBG / GBRG / BGGR` (legacy aliases `COLOR_BayerBG2RGB` … give identical output), on uint8, 10-bit and 16-bit data in all four phases. Result: 0 mismatches in 22,766,004 samples. Only the interior is compared, because OpenCV's Bayer border handling differs from the reflect-101 used here.
* **BT.601 CSC == `cv2.COLOR_RGB2YCrCb`** on all 16,777,216 RGB colours: 0 mismatches in Y, Cr and Cb.
* **MHC demosaic** against an independent float Malvar-He-Cutler (written from the paper): max |Δ| = 1 LSB, and only at exact .5 rounding ties (768,972 ties in 14.9 M samples). Second opinion: `colour_demosaicing.demosaicing_CFA_Bayer_Malvar2004` is within 1 LSB on 100 % of the interior.
* **Window semantics** match `np.pad(mode='reflect')` on every frame size from 2×2 to 9×7, and CFA parity is preserved on every tap.

The same two OpenCV checks run again **on RTL taps** (`dbg_dem`, `dbg_gam`, `m_axis`). The demosaic check is fed RAW that was computed without the twin.

![Bilinear vs MHC from RTL output](docs/img/bilinear_vs_mhc_rtl.png)

## 2. Bit-exact twin under random back-pressure

`golden/isp_ref.py` models each stage as an int64 NumPy function; the chain is their composition. The Verilator C++ harness (`tb/verilator/`) streams frames into the RTL with these settings:

* seeded TVALID 50–100 %
* TREADY profiles {always, 90 %, 50 %, 10 %, bursty 64-cycle stalls}
* random BL, gains, CCM, gamma tables, DPC thresholds and bypass bits
* RAW10 and RAW12
* all four CFA phases, including real captures cropped at odd offsets so that real data covers GRBG, GBRG and BGGR

The harness compares every output beat (TDATA, TUSER, TLAST), both debug taps, and every status, counter and statistics register after each frame.

| Check | Number |
|---|---|
| Runs / pixels | 283 / 54,876,977, 0 mismatches |
| Frame sizes | 87 synthetic sizes from 2×2 to 2048×2048 (incl. 2×2048, 2048×2, 1920×1080) |
| Real 12-bit RAW runs (Infinite-ISP captures) | 36 (ColorChecker, Indoor1, Outdoor4; 160×120 / 640×480 / 1920×1080; 4 phases) |
| Functional bins | 126/126: 4 phases × border/interior × 5 profiles, DPC fires / does not fire, RAW bits × mode, error types, plus 36 spec-corner bins (each bypass, clamps/clips, W/H 2/3/2048, soft reset cases, stats freeze and ack race, held SOF, enable gating, gamma write mid-frame) |
| Verilator line coverage of `rtl/` | 100.00 % (615/615 points) |
| Window generator, exhaustive tiny frames | 837 frames (every W 2..9 × H 2..7 × 4 phases + large frames), 124,238 windows, 0 mismatches |
| Mutation check (window path) | 18/18 non-equivalent injected bugs caught |
| Throughput | W·H + 4W + 40 cycles/frame: 99.63 % efficient at 1080p |

## 3. AWB statistics and the firmware loop

The hardware gathers per-colour sums (36 b) and counts (22 b) of DPC-corrected, pre-WB pixels with `DARK < v < SAT`. The registers are double-buffered: at end of frame the new statistics become visible only if the previous ones were acknowledged (W1C of `stats_ready`, also in the same cycle); otherwise the visible bank stays frozen and a sticky overrun bit is set, so a LO/HI read can never be torn. There is a `stats_ready` interrupt. The firmware (`golden/awb_fw.py`) is gray-world with a damped update. The same Python function drives both the cocotb test and the twin.

| Scene | Step at frame 4 | Converged (within 1 LSB of its own fixed point) | Final gains R,G,B | RTL vs twin |
|---|---|---|---|---|
| Synthetic ColorChecker, RAW10 | 3200 K → 6500 K | frame 12 (+8) | 464, 256, 403 (fixed point 465, 256, 403) | 0 mismatches, 16 frames |
| Real Indoor1 crop, RAW12 | raw R ×0.8, B ×1.5 | frame 11 (+7) | 451, 256, 502 (fixed point 452, 256, 502) | 0 mismatches, 16 frames |

What the gate really checks is RTL == twin on statistics, gains and every output frame. The convergence part cannot fail by construction: the statistics are taken before WB, so the target does not depend on the gains, and the update g += (t − g) >> 1 halves any gap below 4096 to ≤ 1 LSB in ≤ 12 steps; it is kept as a regression check only. Gain-write timing is checked separately: `dir_shadow_input` writes WB gains and the CCM while frame k is still streaming in and checks that frame k uses the old values and frame k+1 the new ones, bit-exact. The convergence target is the firmware's own fixed point, **not** a neutral gray. On a ColorChecker-only scene gray-world is biased by design: the linear mean is R/G 1.248, B/G 0.885, which leaves gray patches at 6.3–7.9 ΔE00 (`reports/tradeoffs.md` §8). This is reported as a quality number only.

### 3b. AE + AWB: full 3A firmware loop through a sensor model (stretch)

![AE + AWB convergence](docs/img/ae_convergence.png)

The RTL also produces a **64-bin luma histogram**: BT.601 Y of the gamma output, bin = Y >> 2, 23-bit counts. It sits in a 128×23 two-bank RAM with per-bin "touched" flags, so no clear pass is needed. The histogram is published, frozen and discarded together with the AWB statistics through the same `stats_ready` hand-shake, and the firmware reads it via `AE_HIST_IDX` / `AE_HIST_DATA`.

`tb/cocotb/test_3a_loop.py` closes **both** loops through the simulated register file. After every frame the firmware reads the histogram and the AWB statistics from the RTL, then computes:

* **exposure** with `golden/ae_fw.ae_update`: mean luma toward a target of 110, a square-law step (display gamma ≈ 2), at most 2 stops per frame, damped;
* **WB gains** with `awb_fw.awb_update`.

The **next RAW frame is rendered by the sensor model from that exposure**: `raw = BL + min(SAT − BL, (s·E + 128) >> 8)`, applied to the real Indoor1 12-bit capture.

The scene starts 2.4 stops under-exposed. At frame 8 the light dims to 0.3× and turns bluish (raw R ×0.8, B ×1.5).

| Result | Value | Source |
|---|---|---|
| RTL vs twin | **20/20 frames** bit-exact: histogram, AWB statistics, exposure and gain sequences, every output beat | `reports/gates/ae_loop.json` |
| AE | mean luma within ±6 of the target **3 frames after the light step** (59 → 90 → 101 → 105 → … → 110); exposure 0.45× → 1.50× | `reports/ae_convergence.csv` |
| AWB | final gains 451/256/502 vs fixed point 452/256/502 | same |

![3A loop on the RTL](docs/img/ae_loop.gif)

### 3c. Lens-shading correction and YCbCr 4:2:2 output (stretch)

![LSC from RTL output](docs/img/lsc_rtl.png)

* **LSC** (`rtl/lsc.sv`, between BLC and the first window) applies a radial gain per CFA position:
  * `g = min(4095, 1024 + ((K[p]·r²) >> 16))`, with `r² = (x−CX)² + (y−CY)²`;
  * output `min(4095, (x·g + 512) >> 10)`;
  * 8 pipeline stages, 5 MULT18X18D; K = 0 gives the identity.

  Above, synthetic vignetting (corners at 0.45×) is undone by K = 513. The demo, the 4:2:2 mode below and every regression run that randomizes them are bit-exact to `isp_ref.stage_lsc`.
* **YCbCr 4:2:2** (`CSC_MODE = 2`) uses BT.601 co-sited chroma in UG934 order: `[7:0] = Y`, and `[15:8]` alternates Cb (even x) and the preceding even pixel's Cr (odd x).
  * The RTL check compares `m_axis` against **OpenCV's YCrCb of the gamma tap, subsampled the same way**. 4:2:2 is also randomized in the bit-exact regression, including odd widths.

### 3d. AF: contrast statistics + hill-climb firmware, full 3A closed loop (v1.7)

![AF focus pull: AE, AWB and AF closed together on the RTL](docs/img/af_focus_pull.gif)

**Hardware: `rtl/af_stats.sv`.**

* **Input:** the BT.601 luma of the gamma output, at the same tap as the AE histogram.
* **Filter:** `f = 2Y(x) − Y(x−1) − Y(x+1)`, reflect-101 at the line ends.
* **Coring:** `v = max(|f| − CORE, 0)`.
* **Output:** per zone, Σv and ΣY over **8×6 zones**. The window and zone size are configurable (`AF_WIN`, `AF_ZONE`), sums are 32-bit.
* **Publication:** published and frozen with the AWB/AE statistics; firmware reads via `AF_IDX` / `AF_DATA`.
* **Why this tap and filter:** see `docs/design-decisions.md` §11 (luma vs pre-demosaic G; 1-D line filter vs Sobel/Tenengrad; area).

**Lens model: `golden/lens_model.py`.**

* **Scene:** three depth planes (near 0.3–0.6 m, mid 0.9–2 m, far 3–8 m).
* **Lens positions:** 33 positions, `1/d_f(p)` linear from 10 m to 0.29 m.
* **Blur:** a thin-lens pillbox of radius `K·|1/d − 1/d_f(p)|`, rendered per plane in linear light.
* **Sensor:** the RAW12 sensor path and Poisson-Gaussian noise of `golden/raw_synth.py`, plus a fixed defect map.
* **Loop:** every lens move renders the next RAW.

**Firmware: `golden/af_fw.py`.**

* **Focus measure:** centre-weighted, brightness-normalised `FVn = (Σw·FV << 16) / Σw·Y`.
* **Coarse scan (step 4):**
  * A peak counts only if it is prominent and strong, with a lower value measured on both sides.
  * If one side of the range is exhausted without such a peak, the scan reverses.
* **Fine scan (step 1):** reverses back across the coarse best and stops after passing the fine peak.
* **3A coupling:** AF uses a frame only when AE/AWB moved by ≤ 1/8 since the previous frame.

| Result | Value | Source |
|---|---|---|
| AF statistics RTL vs twin | **0 mismatches**: all 96 zone values in 373 register read-backs during the bit-exact regression, 5 back-pressure profiles, random window/zone/CORE | `reports/gates/af_stats.json` |
| AF filter vs `cv2.filter2D([-1 2 -1], BORDER_REFLECT_101)` on the RTL gamma tap | **0 mismatches** on 54.6 M pixels / 1,064 frames; zone sums of the OpenCV response == twin (third OpenCV-exact stage) | same |
| AF convergence (twin, 60 synthetic scenes, random start) | **60/60 within ±1 lens step of the true best (57 exact)**; held-out set of 150 scenes: **146/150 (97.3 %)**; frames to finish: mean 12, median 12, p95 15, max 17 | `reports/gates/af_converge.json`, `reports/af_convergence.csv` |
| AE + AWB + AF together on the RTL (cocotb) | **28/28 frames RTL == twin** (statistics incl. all 96 AF values, exposure/gain/lens sequences, every output beat). Start: 0.25× exposure, unity WB under 3200 K, lens at 10 m. AF waits out the AE/AWB transient (4 frames), finishes at frame 17 on **lens 17 = true best = AE/AWB-frozen reference**; AE within ±6 from frame 2; AWB at its fixed point. In focus, FVn varies 9 % over ±½ stop vs 34 % for raw FV | `reports/gates/3a_full.json` |

![FV vs lens position](docs/img/af_curve.png)
![AF trajectories and frames histogram](docs/img/af_trajectory.png)
![3A loop](docs/img/af_3a.png)

### 3e. MIPI CSI-2 receiver: from the sensor's bytes to pixels (v2.0)

![CSI-2 end to end on a real 1080p capture](docs/img/csi2_e2e.png)

```mermaid
flowchart LR
  S["image sensor<br/>(D-PHY HS bursts,<br/>1/2/4 lanes)"] -->|"lane words + hs<br/>byte_clk"| A["csi2_aligner x4<br/>sync 0xB8, any bit phase"]
  A --> M["csi2_merge<br/>deskew + round robin"]
  M --> P["csi2_packet<br/>ECC SEC-DED, CRC-16,<br/>VC/DT/WC, FS/FE"]
  P --> U["csi2_unpack<br/>RAW8/10/12"]
  U --> F["async FIFO<br/>gray pointers"]
  F -->|"AXI4-Stream video<br/>ISP clk"| I["ISP (v1.7)<br/>DPC, AWB/AE/AF stats,<br/>MHC, CCM, gamma, CSC"]
  I --> D["DVI TMDS<br/>(ULX3S top)"]
```

`rtl/csi2_rx.sv` (+ `rtl/camera_isp_csi2_top.sv`) receives MIPI CSI-2 the way a sensor sends it: D-PHY lane words with an arbitrary bit phase per lane and lane skew, packets with a header ECC and a payload CRC. Its output is exactly the ISP's AXI4-Stream RAW input. Details, register map and the error-behaviour table: [`docs/csi2.md`](docs/csi2.md).

| Gate | Result | Source |
|---|---|---|
| End to end: RAW → `golden/csi2.py` TX model (packets, lanes, D-PHY bursts) → RTL receiver → RTL ISP **==** RAW → ISP twin | **77/77 runs, 152 frames, 5.29 M px, 0 mismatches**: 7 runs on real 12-bit captures (incl. 1920×1080 on 4 lanes), 1/2/4 lanes, RAW8/10/12 + YUV422, all 8 bit phases, random lane skew, 5 clock setups (byte_clk 125/100/50/≈74 MHz async + single clock), ISP back-pressure | `reports/gates/csi2_e2e.json` |
| Error injection | **1000/1000 seeds**: header 1-bit (corrected, pixels exact) / 2-bit (dropped, counted), payload (CRC_ERR), truncated bursts, unknown DT, wrong WC, foreign VC; receiver stream and every counter == packet-level reference, 0 hangs, the next clean frame bit-exact through the ISP | `reports/gates/csi2_errors.json` |
| CRC / ECC units | CRC (8/16/32 bit per clock) == bit-serial on 300,000 random packets; ECC on 100,000 headers × all 30 single + 435 double errors; both CSI-2 spec CRC examples | `reports/gates/csi2_units.json` |
| Formal (SymbiYosys) | ECC SEC-DED **for every header**; parallel CRC == serial for all inputs; aligner locks at every bit phase; async FIFO with two free clocks (no overflow / underflow, synchronized pointers never ahead); 10/10 mutants killed | `reports/gates/csi2_formal.json` |
| CDC | 60/60 runs with random clock ratios (f_byte / f_isp 0.38..3.15) | `reports/gates/csi2_cdc.json` |
| P&R, ECP5, two clocks, no `--timing-allow-fail` | **byte_clk 114.2 / 116.8 / 115.7 MHz** (gate 100 MHz = 800 Mbps/lane at 1:8), ISP clk 87.9 / 88.9 / 81.4 MHz (v2.6; embedded data + YUV422 + VCX, bug_log #39–#41) | `reports/csi2_ppa.md` |
| Line coverage of the receiver RTL (v2.5) | **98.71 %** (305/309 points) over 1197 runs (incl. 119 in VCX mode); the first measurement (94.50 %) exposed untested `lane_ce`, CSR read-back and STATUS clear, now tested; the 4 points left are explained in `docs/csi2.md` | `reports/gates/csi2_coverage.json` |

* **Sensor cannot be stalled:** the 2048-pixel FIFO absorbs a line burst; the measured overflow threshold matches the backlog model `W − T_line/T_isp` per line (`reports/gates/csi2_fifo.json`), and an overflow is counted with a sticky status bit instead of a hang.
* **Independent checks of the wire format:** the header-ECC equations equal gatecat/CSI2Rx (formerly daveshah1) bit for bit; RAW10/12 packing follows the Linux V4L2 docs; the CRC matches the CSI-2 specification examples.
* **Embedded data (v2.1):** DT 0x12 lines (any length) are CRC-checked and kept out of the pixel path; the first one after each FS is captured into a 32-byte CSR window (`EMB_DATA0..7`, `EMB_INFO`). They are mixed into the e2e and error-injection runs, and a 2000-seed model check covers them.
* **YUV422 8-bit (v2.2):** DT 0x1E (UYVY on the wire, per V4L2 `UYVY`) bypasses the Bayer ISP and comes out on `m_axis` as `{8'h00, C, Y}`, the ISP's own 4:2:2 format. It is byte-exact on 16 RTL runs (1/2/4 lanes, 5 clock setups, back-pressure, a realistic 640×480 frame) and a 2000-seed model check.
* **Zynq-7020 (v2.4):** `scripts/vivado/xc7z020_csi2.tcl` / `.xdc` are written but **NOT RUN** (no Vivado here). The 7-series D-PHY front end needs the external resistor network of XAPP894; see [`docs/vivado_xc7z020.md`](docs/vivado_xc7z020.md).
* **VCX, 4-bit virtual channel (v2.6), wire format UNVERIFIED:** optional (`CTRL[8]`, off by default). The ECC columns of the two extra header bits are inferred, not taken from the CSI-2 specification, because no public source was found. The RTL is proven and tested to do what is documented, but only against this repository's own transmitter model. If the inferred order is wrong, error-free VC 4-11 packets are dropped and counted in `ECC_BAD`. See "VCX" in [`docs/csi2.md`](docs/csi2.md).
* **Contract: one packet per HS burst.** This is CSI-2 v1.x behaviour: TI application note SDAA236 (DS90UB960-Q1): "Between long and short packets, and between different long packets, the CSI-2 transmitter must enter low-power state (LPS)" (https://www.ti.com.cn/document-viewer/cn/lit/html/SDAA236/GUID-154C61D8-BA7F-4105-9807-F7CF3004853F). Sending several packets without returning to LP is the LRTE feature of CSI-2 v2.0+, which this receiver does not support (a v2.x stretch item).
* **Not done:** no hardware. The ECP5 D-PHY front end (`rtl/board/dphy_rx_ecp5.sv`, IDDRX2F 1:4) synthesizes, but nextpnr-ecp5 0.6 aborts while packing it, so there is no PHY timing result.

## 4. Defect-pixel correction

![DPC threshold sweep](docs/img/dpc_sweep.png)

* Real captures, full frame, T = 256: **2** fires on the clean ColorChecker, **92** on the '100 DPs' ISO100 capture and **3,373** on the ISO2500 capture. The expected ordering (100DPs > clean, ISO2500 highest) holds for T ≤ 384 (8 of 11 thresholds). Above that, ISO2500 noise fires less than the real defects do (`reports/dpc_sweep.csv`).
* Synthetic 0.05 % hot/dead pixels: recall 0.69 at T = 256 (hot 0.95, dead 0.42; a dead pixel in a dark region cannot be told from the scene). The false-correction rate is 0.93 %, or 0.063 % without the zone plates.
* Known limitation, found by measurement: with reflect-101 borders, the ±2 same-colour tap of a pixel 1 px from a border reflects onto the pixel itself, so a defect there can never fire (`docs/design-decisions.md` §1).

![DPC before/after](docs/img/dpc_before_after.png)

## 5. PPA (open tools)

Yosys 0.33 `synth_ecp5` + nextpnr-ecp5 0.6, LFE5U-85F-6 CABGA381, `rtl/pnr_wrapper.sv` (LFSR-driven inputs, XOR-folded outputs).

| Resource | Used | Device |
|---|---|---|
| LUT4 | 7,422 (AF 2,743) | 83,640 |
| FF | 7,158 | 83,640 |
| DP16KD | 30 (2 window generators × 4 line buffers × 2, gamma 3 × 4, AE histogram 2) | 208 |
| MULT18X18D | 20 (CCM 9, CSC 5, LSC 5, WB 1) | 156 |
| LUT RAM (DPR16X4) | 128 (AF zone memories) | - |

| Seed | Fmax (MHz) | 50 MHz gate (no `--timing-allow-fail`) | 74.25 MHz |
|---|---|---|---|
| 1 | 88.77 | PASS | met |
| 2 | 90.03 | PASS | met |
| 3 | 82.47 | PASS | met |

![Per-stage resources](docs/img/resources_per_stage.png)

The first P&R run missed 74.25 MHz (62.8–66.5 MHz). The cause was gamma EBR → bypass mux → combinational CSC multiplier. A single output register fixed it, and the full regression was re-run (`docs/bug_log.md` #3). Adding AF first cost a lot of Fmax (52.9–55.0 MHz), which was fixed without added latency (`docs/bug_log.md` #32). The limiter is now the AWB statistics tap on seeds 2 and 3 and the DPC output on seed 1 (`reports/ppa.md`). An `ecppack` bitstream is produced but was **not tested on hardware**. The Yosys `synth_xilinx` estimate for xc7z020 is 5,381 LUT, 5,135 FF, 11 RAMB36 + 2 RAMB18, 20 DSP48 (an estimate, not Vivado).

### 5b. 2 px/clk for 1080p60 (stretch)

`rtl/isp2_top.sv` processes **two pixels per clock** by splitting the frame into two vertical stripes, one per copy of the 1 px/clk core.

* **Stripe overlap:** the stripes overlap by 6 columns (4 until v1.6). Four cover the reach of the two 5×5 windows (DPC ±2, then demosaic ±2), so every kept pixel is the full-frame result. AF needs one more column for its `[-1 2 -1]` filter at the seam, rounded up to 6 to keep the CFA phase (bug_log #34). The per-lane AF zone values add up to the full-frame values exactly, like the AWB sums and AE histogram.
* **Per-lane registers:** each lane gets `X_OFFSET`, so LSC sees global x, and a statistics column window (`STATS_X0/X1`), so the two lanes' AWB sums/counts and AE histograms **add up exactly** to the full-frame statistics.
* **Wrapper plumbing:** a 2 px→1 px input demux with per-lane FIFOs and a pairing/merge stage with output FIFOs. The FIFOs (`rtl/sfifo.sv`) are first-word-fall-through, built from simple-dual-port EBR.

| Check | Result | Source |
|---|---|---|
| Bit-exact vs the **full-frame** twin | **36/36 runs, 14.7 M px, 0 mismatches**; sizes 16×8 … 1920×1080, real 12-bit captures, all 5 TREADY profiles, random LSC/4:2:2/bypass | `reports/ppc2.csv` |
| Per-lane statistics | AWB sums/counts, AE histogram bins and AF zone values of each lane equal the windowed twin; the two lanes sum to the full frame | `tb/verilator2/run_2ppc.py` |
| Throughput | 1.909 px/clk at 1080p including the gamma-table loads (2 × 3 × 4096 register writes) | `reports/gates/ppc2_bitexact.json` |
| P&R at **74.25 MHz = 1080p60** (148.5 Mpx/s), no `--timing-allow-fail` | **met on 3/3 seeds**: 82.25 / 79.01 / 84.85 MHz (bug_log #38, #41) | `reports/ppc2_ppa.md` |
| Resources (LFE5U-85F) | 14,994 LUT4 · 15,258 FF · 54 DP16KD · 40 MULT18X18D · 256 LUT-RAM. Until v1.6 the P&R wrapper never read some registers, so synthesis pruned the gamma readback port; the earlier 9,089 LUT4 / 42 DP16KD / 77.5–82.8 MHz were for that pruned design (`docs/bug_log.md` #33, #35) | same |

* **Timing closure:** the first P&R of the wrapper reached only 50.9 MHz. Three timing bugs had to be fixed, each found from a critical-path report (`docs/bug_log.md` #26–28):
  * registered stripe geometry;
  * a FIFO prefetch that no longer depends on the consumer's ready;
  * one extra register stage in each of DPC, CSC and LSC.
* **Limitations:** the wrapper assumes well-framed input and lane widths that change only while idle. Its bitstream was not generated, and nothing was tested on hardware.

### 5c. ULX3S DVI demo top (stretch) - bitstream generated, **NOT tested on hardware**

![Frame decoded from the simulated TMDS stream](docs/img/dvi_decoded.png)

`rtl/board/` holds a complete board top for the ULX3S (ECP5-85F).

* **Pipeline:** a RAW12 Bayer test-pattern source (scrolling colour bars + grey ramp) → `isp_top` → an output FIFO → 640×480@60 timing → three DVI TMDS encoders → 10:1 serialization with `ODDRX1F` on a 125 MHz PLL clock.
* **Configuration:** a small AXI4-Lite master configures the ISP at power-on, including the three sRGB gamma tables from a ROM.
* **Frame lock:** the display locks to the ISP's SOF and resynchronizes if it ever slips.

| Check | Result |
|---|---|
| Python TMDS decoder on the Verilator-simulated symbol stream (`tb/board/tmds_decode.py`) | every symbol a valid TMDS data symbol or control token; 800×525 timing, 96-clock hsync, 2-line vsync; running disparity ≤ 8 |
| Decoded images vs the twin (test pattern → `isp_ref.run_chain` → gamma RGB) | **6/6 consecutive frames bit-exact** (frames 0-5 of the scrolling pattern) |
| P&R (`rtl/board/ulx3s.lpf`) + `ecppack` | met at 25 MHz pixel / 125 MHz shift clock (Fmax 45.8 / 254 MHz, 0 nextpnr warnings); `build/ulx3s/ulx3s_dvi.bit` generated |

**CSI-2 self-test build (v2.x, `CSI2=1`, `build/ulx3s/ulx3s_csi2_dvi.bit`, NOT tested on hardware).**

![CSI-2 self-test decoded frame](docs/img/dvi_csi2_decoded.png)

ULX3S has no MIPI connector. This build puts the whole link inside the FPGA: test pattern → `rtl/board/csi2_tx_lite.sv` (1 lane, RAW8; header ECC and CRC from the formally proven `csi2_ecc` / `csi2_crc`; D-PHY at word level) → `csi2_rx` → ISP → DVI. The transmitter is paced like a sensor that cannot be stalled: one line per display line, 6 lines ahead of the display, which covers the ISP's 4-line latency. `led[4]` lights on any receiver error and `led[5]` blinks with its frame counter.

| Check | Result |
|---|---|
| Decoded DVI frames vs the twin of the RAW8 pattern (`tmds_decode.py --csi2`, gate `dvi_csi2_loopback`) | **6/6 frames bit-exact**, receiver FRAMES = 6, CRC / ECC / FIFO-overflow / TX-underrun = 0 |
| P&R + `ecppack` (gate `ulx3s_csi2_bitstream`) | met at 25 / 125 MHz (Fmax 44.2 / 256 MHz), 0 nextpnr warnings |


The pin constraints were checked line by line against the official ULX3S file (emard/ulx3s (master) `doc/constraints/ulx3s_v20.lpf`, sha256 `625b462ca41465881dbe0c0f9914ec664a2ac6fea8d3e781e9e6e1bbbdacb6fd`): every pin used matches; the LED IOBUFs gained `PULLMODE=NONE` to match it. Only `gpdi_dp` is driven (LVCMOS33D makes `gpdi_dn`). The bitstream has **never** been loaded on a board.

## 6. Formal verification

SymbiYosys (built from the yosys-0.33 tag), engines `smtbmc z3` and `abc pdr` only:

| Target | Properties | Result |
|---|---|---|
| skid buffer | no loss / duplication / reordering (anyconst-tracked beat), TVALID held, data stable under stall, occupancy ≤ 2 | BMC 24 ✓, abc pdr ✓, k-ind (k=8) ✓, 6/6 covers |
| frame_guard (MAX_W = MAX_H = 8) | frames handed downstream have exactly W·H pixels, SOF only into an empty pipeline, error → one sticky bit + ERRORS+1, fill only after abort; beat-by-beat equivalence with the Python `guard_stream` model | BMC 24 ✓, abc pdr ✓, k-ind (k=6) ✓, 13/13 covers |
| shadow latch | shadow changes only on the SOF latch strobe and then equals the live registers | BMC 24 ✓, abc pdr ✓, k-ind (k=4) ✓ |
| shadow_top (frame_guard + pipeline tracker + shadow latch) | the shadow set changes only while the pipeline is empty | abc pdr ✓, BMC 24 ✓, covers ✓ |

Formal found two bugs that 45 M simulated pixels did not: beats were accepted during the 32-cycle soft-reset stretch, and an out-of-range WIDTH/HEIGHT could hang the fill. Both are fixed and the properties are now proven unbounded (`docs/bug_log.md` #12–13). A third check (`drop_ready`) documents an accepted spec deviation. Non-vacuity: every cover is reached and 24/24 one-line RTL mutants are killed. `make formal` takes about 2.5 min (`docs/notes_formal.md`).

## How it compares (honest)

Each claim was checked against the comparator's current repository (blobless clones; commits cited in `docs/positioning.md`, which has an evidence pointer for every cell).

| | Open RTL | DPC in RTL | HW AWB stats + FW loop co-simulated with RTL | Demosaic | OpenCV-exact oracles | Bit-exact twin vs RTL | Random back-pressure | Formal | Open-tool P&R | px/clk, Fmax |
|---|---|---|---|---|---|---|---|---|---|---|
| **this repo** | yes | yes | yes / **yes** (cocotb, 16 frames × 2 scenes) | MHC + bilinear | **yes** (2 stages, RTL taps too) | yes (full chain, 54.9 M px) | yes (5 profiles) | **yes** (3 blocks) | **yes** (nextpnr-ecp5) | 1 (82.5 MHz, slowest seed) or 2 via stripes (79.0 MHz, slowest seed; 1080p60 needs 74.25 MHz), ECP5-85 speed 6 |
| openISP (`231add9`) | yes | yes | yes / no (firmware test uses Python statistics) | MHC | no | yes | yes | not found | Vivado only | 2, 250 MHz OOC (XCK26) |
| Infinite-ISP (`c620b32`) | request-access only | model only (public) | not found | MHC | no | claimed (private) | not verifiable | not found | not verifiable | not stated |
| AMD mini-isp (`ac83de9`) | yes | no (README ❌) | no (README ❌) | MHC | no (cv2 for I/O; exact vs colour-demosaicing) | per block; full pipeline unchecked | yes | not found | Yosys synth + Vivado | 1/2/4, "up to 500 MHz" |

**What they do better:**
* **openISP:** many more stages (denoise, edge enhancement, AF), 2 px/clk at 250 MHz, a Linux driver and a KV260 board demo at 4K30.
* **mini-isp:** up to 4 px/clk at 500 MHz-class, HDR decompanding, packaged Vivado IP and a board demo.
* **Infinite-ISP:** the widest algorithm set, plus tuned real-sensor configurations.

This project is deliberately narrower. Its value is the **evidence**: formal, OpenCV equality, open-tool P&R, and a firmware loop co-simulated with the RTL.

## Architecture

```text
s_axis_raw  TDATA[15:0] RAW10/12 LSB-aligned, TUSER[0]=SOF, TLAST=EOL
 -> frame_guard (x/y vs shadowed WIDTH/HEIGHT; early/late EOL, missing/mid SOF -> sticky W1C, zero-fill + drop flag)
 -> BLC  max(x - BL[pos], 0) << (12 - RAW_BITS)
 -> LSC  radial gain 1024 + (K[pos]*r^2 >> 16), u2.10 (stretch; identity at reset)
 -> WIN5 #1 (5x5, reflect-101, 4 line buffers SDP) -> DPC (8 same-colour neighbours, median-of-4 correction)
 -> AWB_STATS tap (R, G, B: 36 b sums + 22 b counts, double-buffered, overrun bit)
 -> WB  min(4095, (x*g + 128) >> 8), g u4.8, one multiplier
 -> WIN5 #2 -> DEMOSAIC (MHC shift-add | bilinear, OpenCV-exact) -> RGB 3 x u12
 -> CCM 3x3 s16 Q10 (9 MULT18X18D)
 -> GAMMA 3 x 4096x8 LUT (port A pipeline read, port B AXI read/write)
 -> CSC BT.601 full range (== cv2 RGB2YCrCb) | RGB pass-through
    (+ AE tap: 64-bin histogram of Y >> 2, published with the AWB statistics; CSC_MODE 2 = YCbCr 4:2:2)
 -> 2-entry registered-ready skid buffer -> m_axis TDATA[23:0] (UG934: [7:0]=Y [15:8]=Cb [23:16]=Cr)
AXI4-Lite: generated from regmap.py (SV include, Python dict, Markdown, C header); all RW registers latched at SOF.
```

* **Flow control:** one global clock enable, driven by a flop: the skid buffer's registered ready.
* **Frame boundaries:** a new SOF is accepted only into an empty pipeline. This is what makes the SOF shadow registers exact, at a cost of 4 lines + 40 cycles per frame (0.37 % at 1080p).
* **Specs:** stage contracts are in `docs/spec.md` and the register map in `docs/regmap.md`. Measured design trade-offs are in `docs/design-decisions.md`.

## Reproduce

```bash
./run_all.sh          # toolchain (apt + venv + SymbiYosys), real-RAW sparse clone, then `make all`
make all              # every gate; exits non-zero on any failure; writes reports/summary.json
make data golden unit sim formal synth pnr csi2 docs   # individual stages
make dist             # dist/camera-isp-3a.zip (sources only)
```

Step by step, on a Debian/Ubuntu machine whose apt packages match the versions in the table:

1. `git clone` this repository and `cd` into it.
2. `scripts/setup.sh` (called by `run_all.sh`). It runs `apt-get install` **only as root**; otherwise install the packages it lists yourself. It creates `.venv`, builds SymbiYosys (tag `yosys-0.33`) into `tools/sby`, and downloads the real RAW captures from the Infinite-ISP repository into `data/ext/`. It needs network access to the apt and PyPI mirrors and github.com.
3. `make all`. On the 4-core reference machine a full run takes between one and two hours.

| Tool | Version of the reported run (`reports/versions.txt`) |
|---|---|
| Yosys / SymbiYosys | 0.33 / tag `yosys-0.33` |
| nextpnr-ecp5 / prjtrellis (`ecppack`) | 0.6 / 1.4 |
| Verilator / Icarus Verilog | 5.020 / 12.0 |
| Z3 | 4.8.12 |
| Python / NumPy / OpenCV / cocotb | 3.13.18 / 2.5.5 / 5.1.0 / 2.1.0 |
| yowasp-yosys (xc7 estimate only) | 0.71 |
| Infinite-ISP data | commit `c620b32adaa77566735143341bdf197797b238e1` |

`setup.sh` pins OpenCV, cocotb and SymbiYosys. The other Python packages, the apt packages and the Infinite-ISP commit are **not** pinned, so compare your `reports/versions.txt` with the table if a number differs; Fmax in particular depends on the exact Yosys / nextpnr version.

**Last full run of this version (v2.6):** `make all`, **52/52 gates passed**, in the development tree and again in a clean directory with identical results. The numbers in this README are from that run, except where the text says they are from an earlier version.

Real 12-bit captures are required: `make data` fails if the Infinite-ISP clone is missing, unless you opt in to a synthetic-only run with `make all SYNTHETIC_ONLY=1` (then `reports/summary.json` says `synthetic_only: true`). Toolchain versions are in `reports/versions.txt`: Yosys 0.33, Icarus 12.0, Verilator 5.020, nextpnr-ecp5 0.6, OpenCV 5.1.0.95, cocotb 2.1.0. cocotb runs on Icarus only, because cocotb 2.1 needs Verilator ≥ 5.036. Full frames run in the Verilator C++ harness.

**Vivado / Vitis (needs a Vivado host): NOT RUN.** `scripts/vivado/build_ooc.tcl` (xc7z020clg400-1, 148.5 and 74.25 MHz out-of-context), `scripts/vivado/package_ip.tcl` (IP packaging + Zynq PS7/VDMA/VTC example block design) and `scripts/vivado/xc7z020_csi2.tcl` are provided but **have never been executed**. No number in this repository comes from them.

## Limitations

* **Synthetic RAW flatters the metrics.** The inverse-ISP synthesizer uses the same CCM model as the pipeline. Real-capture results are reported separately and never mixed into the synthetic PSNR/ΔE.
* **1080p60 needs the 2 px/clk stripe wrapper** (§5b: timing met at 74.25 MHz on ECP5, simulation-verified, not tested on hardware). The 1 px/clk core alone covers 1080p30.
* **AE is a simple mean-luma loop on a deterministic sensor model** (no real sensor, no gain/integration-time split, no metering weights). Lens shading is a single radial term per CFA position (no mesh). There is no denoise or sharpening. AWB is gray-world, which cannot neutralize a ColorChecker-only scene.
* **Border handling:** DPC cannot fire 1 px from a border (reflect-101). OpenCV equality holds on the interior only.
* **Gamma tables are not shadowed.** A write takes effect immediately: in a frame in flight each pixel uses the old or the new entry (each entry switches once, in raster order), later frames use the new table, nothing stalls (tested by `dir_gamma_midframe`). Firmware should write them between frames; there is no hardware guard.
* **Not tested on hardware.** The flow generates bitstreams (the 1 px/clk P&R wrapper, the ULX3S DVI demo and the ULX3S CSI-2 self-test; none is committed), but no board, sensor or display was ever used; the ULX3S pins were checked against the official constraint file (§5c).
* **VCX wire format UNVERIFIED** (§3e): the D24 / D25 ECC columns are INFERRED, not taken from the CSI-2 specification. They must be checked against the ECC table of the CSI-2 v2.x specification before use with a real sensor. LRTE is not implemented.

## Credits and citations

* H. S. Malvar, L. He, R. Cutler, "High-quality linear interpolation for demosaicing of Bayer-patterned color images", ICASSP 2004.
* T. Brooks et al., "Unprocessing Images for Learned Raw Denoising", CVPR 2019 (the inverse-ISP idea behind `golden/raw_synth.py`).
* 10xEngineers **Infinite-ISP** (Apache-2.0): the real 12-bit captures in `in_frames/normal` and their configs (black level 200, CCM). They are fetched at build time and never committed; only derived figures (`docs/img/`) and the 3x3 CCM values are published.
* **openISP** (cruxopen-labs) and **fast-openISP** (QiuJueqin): ISP pipeline references.
* AMD **mini-isp**: a reference for an open FPGA ISP feature set.
* **OpenCV** (`cv2.cvtColor`) is the external oracle. **colour-demosaicing** provides a second MHC reference.
* Test images: scikit-image `astronaut`, `coffee`, `chelsea`, `rocket`; scikit-learn `china.jpg`, `flower.jpg` (CC BY 2.0).
* Sources, licences and the list of affected files: [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md).

MIT License, Copyright (c) 2026 the author. Third-party material keeps its own licence.
