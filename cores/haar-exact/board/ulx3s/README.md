# ULX3S DVI demo (spec stretch 3)

> **Status: bitstream built, NOT tested on hardware.** Nothing here has run on a ULX3S. What
> was checked: a full-chip simulation of the demo logic (below), and synthesis, place and route
> and timing for the LFE5U-85F, followed by `ecppack`.

[繁體中文 ↓](#繁體中文)

![simulated DVI frame](doc/sim_frame_320x240.png)

*This frame was decoded from the simulated TMDS bit streams of the demo top (Verilator), not
photographed from a monitor. It shows the 320x240 test image (skimage `astronaut`, cropped to
4:3) upscaled 2x in gray, with the 44 raw detection windows of one detector frame in green.
These are the raw windows, the same as `detectMultiScale(..., minNeighbors=0)`, so they include
the usual false positives. Grouping into final boxes is the driver's job; this demo does not
group.*

## What it does

`rtl/haar_top.sv` is used unchanged, with the gate configuration NENG=2, NCOPY=2, MAX 320x240,
COEF_AW=13, at 50 MHz. Everything else is in `board/ulx3s/`:

| block | clock | what |
|---|---|---|
| `ecp5_pll` | 25 MHz in | EHXPLLL, VCO 500 MHz: 125 MHz (TMDS DDR), 25 MHz (pixel), 50 MHz (detector) |
| `demo_cfg_seq` | 50 | Replays `driver/haar_driver.py` `Config(320,240).csr_writes(bank=0)` over AXI4-Lite once after reset: 5,697 writes (25 scale entries, 5,588 coefficients, the registers, then `CTRL = enable \| commit`). It is stored as a 32-bit data ROM plus 4 run-length address segments. The generator checks that segments + data expand back to exactly the driver's list. |
| `demo_stream` | 50 | Sends the test image from ROM as AXI4-Stream video, forever (TUSER = SOF, TLAST = EOL), with back-pressure handled by a credit FIFO |
| `haar_top` | 50 | The detector. Each frame produces window records plus a trailer. |
| `demo_overlay` | 50 | Record FIFO (512 x 32, one EBR). For every frame it clears the back overlay bank (1 bit per image pixel), draws each window record as a 1-pixel outline, and on the trailer makes that bank the front bank. |
| `demo_video` | 25 | 640x480@60 (800x525, negative syncs). Image ROM port B plus overlay read, 2x upscale, gray or green. Includes three TMDS encoders written for this demo (DVI 1.0 8b/10b with running disparity). |
| `tmds_serializer` | 125 | 10:1 serializer, 2 bits per cycle into 4 `ODDRX1F` (clock lane `0000011111`) |

**The rectangles are for display only.** A record is `(scale, x, y)` in scaled-image
coordinates. The exact mapping back to the original image is `round(float32(x) * sc)` with the
float32 scale, which the driver does on the host (`raw_rects`). The overlay instead uses a
per-scale lookup table `{sc_q = round(sc*2^13), win}` and computes `(x*sc_q + 2^12) >> 13`. The
generator compares this with the exact mapping for every possible coordinate: it is off by at
most 1 pixel (`exp_*.json: display_max_abs_err_px`), and for the 44 windows of the demo image
it gives exactly the same rectangles. The record stream itself is exact and is what the
simulation checks.

### Clock-domain crossings

The three clocks come from one PLL, but the design does not rely on any phase relation between
them.

* **Image ROM and overlay bitmap**: true-dual-port EBR, with one port in each clock domain.
* **Overlay banks** (double-buffered): the drawer writes only the back bank and the display
  reads only the front bank. The bank index crosses as a single-bit level through 2-flop
  synchronizers in both directions:
  1. `front` (50 MHz) is synchronized into the pixel domain.
  2. The display adopts it only at its vertical sync, as `disp_bank`.
  3. `disp_bank` is synchronized back to 50 MHz.
  4. Only then may the drawer clear and reuse the old front bank.
* **TMDS words, 25 to 125 MHz**: the pixel domain registers the words and toggles a flag in the
  same cycle. The 125 MHz domain synchronizes the flag with 2 flops and copies the words one
  cycle after it sees the toggle. That is 16–24 ns after the pixel edge, and the words only
  change every 40 ns, so they are stable at that point. A free-running mod-5 counter in the
  125 MHz domain then loads the shifter.
* **LEDs**: these are 50 MHz registers. `led[0]` = configuration written, `led[1]` toggles once
  per detector frame, `led[7:2]` = raw windows in the last frame (saturates at 63).

## Resources and timing (LFE5U-85F-CABGA381, nextpnr-ecp5 0.6, seed 1)

| | used / available |
|---|---|
| TRELLIS_COMB (LUT4, including carry halves) | 22,420 / 83,640 (26 %); yosys: 15,290 LUT4 + 2,836 CCU2C |
| FF | 15,092 / 83,640 (18 %) |
| **EBR (DP16KD)** | **193 / 208**: detector 137 (unchanged) + image ROM 34 + CSR-write ROM 11 + overlay bitmap 2x320x240 bits 10 + record FIFO 1 |
| MULT18X18D | 30 / 156: detector 27, overlay coordinate scaling and addressing 3 |
| I/O | 14 (clock, 4 GPDI `_dp` lanes, 8 LEDs, `wifi_gpio0`) |
| EHXPLLL / ODDRX1F | 1 / 4 |

| clock | target | Fmax (seed 1) | |
|---|---|---|---|
| clk125 (TMDS) | 125 MHz | 272.9 MHz | PASS |
| clk50 (detector + demo) | 50 MHz | 55.1 MHz | PASS. The critical path is inside haar_top (window queue to engine), the same kind of path as in the detector-only gate (57–59 MHz). |
| clk25 (pixel) | 25 MHz | 62.9 MHz | PASS |

nextpnr also lists the cross-domain paths (25 to 125, 25 to 50, 50 to 25 MHz). These are only
the synchronizer inputs and the toggle-captured TMDS words described above. They have no
single-cycle timing requirement, by construction.

P&R is run **without** `--timing-allow-fail`. The LUT count is lower than the detector-only
gate build (24.5k) because the demo never reads the CSR read channel, so the statistics and
read-back logic are optimized away.

Timing history on clk50: earlier builds met timing at only 50.7 MHz and then 52.5 MHz. Each
time, the critical path was a ROM that spans many EBRs, whose EBR-select multiplexer fed
haar_top combinationally:

1. The image ROM (34 EBR) fed the frame-buffer write data.
2. The CSR-write ROM (11 EBR) fed the coefficient RAM, through haar_csr.

Both ROMs now have a second output register. The streamer handles the 2-cycle latency with a
credit-based prefetch FIFO, and the sequencer handles it with an extra read state.

At 50 MHz the detector takes about 5.3 M cycles per frame for this image. In simulation, frames
complete every 106.5 ms, including the 76,800-cycle input fill. That is about 9.4 detector
frames/s, while the display runs at 60 Hz and keeps showing the last finished frame.

## Simulation (what was simulated)

`sim/run_sim.sh` builds `haar_demo` (everything except the PLL and ODDRX1F primitives) with
Verilator and runs `tb_demo.cpp`. The testbench drives the three clocks with the PLL's periods
(8 / 20 / 40 ns) and decodes the TMDS lanes the way the ODDRX1F sends them. `check_sim.py`
then checks the following:

1. **Configuration**: the CSR writes the sequencer completes equal the driver's `csr_writes`
   list, in the same order, including the final `CTRL = 0x9` (enable | commit).
2. **Detection records**: every frame's record stream equals the golden bit-exact model
   (`golden/haarexact`, which the project's G1/G2 gates check against OpenCV), including the
   trailer.
3. **Video**: raster 800 words per line, 640 DE pixels per line, 480 lines. The first complete
   frame that shows a finished overlay is compared pixel by pixel with the expected screen
   (gray image 2x, display rectangles in green).

| run | image | simulated | result |
|---|---|---|---|
| `make ulx3s-sim` | 96x72 crop (12 scales, 1,318 CSR writes) | 66 ms: 7 detector frames, 4 video frames | writes identical, 7/7 frames = golden (17 windows each), decoded frame 0 pixel mismatches; 6 s wall |
| `make ulx3s-sim-full` | the board image 320x240 (25 scales, 5,697 writes) | 213 ms: 2 detector frames, 12 video frames | writes identical, 2/2 frames = golden (44 windows), decoded frame 0 pixel mismatches; 17 s wall |

The detector parameters are the board build's in both runs. Only the image and configuration
ROM contents differ.

Not simulated: the EHXPLLL, ODDRX1F and the LVCMOS33D pads, and PLL lock behaviour. The
simulation releases a reset; on the board, reset is `!LOCK`.

## Build

```
make ulx3s            # = board/ulx3s/build.sh  (not part of `make all`)
make ulx3s-sim        # reduced simulation + checks (also: board/ulx3s/build.sh --sim)
```

`build.sh` does the following, one heavy step at a time:

1. `gen_demo_data.py`: only if `gen/` is missing or `REGEN=1`. It writes the image hex, the
   CSR data and segment hex, the scale lookup, and the golden expectation.
2. yosys `synth_ecp5`.
3. `nextpnr-ecp5 --85k --package CABGA381 --lpf ulx3s_haar.lpf`. The LPF gives the 25 MHz input
   plus `FREQUENCY NET` 125 / 50 / 25 MHz for the PLL outputs.
4. `ecppack --compress`, which writes `build/haar_ulx3s.bit` (about 1.1 MB, not committed).

The pins come from the official `ulx3s_v20.lpf` (emard/ulx3s, commit 6a92cec6); the line
numbers are cited in `ulx3s_haar.lpf`.

* `clk_25mhz` is G2.
* The GPDI lanes are on A16/A14/A12/A17 (blue, green, red, clock), `LVCMOS33D`. Only the `_dp`
  ports are in the design; nextpnr drives the paired `_dn` pads (B16/C14/A13/B18), as in the
  open-source ULX3S DVI examples.
* The LEDs are B2, C2, C1, D2, D1, E2, E1, H3.
* `wifi_gpio0` (L2) is held high.

## Flashing (untested)

```
openFPGALoader -b ulx3s board/ulx3s/build/haar_ulx3s.bit            # SRAM, lost at power-off
openFPGALoader -b ulx3s -f board/ulx3s/build/haar_ulx3s.bit         # SPI flash
fujprog board/ulx3s/build/haar_ulx3s.bit                            # SRAM
fujprog -j FLASH board/ulx3s/build/haar_ulx3s.bit                   # SPI flash
```

If it works, the monitor (640x480@60 over the GPDI/HDMI connector) should show the picture
above, with `led[0]` on and `led[1]` blinking at about 4.7 Hz (it toggles about 9.4 times per
second). Nobody has observed this; it has not been tested.

## Files

| file | |
|---|---|
| `build.sh` | One-command build |
| `ulx3s_haar.lpf` | Constraints (pins cited from the official LPF) |
| `gen_demo_data.py` | ROM contents and golden expectation, written to `gen/` |
| `rtl/ulx3s_haar_top.sv` | Board top: PLL, `haar_demo`, ODDRX1F |
| `rtl/haar_demo.sv` | Sequencer, streamer, overlay, video timing, synchronizers |
| `rtl/dvi_tx.sv` | TMDS encoder and serializer |
| `rtl/ecp5_pll.sv` | EHXPLLL parameters (derivation in the header) |
| `sim/tb_demo.cpp`, `sim/run_sim.sh`, `sim/check_sim.py` | Simulation and checks |
| `doc/sim_frame_*.png` | Frames decoded from the simulated TMDS output |

The test image is derived from skimage's `astronaut` (NASA, public domain), the same source as
the project's dataset.

---

## 繁體中文

> **狀態：已產生 bitstream，尚未在實際硬體上測試。** 本目錄的內容沒有在 ULX3S 上執行過。
> 已完成的驗證是：對 demo 邏輯做全晶片模擬，以及針對 LFE5U-85F 的合成、佈局繞線、時序分析與
> `ecppack`。

### 畫面內容

上圖是從模擬產生的 TMDS 位元流解碼出來的畫面，不是螢幕實拍。內容是 320x240 測試影像（skimage
`astronaut` 裁成 4:3），以灰階放大 2 倍成 640x480，再用綠框疊上一個偵測 frame 的 44 個原始偵測視窗。
這些是 raw windows，等同 `detectMultiScale(..., minNeighbors=0)` 的結果，所以會有一般常見的誤判。
合併成最終人臉框（grouping）是 driver 的工作，本 demo 不做。

### 架構

`rtl/haar_top.sv` 完全沒有修改，使用 gate 配置 NENG=2、NCOPY=2、MAX 320x240、COEF_AW=13，
跑在 50 MHz。

* **PLL（EHXPLLL）**：VCO 500 MHz，由 25 MHz 產生 125 MHz（TMDS DDR）、25 MHz（像素時脈）、
  50 MHz（偵測器）。
* **設定序列器**：重播 `Config(320,240).csr_writes(bank=0)`，共 5,697 筆 AXI4-Lite 寫入，最後一筆是
  `CTRL = enable | commit`。內容存成 32-bit 資料 ROM 加 4 段位址區段；產生器會檢查展開後與 driver
  的寫入清單完全一致。
* **串流器**：把 ROM 中的影像以 AXI4-Stream 視訊格式反覆送入偵測器。
* **疊圖邏輯**：偵測紀錄先存進 512 x 32 的 FIFO。每個 frame 先清除後備 bank，再把每個視窗畫成
  1 像素寬的外框，收到 trailer 時切換 bank。
* **視訊輸出**：640x480@60。TMDS 8b/10b 編碼器是為本 demo 自行撰寫的；10:1 串列化後經 ODDRX1F
  輸出。

**方框只供顯示用。** 偵測紀錄是縮放影像上的 `(scale, x, y)`。精確對回原圖需要 float32 運算，由
driver 在主機端完成。顯示端改用每個 scale 一筆的整數近似表（`sc_q = round(sc*2^13)`）。對所有可能
座標的最大誤差是 1 像素；本 demo 影像的 44 個視窗與精確結果完全相同。真正精確的結果仍是紀錄串流本身。

### 跨時脈域

三個時脈來自同一個 PLL，但設計不依賴它們之間的相位關係。

* **影像 ROM 與疊圖記憶體**：都是真雙埠 EBR，每個時脈域各用一個埠。
* **疊圖 bank 切換**：疊圖採雙緩衝。bank 編號以單一位元的位準訊號傳遞，雙向都經過 2-flop
  同步器；顯示端只在垂直同步時採用新的 bank，繪圖端要等確認顯示端已切換後，才會重用舊的 bank。
* **TMDS 資料（25 到 125 MHz）**：使用 toggle 同步器。125 MHz 端看到 toggle 後才擷取 TMDS 字，
  此時資料已經穩定。

### 資源與時序

* **EBR：193 / 208**。偵測器 137，影像 ROM 34，CSR 寫入 ROM 11，疊圖 10，FIFO 1。
* **各時脈 Fmax**（目標分別為 125 / 50 / 25 MHz，皆通過，未使用 `--timing-allow-fail`）：
  clk125 272.9 MHz，clk50 55.1 MHz，clk25 62.9 MHz。

### 模擬範圍

用 Verilator 模擬 `haar_demo`（PLL 與 ODDRX1F 以外的全部邏輯），檢查三件事：

1. CSR 寫入序列與 driver 完全相同。
2. 每個 frame 的偵測紀錄與 golden 位元精確模型相同。
3. 從 TMDS 解碼出的畫面與預期影像逐像素相同。

模擬了兩種情況：

* **縮小版**：96x72 影像，7 個偵測 frame。
* **完整版**：320x240 板上影像，2 個偵測 frame。

兩者全部通過。未模擬的部分：PLL、ODDRX1F、差動 I/O 與 PLL 鎖定行為。

### 建置與燒錄（未測試）

```
make ulx3s                                                     # 不包含在 make all 內
openFPGALoader -b ulx3s board/ulx3s/build/haar_ulx3s.bit       # 載入 SRAM
openFPGALoader -b ulx3s -f board/ulx3s/build/haar_ulx3s.bit    # 寫入 SPI flash
fujprog board/ulx3s/build/haar_ulx3s.bit
```

**再次強調：本 bitstream 只經過建置，從未在實際硬體上測試。**
