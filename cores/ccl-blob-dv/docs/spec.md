# ccl-blob-dv — Design Specification (contract for RTL, models and testbenches)

All RTL is written in the SystemVerilog subset accepted by **Yosys 0.33, Icarus 12 and Verilator 5.020**
(no packed multi-dim arrays, no `return`, no `import`, no unpacked-array ports, no interfaces;
concurrent SVA only in `tb/sva/`). Single clock `clk`, synchronous active-high reset `rst`.

## 1. Top level `ccl_top` (rtl/ccl_top.sv)

Parameters: `MAX_W = 1024` (also MAX_H), `MAX_LABELS = 4096` (label 0 = background, so
capacity is `MAX_LABELS-1` labels), `FIFO_DEPTH = 32`.
Builds: product (1024, 4096), coverage (64..1024, 256), formal (6, 16).

| Port | Dir | Meaning |
|---|---|---|
| `s_axis_tdata[7:0]` `s_axis_tuser` `s_axis_tlast` `s_axis_tvalid` / `s_axis_tready` | in/out | gray pixels, TUSER[0]=SOF on first pixel, TLAST=EOL on last pixel of each row, raster order |
| `m_axis_tdata[31:0]` `m_axis_tlast` `m_axis_tvalid` / `m_axis_tready` | out/in | blob records + EOF marker |
| `s_axil_*` | AXI4-Lite slave, 32-bit data, 8-bit byte address | register bank |

### 1.1 Output record stream (m_axis_blob)
Per blob, 5 beats, TLAST=0:
1. `{ymin[15:0], xmin[15:0]}`
2. `{height[15:0], width[15:0]}`  (width = xmax-xmin+1, height = ymax-ymin+1)
3. `area` (zero-extended)
4. `sum_x` (sum of x over all pixels of the blob)
5. `sum_y`

Then the EOF marker, 2 beats, TLAST=1 on the second:
* M0 = `{8'hEF, frame_id[7:0], blob_count[15:0]}`
* M1 = `{labels_used[15:0], 14'b0, framing_err, overflow}`

A stream parser therefore reads beats until TLAST; the group has `5*k+2` beats.
`frame_id` = number of frames accepted before this one, mod 256 (aborted frames count).
Exactly **one** marker per accepted frame (a frame is accepted when frame_guard accepts its SOF beat).
If `overflow` or `framing_err` is set, **no blob records** are emitted and `blob_count = 0`.
`labels_used` = number of labels allocated in the frame (capped at `MAX_LABELS-1`).

### 1.2 AXI4-Lite register map (byte addresses)
| Addr | Name | Access | Reset | Notes |
|---|---|---|---|---|
| 0x00 | THRESH | RW [7:0] | 127 | |
| 0x04 | POLARITY | RW [0] | 0 | 0: fg = v > THRESH (cv2 THRESH_BINARY); 1: fg = !(v > THRESH) |
| 0x08 | MASK_MODE | RW [0] | 0 | 1: fg = tdata[0] (threshold and polarity bypassed) |
| 0x0C | MORPH_EN | RW [0] | 0 | 3x3 opening |
| 0x10 | MIN_AREA | RW [20:0] | 0 | emit only blobs with area >= MIN_AREA |
| 0x14 | WIDTH | RW [15:0] | 64 | 1..MAX_W |
| 0x18 | HEIGHT | RW [15:0] | 64 | 1..MAX_W |
| 0x1C | BLOB_COUNT | RO | 0 | last completed frame |
| 0x20 | LABELS_USED | RO | 0 | last completed frame |
| 0x24 | STALL_CYCLES | RO | 0 | last completed frame (definition §3.4) |
| 0x28 | FRAME_COUNT | RO | 0 | completed frames (markers pushed into the record FIFO) |
| 0x2C | STATUS | W1C sticky | 0 | [0] framing error seen, [1] overflow seen |
| 0x30 | VERSION | RO | 0x43434C01 | "CCL" v1 |
Config registers are **latched by frame_guard in the cycle a SOF beat is presented while no frame is in flight** (an
"arm" cycle with TREADY=0, one cycle before the SOF handshake); a register write that commits in or after the
arm cycle applies to the next frame. Changing them mid-frame has no effect on that frame.
The RO status registers (BLOB_COUNT, LABELS_USED, STALL_CYCLES, FRAME_COUNT, STATUS.overflow) update when the
core has **pushed** the frame's marker into the record FIFO (`frame_done`), which can be before the marker leaves
m_axis under back-pressure; software should wait for the marker (TLAST) and then read, allowing 4 cycles.
Unmapped reads return 0; writes to RO/unmapped addresses are ignored; BRESP/RRESP = OKAY.

## 2. Internal pixel stream (frame_guard -> morph_open3 -> cca_core)
Signals: `valid`, `ready`, `bit` (foreground), `eol`, `eof` (last pixel of frame), `abort`.
A beat with `abort=1` carries no pixel: it tells downstream "the current frame is dropped".
Config `cfg_w`, `cfg_h`, `cfg_morph`, `cfg_min_area` are latched by frame_guard at SOF and are stable
until the core reports `frame_done` (one-frame-in-flight rule, §2.1).

### 2.1 frame_guard (+ binarize)
* Idle: a beat with TUSER=1 starts a frame **only if no frame is in flight** (else TREADY=0, beat waits).
  A beat without SOF while idle is consumed and dropped, STATUS.framing set (no marker: no frame accepted).
* In frame at (gx,gy): 
  * TUSER=1 (mid-frame SOF): emit one abort beat (input not consumed), go idle; that SOF beat then
    starts the next frame once the aborted frame's marker has been emitted.
  * gx==W-1 and TLAST==0 (late EOL), or gx<W-1 and TLAST==1 (early EOL): consume the beat, emit abort,
    go to DROP (consume and drop non-SOF beats until a SOF arrives; SOF handled as in idle).
  * otherwise forward the pixel with eol=(gx==W-1), eof=(gx==W-1 && gy==H-1).
* Any abort sets STATUS.framing. The frame stays "in flight" until the core has pushed its marker into the record
  FIFO (`frame_done`); the next SOF may then be accepted even while that marker still waits in the FIFO.
* binarize is combinational: `bit = MASK_MODE ? tdata[0] : ((tdata > THRESH) ^ POLARITY)`.

### 2.2 morph_open3
MORPH_EN=0: combinational pass-through. MORPH_EN=1: erode3x3 (outside pixels = 1) then dilate3x3 (outside = 0),
each a streaming 3x3 window stage with two 1-bit line buffers, producing exactly W*H output beats per frame in
raster order with eol/eof regenerated (drains after the last input pixel). An abort beat flushes the stage state and
is forwarded. Equal to `cv2.morphologyEx(m, cv2.MORPH_OPEN, np.ones((3,3),np.uint8))` (default borders).

## 3. cca_core (Union-Find single-pass CCL, 8-connectivity)

### 3.1 Storage
* LB: label row buffer, MAX_W x LBITS, simple dual port (1R1W), registered read with read-enable.
* MT: merger table, MAX_LABELS x LBITS, SDP. `MT[l]` = parent (MT[l] <= l), root iff MT[l]==l.
* FT: feature table, MAX_LABELS x 121b, SDP: `{area u21, xmin, xmax, ymin, ymax (u10 each for MAX_W=1024), sum_x u30, sum_y u30}`
  (area widened from the plan's u20 because a 1024x1024 all-ones frame has area 2^20).
* All writes are serialised by the stall FSM — never two write ports.

### 3.2 Labelling rule (per foreground pixel at (x,y))
Window registers hold **resolved roots**: A=(x-1,y-1), B=(x,y-1), C=(x+1,y-1), D=(x-1,y); out-of-frame = 0.
* label: if D: D; elif A: A; elif B: B; elif C: C; else allocate `next_label++` (MT[L]=L, FT[L]=0).
* union needed iff C != 0 and (D ? D : A) != 0 and C != that label. Then lo = min, hi = max:
  `MT[hi] = lo`, `FT[lo] += FT[hi]`, all window registers equal to hi become lo, pixel label = lo.
* allocation when `next_label == MAX_LABELS`: overflow=1, pixel is treated as background.
* feature merge: `merge(a,b) = a.area==0 ? b : b.area==0 ? a : {sum areas, min xmin, max xmax, min ymin, max ymax, sum sums}`
  (so an all-zero FT entry is the empty element).
* run features (area, xmin, xmax, sum_x, sum_y for the current run of the current row) are kept in registers and
  merged into FT[root(D)] at run end (background pixel or EOL): "flush".
* LB[x] <= pixel label (root at that time, 0 for background).
* Next window: A'=B, B'=C, D'=label (after union substitution); raw C' = LB[x+2] (0 if y==0 or x+2>=W);
  C' = 0 if raw==0; = B' if raw == raw(C); else find(raw).
* find(r): pointer chase MT; if root differs from MT[r] (>=2 hops) write MT[r]=root (first-hop compression).

### 3.3 Cycle model (all counted as stall cycles, in this order, after the accept cycle of pixel x)
| micro-op | cycles |
|---|---|
| union | 4 (read FT[hi], read FT[lo], register, write) |
| flush (run ended at this pixel or at EOL) | 3 (read, register, write) |
| find(raw C') for the next pixel (same row) | depth+3 (depth = edges from r to root; read, speculative chase, one registered decision per hop; compression write in the final cycle) |
| row prep before row y>0 (load raw LB[0..2], prefetch LB[3]) | 4 + find(rawB) [if rawB!=0] + find(rawC) [if rawC!=0 and rawC!=rawB] |
Row 0 needs no prep. Pixel accept itself is 1 cycle (ready=1).

### 3.4 STALL_CYCLES
Number of clock cycles, strictly after the core accepts the first pixel of the frame and strictly before it accepts
the last pixel, during which the core's input ready is low. Independent of upstream valid timing and of downstream
back-pressure; predicted exactly by `golden/ccl_model.py`. Frames that abort report the stalls up to the abort.

### 3.5 EOF scan
After the last pixel (and its union/flush) — or on an abort beat — the scanner walks l = 1 .. next_label-1:
read MT[l], FT[l]; if not (overflow or abort) and MT[l]==l and area >= MIN_AREA, push the 5 record beats into the
record FIFO (waits for space). Writes MT[l]=0 and FT[l]=0. Then pushes the 2-beat marker, updates the RO registers,
and pulses `frame_done`. Blob order = increasing root label.
