# fast-brief-engine — hardware contract (v1)

This file is the single source of truth for RTL, golden models and testbenches.
Golden models: `model/fast_golden.py` (FAST/NMS, checked against OpenCV),
`model/brief_golden.py` (smoothing + BRIEF), `model/fbe_golden.py` (full output stream).

## 0. Coding rules (toolchain: Yosys 0.33, Icarus 12, Verilator 5.020)
* SystemVerilog subset accepted by all three tools:
  * NO multi-dimensional packed arrays (`logic [3:0][7:0]`), NO unpacked-array ports,
    NO `import pkg::*`, NO `return` inside functions (use `fname = expr;`),
    NO concurrent SVA in synthesizable files (immediate `assert` only, guarded by
    `` `ifndef SYNTHESIS ``). Concurrent SVA only in Verilator-only bind checkers, no `##`.
  * Use flat vectors + `[i*W +: W]`. Unpacked memories inside a module are fine.
* Line buffers / FIFOs: **simple dual-port** RAM (1 write port, 1 read port, registered read) so that
  ECP5 infers DP16KD. Never two write ports.
* Single clock `clk`, active-low synchronous reset `rst_n`.
* `default_nettype none` at top of every RTL file, `default_nettype wire` at end.

## 1. Parameters
| name | default | meaning |
|---|---|---|
| MAX_W | 1280 | max frame width (W in 7..MAX_W) |
| MAX_H | 1024 | max frame height (H in 7..MAX_H) |
| PATCH | 25 | BRIEF patch size, 25 or 31; R = (PATCH-1)/2 |
| KP_FIFO_DEPTH | 1024 | keypoint FIFO depth (runtime limit register KP_FIFO_LIMIT <= depth) |
| PADX | 16 | virtual (padding) pixels appended to every row |
| PADY | 1 | virtual rows appended to every frame |

Coordinates are 11 bits (`[10:0]`).

## 2. Internal pixel-clocked raster ("pin" domain)
The ingress converts the AXI4-Stream frame into a **padded raster** of `Wp x Hp`
positions, `Wp = W + PADX`, `Hp = H + PADY`. Positions with `x >= W` or `y >= H` are *virtual*
(pixel value 0, inserted by the core while `s_axis_tready = 0`).

Every datapath stage advances only on the strobe `adv` (1 = one padded-raster position is
presented this cycle). Signals presented with `adv`:
`pix[7:0]`, `px[10:0]`, `py[10:0]` (padded coordinates of `pix`), and `pfirst` (1 at (0,0)).
The **linear pin index** is `p = py*Wp + px`.

Stages are *pixel-clocked*: registers update only when `adv=1`, so the content of every
stage is a pure function of the pin index (independent of AXI stalls). A stage output that is
"presented at pin p" means: its registered output is sampled by the consumer at the `adv`
cycle whose pin index is `p`. Any internal pipeline latency is expressed in pins (`LAT`)
and exported as a `localparam`.

Stale data from a previous frame must never influence results: validity is decided from
coordinates only (rows/cols outside the valid region are forced to "not a corner" / score 0).
Each stage also has a synchronous `clr` input (1-cycle pulse at frame start / abort) that clears
pipeline valid flags.

## 3. FAST-9/16 + NMS (`rtl/fbe_fast_nms.sv`)
```
module fbe_fast_nms #(parameter MAX_W = 1280) (
  input  wire clk, rst_n, clr, adv,
  input  wire [7:0]  pix,
  input  wire [10:0] px, py,
  input  wire [10:0] cfg_w, cfg_h,   // real frame size (stable within a frame)
  input  wire [7:0]  cfg_t,          // threshold 0..255
  input  wire        cfg_nms,        // 1 = 3x3 NMS on
  output reg         kp_valid,       // registered, updated on adv
  output reg  [10:0] kp_x, kp_y,
  output reg  [7:0]  kp_score        // true FAST score (also when NMS off)
);
localparam LAT = ...;   // see timing contract
```
Function (must equal `fast_golden.fast_detect_with_score`):
* circle: 16 radius-3 offsets in OpenCV order `(0,3),(1,3),(2,2),(3,1),(3,0),(3,-1),(2,-2),(1,-3),(0,-3),(-1,-3),(-2,-2),(-3,-1),(-3,0),(-3,1),(-2,2),(-1,3)` (dx,dy).
* `d_k = v - p_k` (9-bit signed). bright_k = `p_k - v > t`, dark_k = `p_k - v < -t`.
* corner iff some arc of 9 contiguous (mod 16) is all-bright or all-dark.
* score = `max(t, max_arcs min(d), max_arcs min(-d)) - 1` (fits 8 bits: t+... <= 254).
* candidates only at 3 <= x <= W-4, 3 <= y <= H-4.
* NMS (cfg_nms=1): keep iff score > all 8 neighbour scores (non-corner = 0). Strict compares.
* Implementation guide: 6 raw line buffers + 7x7 window; arc minima via sliding windows
  (min of pairs -> min of 4 -> min of 8 -> +1 = 9), then max trees; ~6 pipeline stages;
  NMS with 2 score line buffers and a 3x3 window.

**Timing contract:** the keypoint at (xk,yk) is presented at pin
`p = yk*Wp + xk + 4*Wp + 4 + LAT` (geometric NMS lag 4 rows / 4 columns + LAT pipeline pins),
with `0 <= LAT <= 7`. Keypoints come out in raster order.

## 4. BRIEF engine (`rtl/fbe_brief.sv`)
```
module fbe_brief #(parameter MAX_W = 1280, parameter PATCH = 25) (
  input  wire clk, rst_n, clr, adv,
  input  wire [7:0]  pix,
  input  wire [10:0] px, py,
  input  wire [10:0] cfg_w,    // real frame width (stable within a frame); used for the
                               // line-buffer read-ahead address (Wp-1 = cfg_w+15)
  output reg  [255:0] desc     // registered, updated on adv
);
localparam LAT = ...;
```
Function (must equal `brief_golden`):
* smoothing `s = (sum k_i k_j I + 128) >> 8`, k=[1 4 6 4 1] (4 raw line buffers + 5x5 window,
  separable allowed if bit-exact).
* PATCH x PATCH window of smoothed values (PATCH-1 line buffers of 8-bit smoothed pixels).
* 256 comparisons per pin from the generated table `rtl/brief_pairs_<PATCH>.svh`
  (`localparam [256*24-1:0] BRIEF_PAIRS_<PATCH>`, entry k at `[24k +: 24]`
  = {dx1,dy1,dx2,dy2} 6-bit two's complement). bit k = `s(c+(dx1,dy1)) < s(c+(dx2,dy2))`.
* **Timing contract:** `desc` presented at pin `p` is the descriptor of the window centred at
  linear position `c = p - (R+2)*(Wp+1) - LAT` (`R+2` = patch radius + smoothing radius).
  Only meaningful when the centre is a desc-valid position (`R+2 <= x <= W-3-R`, same for y);
  for other centres the value is don't-care.

## 5. Top level (`rtl/fbe_top.sv`)
```
module fbe_top #(parameter MAX_W=1280, MAX_H=1024, PATCH=25, KP_FIFO_DEPTH=1024,
                 BRIEF_EN=1) (
  input  wire clk, rst_n,
  // AXI4-Stream video in (8-bit gray): tuser[0]=SOF, tlast=EOL
  input  wire [7:0]  s_axis_tdata, input wire s_axis_tvalid, output wire s_axis_tready,
  input  wire        s_axis_tuser,  input wire s_axis_tlast,
  // AXI4-Stream keypoint/descriptor out (64-bit), tlast on per-frame footer
  output wire [63:0] m_axis_tdata, output wire m_axis_tvalid, input wire m_axis_tready,
  output wire        m_axis_tlast,
  // AXI4-Lite slave (32-bit data, 8-bit address)
  input  wire [7:0] s_axil_awaddr, input wire s_axil_awvalid, output wire s_axil_awready,
  input  wire [31:0] s_axil_wdata, input wire [3:0] s_axil_wstrb, input wire s_axil_wvalid,
  output wire s_axil_wready, output wire [1:0] s_axil_bresp, output wire s_axil_bvalid,
  input  wire s_axil_bready,
  input  wire [7:0] s_axil_araddr, input wire s_axil_arvalid, output wire s_axil_arready,
  output wire [31:0] s_axil_rdata, output wire [1:0] s_axil_rresp, output wire s_axil_rvalid,
  input  wire s_axil_rready,
  output wire irq_frame_done     // 1-cycle pulse when a footer is pushed
);
```
`BRIEF_EN=0` builds the FAST-only engine: no `fbe_brief`, keypoint FIFO or descriptor path;
CTRL.DESC_EN reads 0 and is ignored, INFO[24]=0, every keypoint record is a single header beat
with `desc_valid=0`.  Simulation-only elaboration checks: PATCH in {25,31}, MAX_W+PADX and
MAX_H+PADY <= 2047, 2 <= KP_FIFO_DEPTH <= 1024.

### 5.1 Output stream (64-bit beats)
| beat | layout |
|---|---|
| header | `[63:60]=4'h1`, `[59]=desc_valid`, `[29:22]=score`, `[21:11]=y`, `[10:0]=x`, others 0 |
| desc word w (w=0..3), only if DESC_EN | descriptor bits `[64w+63:64w]` (all zero if !desc_valid) |
| footer (TLAST=1) | `[63:60]=4'hF` (normal) or `4'hE` (aborted frame), `[59:40]=drop_fifo`, `[39:20]=drop_maxkp`, `[19:0]=emitted` (20-bit saturating) |
Keypoints in raster order. OpenCV byte layout: little-endian bytes of the 4 words.

### 5.2 Keypoint admission (must equal `fbe_golden.admit`)
For each NMS keypoint in raster order:
1. if `accepted_so_far >= MAX_KP` -> `drop_maxkp++`
2. else if DESC_EN and keypoint FIFO count >= KP_FIFO_LIMIT -> `drop_fifo++`
3. else accepted (pushed to keypoint FIFO, or straight to output if !DESC_EN).

FIFO timing: push of keypoint k at pin `lin_k + 4*Wp + 4 + L`; pop (descriptor capture) at pin
`lin_k + (R+2)*(Wp+1) + L` with the **same L** on both paths (top adds delay registers to the
faster path). Count compared in step 2 is the registered count at the start of the push cycle
(a pop in the same cycle does not free space for that push). After the last padded pin, remaining
FIFO entries (centres never reached, all desc-invalid) are drained in order with zero descriptors.
Then the footer is emitted.

### 5.3 Flow control
* `adv = pixel_available && !out_fifo_almost_full` (virtual pixels are always available).
  Output back-pressure therefore stalls the input; nothing is ever dropped because of
  `m_axis_tready`.
* Output FIFO entries: {header, 256-bit descriptor} (or footer); a serializer emits 5 (DESC_EN)
  or 1 beat(s) per entry.

### 5.4 Ingress protocol checks and resync
States: WAIT_SOF -> FRAME -> (PAD) -> DRAIN -> FOOTER -> WAIT_SOF.
* WAIT_SOF: beats with tuser=0 are accepted and discarded (sticky `ERR_NO_SOF`).
  A beat with tuser=1 starts a frame: config registers are shadowed at this moment.
* In FRAME:
  * `tlast=1` at x < W-1 -> `ERR_EOL_EARLY`, abort, then WAIT_SOF.
  * `tlast=0` at x == W-1 -> `ERR_EOL_LATE`, abort, then WAIT_SOF.
  * `tuser=1` at a position other than (0,0) -> `ERR_SOF_EARLY`, abort; this beat is **not
    consumed** (tready=0) and starts the next frame after the abort.
* Abort: kp FIFO flushed, pipelines cleared (`clr`), footer with tag `4'hE` and the counters so far
  (`emitted` = keypoint records actually written before the abort, so the aborted frame's body is
  a prefix of the golden stream; flushed FIFO entries are neither emitted nor counted as drops).
* The rest of an aborted frame (EOL errors, ERR_CFG) is discarded in WAIT_SOF *without* setting
  `ERR_NO_SOF` ("quiet" discard, ends at the next tuser=1 beat); only stray beats after a frame
  that ended normally (or after an early-SOF abort) set `ERR_NO_SOF`.
* A legal SOF beat is not consumed in WAIT_SOF: config is shadowed, the next cycle pulses `clr`,
  and the beat is then consumed as pixel (0,0) (so `clr` and `adv` never coincide).
* After `x == W-1` of each row, PADX virtual pixels are inserted; after row H-1, PADY virtual rows.
* W/H config outside [7, MAX_W]/[7, MAX_H] at SOF -> `ERR_CFG`, frame treated like an abort
  (beats discarded until next SOF, footer 4'hE with zero counts).

### 5.5 AXI4-Lite register map (32-bit)
| addr | name | access | reset | bits |
|---|---|---|---|---|
| 0x00 | ID | RO | 0x46424531 ("FBE1") | |
| 0x04 | CTRL | RW | 0x3 | [0] NMS_EN, [1] DESC_EN |
| 0x08 | THRESH | RW | 20 | [7:0] |
| 0x0C | WIDTH | RW | 640 | [10:0] |
| 0x10 | HEIGHT | RW | 480 | [10:0] |
| 0x14 | MAX_KP | RW | 0x1FFFFF | [20:0] |
| 0x18 | KP_FIFO_LIMIT | RW | KP_FIFO_DEPTH | [10:0]; the full 32-bit written value is clamped to 1..DEPTH |
| 0x1C | ERR | RW1C | 0 | [0] EOL_EARLY [1] EOL_LATE [2] SOF_EARLY [3] NO_SOF [4] CFG |
| 0x20 | FRAME_CNT | RO | 0 | frames finished (normal + aborted) |
| 0x24 | KP_DETECTED | RO | 0 | last frame, NMS keypoints |
| 0x28 | KP_EMITTED | RO | 0 | last frame |
| 0x2C | DROP_MAXKP | RO | 0 | last frame |
| 0x30 | DROP_FIFO | RO | 0 | last frame |
| 0x34 | DROP_TOTAL | RO | 0 | cumulative (saturating 32-bit) |
| 0x38 | INFO | RO | | [7:0] PATCH, [23:8] MAX_W, [24] BRIEF_EN |
| 0x3C | LAT | RO | | [7:0] FAST LAT, [15:8] BRIEF LAT (debug) |
Config writes take effect at the next SOF.
