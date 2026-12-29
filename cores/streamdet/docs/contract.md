# streamdet — design contract (single source of truth)

Every module, the Python golden model and every testbench follow this file.
If you change a rule here, change `python/streamdet/golden.py` in the same commit.

## 1. Network (fixed)

| layer | op | in (C,H,W) @128x128 | out | notes |
|---|---|---|---|---|
| L1 | conv3x3 pad1, 1→8, requant, ReLU→u8 ; maxpool2 | 1,128,128 | 8,64,64 | |
| L2 | conv3x3 pad1, 8→16, ReLU→u8 ; maxpool2 | 8,64,64 | 16,32,32 | |
| L3 | conv3x3 pad1, 16→32, ReLU→u8 ; maxpool2 | 16,32,32 | 32,16,16 | |
| L4 | conv3x3 pad1, 32→32, ReLU→u8 | 32,16,16 | 32,16,16 | |
| L5 | conv1x1, 32→14, requant → int16 (no ReLU) | 32,16,16 | 14,16,16 | head, stride 8 |

Head channels: 0..9 = class heatmap logits, 10 = box width, 11 = box height, **12 = centre offset dx, 13 = centre
offset dy** (v2.2). Export chooses the per-channel output scale of ch10/11 so that the int16 value **is the size in
input pixels**, and of ch12/13 so that it **is the offset of the box centre from the cell centre (8c+4, 8r+4) in input
pixels** (rounded half up by the requant).
Models exported before v2.2 (the shapes / PCB / nano models up to v2.2a) have the 12-channel head (no ch12/13);
they are still supported (`golden.LAYERS_V1`), with the cell-centre offset (§3.3). Since v2.2b every committed
model (MNIST, shapes, PCB, PCB test-only, nano) has the 14-channel head.

## 2. Integer arithmetic (bit-exact)

* Input pixel: uint8 (activation scale 1/255, zero point 0).
* Weights: int4 per-output-channel symmetric, value range **[-7, 7]** (stored as signed 4-bit two's complement in ROM).
* Activations: uint8, zero point 0.
* Accumulator: `acc[co] = sum_{ci,ky,kx} w[co,ci,ky,kx] * x[ci, y+ky-1, x+kx-1]`, zero padding outside the image (pad value 0). Exact integer; fits int32 (in fact |acc| < 2^20).
* Requant per output channel co with `bias` (int32), `M0` (uint16, 1..65535), `s` (shift, 1..47):

  ```
  t = (acc + bias) * M0            # signed, >= 48-bit
  y = (t + 2**(s-1)) >> s           # arithmetic shift (floor) => round-half-up
  hidden layers: y = clamp(y, 0, 255)            (= ReLU + saturate to uint8)
  head (L5):     y = clamp(y, -32768, 32767)     (int16, no ReLU)
  ```
* Max-pool 2x2 stride 2 on uint8 (no padding; H and W are even).

## 3. Peak / NMS rule (shared text — golden and RTL implement exactly this)

On the head grid (Hg = H/8 rows, Wg = W/8 cols):
1. For each cell, `cls = argmax(logit[0..9])`, ties → **smallest** class index; `score = logit[cls]` (int16).
2. A cell (r,c) is a detection iff
   * `score > THRESH` (signed int16 compare, CSR THRESH, logit domain, no sigmoid), and
   * for every neighbour (r',c') in the 3x3 neighbourhood that lies inside the grid:
     * if (r',c') precedes (r,c) in raster order (r'<r, or r'==r and c'<c): `score' <  score`
     * if (r',c') follows (r,c) in raster order: `score' <= score`
   (class-agnostic. Equivalently: no earlier neighbour is >= score and no later neighbour is > score. For two adjacent equal maxima only the raster-earlier one survives.)
3. Box = (w, h) = (clamp(logit[10], 0, WH_MAX), clamp(logit[11], 0, WH_MAX)), WH_MAX = **511 for packet v2**
   (1023 for the legacy packet v1).
   Centre (v2.2, packet v2): offset codes `dx = clamp(logit[12], -4, 3) + 4`, `dy = clamp(logit[13], -4, 3) + 4`
   (3-bit, 0..7), **centre = (8c + dx, 8r + dy)** in input pixels (continuous coordinates, pixel i covers [i, i+1);
   1-px resolution; code 4 = the cell centre). A 12-channel head (no offset channels) sends dx = dy = 4.
   Packet v1 (legacy): centre = cell centre `(8c+4, 8r+4)`.
4. Detections of a frame are emitted in raster order of (r,c).

## 4. Streams

### 4.1 Video input `s_axis_video` (8-bit grey)
AXI4-Stream video convention (UG934): `TDATA[7:0]` pixel, `TUSER[0]`=SOF on the first pixel of a frame, `TLAST`=EOL on the last pixel of each line, raster order.
Frame size comes from CSR `IMG_W`, `IMG_H` (multiples of 8, **16 ≤ W ≤ MAX_W, 16 ≤ H ≤ 512**). H ≤ 512 keeps the grid at Hg ≤ 64 rows, so `cell_y` fits its 6 bits (§4.4); MAX_W ≤ 512 (generator check) does the same for `cell_x`.
The size may only be changed while the core is idle. This is enforced in hardware (§6): a write to `IMG_W`/`IMG_H` while `STATUS.busy` = 1, or with an illegal value, is refused (SLVERR, register unchanged), so a frame is always processed with one size from its first to its last layer.
`s_axis_tready` is a register output (2-entry input register slice in `sd_in_stage`): it does not depend combinationally on `TVALID`, `TUSER` or `TLAST`.

### 4.2 Protocol errors (input stage `sd_in_stage`)
Expected sequence: SOF exactly at (0,0); EOL exactly at col W-1 of every row; H rows.
* **Early EOL** (TLAST at col < W-1), **missing EOL** (col W-1 without TLAST), **SOF in the middle of a frame** (SOF at a position other than (0,0) while a frame is open) → *protocol error*:
  * `ERR_COUNT += 1`, sticky `STATUS.ERR` set, `DROP_COUNT += 1`.
  * The rest of the current frame is **zero-filled** by the input stage (it synthesises the missing pixels as 0 so the dataflow pipeline always sees whole frames — there is no frame buffer, already-emitted detections of that frame cannot be recalled).
  * The frame's footer carries `flags.DROPPED=1`. Detections of that frame are still emitted (computed on the zero-filled image); a consumer must discard every beat whose `frame_id` matches a DROPPED footer.
  * Input pixels after the error are discarded until the next SOF. A mid-frame SOF pixel itself is **not** discarded: after zero-filling it starts the next frame (it is accepted into the input register slice and held there while the fill runs; further beats are back-pressured once the slice is full).
  * Which pixel counts as "received": every pixel before the offending beat. For early EOL the offending beat (the TLAST pixel) **is** stored at its column (it is a valid pixel with a wrong TLAST) and everything after it is zero. For missing EOL the beat at col W-1 is stored (it is the last valid pixel of the row) and everything after it is zero. For mid-frame SOF all pixels of the open frame received so far are kept.
* Pixels arriving while no frame is open and without SOF are discarded and counted once per run of such pixels in `ERR_COUNT`; this also sets sticky `STATUS.ERR` (no frame / no footer is produced for them, `DROP_COUNT` unchanged).
* `frame_id` = number of frames started since reset, mod 1024 (first frame = 0). Every started frame produces exactly one footer.

### 4.3 Internal dataflow streams
`valid/ready/data/sof/eol`, one **pixel vector** per beat (all channels of one spatial position, channel c at `data[8c +: 8]`; head output int16 channel c at `data[16c +: 16]`). Frames inside the pipeline are always complete (guaranteed by the input stage). Each layer tracks row/col with its own counters (W,H from CSR, divided by the cumulative stride); `sof/eol` travel along and are checked by assertions.

### 4.4 Detection output `m_axis_det` (64-bit, TLAST on footer)
Two packet format versions exist. The version is a property of the generated top (`gen_rtl.py --pkt`, recorded as
`pkt` in its `params.json`, readable in CSR `VERSION[31:16]`, §6): **every generated F-top (F2/F4/F8/F16, the
overlay tops, F4_320, F4_pcb) and, since v2.2b, the nano top (§10) use v2**. v1 is produced only by explicit
request (`--pkt 1`, or a 12-channel nano model).

**v2 (v2.2, current)** -- carries the sub-cell centre offset (§3.3) and an explicit version field:
```
detection beat (TLAST=0):
  [63:62] = 2'b11          type "versioned detection" (not a v1 type: every v1 decoder rejects it)
  [61:60] = 2'd2           packet format version (0, 1, 3: reserved -> a v2 decoder rejects the beat)
  [59:56] frame_tag (4b)   frame_id[3:0] (the full 10-bit frame_id is in the footer that follows)
  [55:50] cell_y   (6b, 0..63: H <= 512)
  [49:44] cell_x   (6b, 0..63: MAX_W <= 512)
  [43:40] class    (4b)
  [39:24] score    (int16)
  [23:21] dx       (3b, centre x = 8*cell_x + dx, §3.3)
  [20:18] dy       (3b, centre y = 8*cell_y + dy)
  [17: 9] w        (9b, clamp(head ch10, 0, 511))
  [ 8: 0] h        (9b, clamp(head ch11, 0, 511))
footer beat (TLAST=1), exactly one per frame, after that frame's detections:
  [63:62] = 2'b10
  [61:52] frame_id
  [51:36] det_count (16b, number of detection beats of this frame)
  [35:32] flags: bit0 = DROPPED (protocol error in this frame), bits1..3 = 0
  [31:28] = 4'd2           packet format version (v1: 0; 1, 3..15 reserved)
  [27: 0] = 0
```
Bits had to be found for dx/dy (6) and the version (2): the detection beat carries only the 4-bit frame tag (a
detection always precedes its own footer, which has the full frame_id; the tag lets a decoder check the
association), and w/h are 9 bits (H, W <= 512, so a larger box is not a meaningful image-space size; the trained
models' boxes are <= 100 px). Trade-offs: docs/design-decisions.md §13.

**Decoding rules** (`golden.decode_beat` / `decode_stream`; tests `python/tests/test_packet.py`):
* a v2 decoder accepts type 11 with version 2 and footers with version 2, and rejects everything else
  (type 00, type 11 with version ≠ 2, footer version ≠ 2, non-zero reserved bits) -- unknown versions are errors;
* a strict v1 decoder (`golden.decode_beat(v, pkt=1)`) accepts only type 01 and footers whose bits [31:0] are 0,
  so it **rejects every v2 beat** (detections by type, footers by the version in their reserved bits);
* the v1 decoder shipped up to v2.1 returned `{"type": "bad"}` for type 11 (never a mis-decoded detection) and
  decoded a v2 footer to the same frame_id / det_count / DROPPED (identical layout) -- a consumer that ignores
  "bad" beats would see the v2 frames as frames whose det_count disagrees with the detections it decoded (0);
* the auto-detecting decoder (`pkt=None`) accepts v1 and v2 beats (one version per stream: `decode_stream`).

**v1 (legacy; the nano top up to v2.2a, `--pkt 1`)**:
```
detection beat (TLAST=0):
  [63:62] = 2'b01
  [61:52] frame_id (10b)
  [51:46] cell_y   (6b, 0..63: H <= 512)
  [45:40] cell_x   (6b, 0..63: MAX_W <= 512)
  [39:36] class    (4b)
  [35:20] score    (int16)
  [19:10] w        (10b, clamp(head ch10, 0, 1023))
  [ 9: 0] h        (10b, clamp(head ch11, 0, 1023))
footer beat (TLAST=1): as v2, but [31:0] = 0 (no version field)
```
TREADY low on `m_axis_det` is absorbed by the output FIFO; when it is full the pipeline stalls back to `s_axis_video.TREADY`. Nothing is lost or duplicated.

### 4.5 Head monitor (verification only)
Top-level output ports `mon_head_valid`, `mon_head_data[16*NCH-1:0]` (NCH = 14 head channels: `[223:0]`; a top
generated from a 12-channel model: `[191:0]`) pulse for each head cell when it is handed to the peak unit (valid&ready of the head→peak stream). Used by the full-network bit-exact check of every head logit.

### 4.6 Annotated video output `m_axis_vid` (optional, `gen_rtl.py --overlay`; docs/overlay.md)
Only in tops generated with `--overlay` (e.g. `rtl/generated/F4_ovl`). `m_axis_det` (§4.4) is unchanged and bit-exact.

* **Stream.** AXI4-Stream video (UG934): one 24-bit RGB beat per pixel of every frame the pipeline processes (the
  frames after `sd_in_stage`, i.e. zero-filled frames of §4.2 included), raster order, `TUSER[0]` = SOF on pixel (0,0),
  `TLAST` = EOL on column W-1. `TDATA[7:0]` = G, `[15:8]` = B, `[23:16]` = R.
* **Base image.** Grey input pixel p → (R,G,B) = (p,p,p).
* **Boxes.** For every detection of the frame (§3, in raster order) with cell (r,c), class k, size (w,h) as in its
  `m_axis_det` beat:
  ```
  cx = 8c + dx,  cy = 8r + dy                        (decoded packet centre, §3.3; dx = dy = 4 for packet v1)
  hw = min(floor(w/2), HMAX_HALF),  hh = min(floor(h/2), HMAX_HALF)     HMAX_HALF: generator parameter (default 32)
  x0 = cx - hw,  x1 = cx + hw,  y0 = cy - hh,  y1 = cy + hh            (inclusive; drawn box is (2hw+1) x (2hh+1))
  outline = {(x,y): y in {y0,y1}, x0 <= x <= x1}  U  {(x,y): x in {x0,x1}, y0 <= y <= y1}
  ```
  Outline pixels outside the frame are not drawn (no artificial edge at the frame border). Boxes wider or taller than
  2·HMAX_HALF+1 = 65 px are **clipped to 65 px** around the centre (needed to bound the delay line; the trained model's
  boxes are ≤ 39 px). Outline pixels get colour `PALETTE[k]` (10 fixed entries, `golden.PALETTE`; k ≥ 10 cannot occur,
  it would be white).
* **Overlap.** Detections are painted in raster order; where outlines overlap, **the later detection in raster order wins**.
* **Reference.** `python/streamdet/golden.py: overlay_frame(img, dets, hmax_half)` (+ `overlay_tdata` for the packing).
* **Timing / back-pressure.** Output row y is emitted only after every grid row whose boxes can touch it,
  rows R ≤ floor((y + HMAX_HALF)/8) (a box centre of grid row R lies in 8R..8R+7; before v2.2, with the fixed centre
  8R+4, it was floor((y + HMAX_HALF − 4)/8)), has been completed by the peak unit (or the frame's end-of-frame record exists),
  so the content never depends on timing. `m_axis_vid` TREADY low is absorbed by the delay line, then stalls `s_axis`.
  The two outputs are coupled: a long stall on either output eventually stalls the input and then the other output;
  nothing is lost, duplicated or reordered on either.
* **CSR.** `STATUS.busy` additionally covers "the overlay still holds pixels / records / rows of a frame" (it finishes up
  to ~HMAX_HALF+4 rows after the footer), so IMG_W/IMG_H/THRESH stay protected until the video of the last frame is out.
* **Reset.** Like everything else, a reset drops the partial frame; the overlay restarts at the next SOF
  (the row banks are cleared in MAX_W clocks after reset; frames arriving meanwhile wait).

## 5. Folding

`F` = clocks per input pixel. Layer l input pixel interval `T_l`: L1 = F, L2 = 4F, L3 = 16F, L4 = L5 = 64F.
For a conv with CIN, COUT: parallelism `P = SIMD*PE` is the smallest power of two with `fold = CIN*COUT/P <= T_l`;
`SIMD = min(CIN, P)`, `PE = P/SIMD`. Each fold step does PE×SIMD×9 MACs (head: PE×SIMD×1).

| F | L1 (SIMD,PE,fold) | L2 | L3 | L4 | L5 | MAC/clk |
|---|---|---|---|---|---|---|
| 16 | 1,1,8 | 2,1,64 | 2,1,256 | 1,1,1024 | 1,1,448 | 55 |
| 4 | 1,2,4 | 8,1,16 | 8,1,64 | 4,1,256 | 2,1,224 | 200 |

(L5 with the 14-channel head of v2.2; with a 12-channel head the L5 fold is 384 / 192.)

Fold order: outer loop over PE groups (`COUT/PE`), inner loop over SIMD groups (`CIN/SIMD`); weight ROM address = `pe_grp*(CIN/SIMD) + simd_grp`.
Several layers run at exactly 100 % utilisation (fold = T_l), so every engine must be **work-conserving with zero per-pixel / per-row / per-frame bubbles for fold ≥ 2** whenever input data is available and output space exists.

## 6. CSR map (AXI4-Lite, 32-bit, byte addresses)

| addr | name | access | reset | meaning |
|---|---|---|---|---|
| 0x00 | ID | RO | 0x53444554 ('SDET') | |
| 0x04 | VERSION | RO | 0x00020000 (v2 tops, nano since v2.2b) / 0x00010000 (v1 tops) | [31:16] = m_axis_det packet format version (§4.4) |
| 0x08 | IMG_W | RW* | 128 | frame width in pixels, [15:0]; legal: multiple of 8, 16 ≤ W ≤ MAX_W |
| 0x0C | IMG_H | RW* | 128 | frame height in pixels, [15:0]; legal: multiple of 8, 16 ≤ H ≤ 512 |
| 0x10 | THRESH | RW* | 0 (int16 in [15:0]) | logit-domain threshold (protected like IMG_W/H) |
| 0x14 | STATUS | R/W1C | 0 | bit0 sticky ERR (W1C), bit1 busy (RO, see below) |
| 0x18 | FRAME_CNT | RO | 0 | frames started |
| 0x1C | DET_CNT | RO | 0 | detection beats sent |
| 0x20 | ERR_CNT | RO | 0 | protocol errors |
| 0x24 | DROP_CNT | RO | 0 | dropped (zero-filled) frames |
| 0x28 | FOLD_F | RO | F | folding factor |
| 0x2C | FOLD_CFG | RO | | {L4.P[7:0], L3.P, L2.P, L1.P} (P = SIMD*PE) |
| 0x30 | IN_STALL_CNT | RO | 0 | cycles with s_axis TVALID=1 & TREADY=0 |
| 0x34 | FOOTER_CNT | RO | 0 | footers sent |

**Write responses.** All reads and all writes answer OKAY (writes to RO / unmapped addresses are ignored), except the
protected registers (IMG_W, IMG_H, THRESH):

* **RW\*** `IMG_W`, `IMG_H`: the WSTRB-merged new value (bits [15:0]; [31:16] are ignored) is taken only if
  `busy` = 0 **and** the value is legal (W: multiple of 8, 16 ≤ W ≤ MAX_W; H: multiple of 8, 16 ≤ H ≤ 512).
  Otherwise the write is **ignored and answered with SLVERR** (BRESP = 2'b10). Consequently the registers always hold,
  and read back, exactly the size the datapath uses (no hidden truncation to the 11-bit internal width).
* `busy` = a frame is open in the input stage, **or** a beat is waiting in the input register slice, **or**
  FRAME_CNT ≠ FOOTER_CNT (a started frame has not sent its footer yet). It therefore covers the whole pipeline from
  the first accepted beat of a frame until its footer handshake on `m_axis_det`.
  Software changes the size by polling `STATUS.busy` = 0 (input paused) and then writing; a refused write
  (race with a new frame) is visible as SLVERR and leaves the old size in force for that frame.
* **RW\*** `THRESH` (review round 2): any 16-bit value is legal, but a write while `busy` = 1 is ignored and
  answered with SLVERR, exactly like the size registers, so every frame is evaluated with a single threshold.
* **Software rule.** Configure `IMG_W`, `IMG_H`, `THRESH` while the core is idle (`STATUS.busy` = 0, stream source
  paused), check each BRESP, *then* start streaming. The three registers are separate writes; if a frame were
  started between them it would run with a partially updated configuration — hence the rule (each refused write is
  visible as SLVERR, never a silent half-update of one register).
* All AXI-Lite READY outputs (and `s_axis_tready`) are 0 during reset and in the first clock after reset is released.
* **No frame abort.** If the video source stops in the middle of a frame, the frame stays open and `busy` stays 1;
  the core recovers by completing the frame (more pixels, or any protocol error, which zero-fills it) or by reset.

## 7. Top-level ports (generated `streamdet_top`)
```
input  clk, rst_n
// video in
input  [7:0] s_axis_tdata; input s_axis_tvalid; output s_axis_tready; input s_axis_tuser; input s_axis_tlast;
// detections out
output [63:0] m_axis_tdata; output m_axis_tvalid; input m_axis_tready; output m_axis_tlast;
// AXI4-Lite CSR (addr 8 bit)
input [7:0] s_axil_awaddr; input s_axil_awvalid; output s_axil_awready;
input [31:0] s_axil_wdata; input [3:0] s_axil_wstrb; input s_axil_wvalid; output s_axil_wready;
output [1:0] s_axil_bresp; output s_axil_bvalid; input s_axil_bready;
input [7:0] s_axil_araddr; input s_axil_arvalid; output s_axil_arready;
output [31:0] s_axil_rdata; output [1:0] s_axil_rresp; output s_axil_rvalid; input s_axil_rready;
// verification monitor
output mon_head_valid; output [16*NCH-1:0] mon_head_data;   // NCH = 14 ([223:0]); 12 for a 12-channel model
// --overlay tops only (§4.6), after m_axis_tlast:
output [23:0] m_axis_vid_tdata; output m_axis_vid_tvalid; input m_axis_vid_tready; output m_axis_vid_tuser; output m_axis_vid_tlast;
```

## 8. Memory rules
All line buffers / FIFOs are simple dual-port (1 write port, 1 read port, separate addresses). Weight ROMs are read-only, width = PE×SIMD×9×4 bits (head: PE×SIMD×4), depth = fold.
No frame buffer anywhere. (The `--overlay` delay line, §4.6, is a FIFO of (HMAX_HALF + 41)·MAX_W + 256 pixels,
9,600 px = 75 lines at MAX_W = 128 since v2.2 (was 9,088 px = 71 lines with the fixed cell centre) — less than a
frame, but a large part of one; docs/overlay.md §5.)

## 9. HDL subset
Must parse in Yosys 0.33, Icarus 12, Verilator 5.020: no multi-dim packed arrays, no `return` in functions, no `import`, no unpacked-array ports, no concurrent SVA in synthesizable files (Verilator-only bind checkers allowed, no `##`).

## 10. Nano variant (iCE40 UP5K, `gen_rtl.py --nano`; docs/nano.md)
Only the network of §1, the folding of §5 and the packet version differ; §2 (integer arithmetic), §3 (peak rule),
§4 (streams, protocol errors), §6 (CSR map), §7 (ports) and §8 (no frame buffer) apply unchanged. **Since v2.2b
the nano top sends packet v2** (§4.4; CSR VERSION = 0x00020000): its head has the 14 channels of §1 (offset
ch12/13) and `sd_nano_peak #(.NCH(14), .WH_MAX(511))` produces the dx/dy codes of §3. (Up to v2.2a: 12-channel
head, packet v1; the generator still produces that top from a 12-channel model.)

* Network (`golden.NANO2_LAYERS`, model arch `nano2`, stored as `arch` in `model/nano_int.npz`):
  L1 conv3x3 1→8 + 2 max pools (4x4/4) · L2 conv3x3 8→16 + max pool · L3 conv3x3 16→16 · L4 conv1x1 16→14 (head,
  int16; `golden.NANO_LAYERS` = the v1 network with a 16→12 head). Stride 8, so the head grid, cell centre and
  packet fields are those of §3/§4. `pool` in `arch` is the
  number of 2x2/stride-2 max pools after a layer (`golden.run_network` applies them in sequence).
* Every requant shift of a layer is the same (`export --common-shift`); the RTL uses it as a constant. The
  q-ROM still holds it, and the generator checks that it is constant.
* Folding: one MAC per clock per layer (tap-serial engine `sd_nano_conv`); F = 88 clocks per input pixel.
  CSR FOLD_F = 88, FOLD_CFG = 0x01010101 (P = 1 for every layer).

## 11. PCB defect-inspection variant (2-channel input, `gen_rtl.py --pcb`; docs/pcb.md)
Only the input width (§4.1, §7) and L1 (§1) differ; §2 (integer arithmetic), §3 (peak rule), §4.2–§4.5 (protocol
errors, internal streams, packets, head monitor), §5 (folding rule), §6 (CSR map) and §8 (no frame buffer) apply
unchanged. `--overlay` is not available for this variant. v2.2: the F4_pcb top sends packet v2; since v2.2b the
committed PCB model has the 14-channel head (real dx/dy).

* Network (`golden.PCB_LAYERS`, stored as `arch` in `model/pcb_int.npz`): L1 conv3x3 **2**→8 + pool, then L2..L5 of
  §1. Input channel 0 = reference image, channel 1 = test image (internal pixel vector: channel c at
  `data[8c +: 8]`, §4.3).
* `s_axis_video`: `TDATA[15:0]` per beat = one pixel position of both images, **`TDATA[7:0]` = reference,
  `TDATA[15:8]` = test** (`golden.pack_px16` / `unpack_px16`); TUSER = SOF, TLAST = EOL and every rule of §4.1/§4.2
  as for the grey input (a zero-filled pixel is 0 in both channels). Port: `input [15:0] s_axis_tdata`.
* Folding at F = 4: L1 SIMD = 2, PE = 2, fold = 4; FOLD_CFG = 0x04080804.
* Classes: 7 defect classes in channels 0..6 (docs/pcb.md §2); channels 7..9 exist (argmax over all 10 as in §3).
