# Conv engines (`sd_conv3x3`, `sd_conv1x1`)

Owner: conv RTL. Contract: `docs/contract.md` sections 2, 4.3, 5, 8, 9.
Files:

| file | content |
|---|---|
| `rtl/sd_conv3x3.sv` | 3x3 / pad 1 / stride 1 front end: 3 row-slot line memories, fetch, column queue, 3x3 window |
| `rtl/sd_conv1x1.sv` | 1x1 front end: hold register + window register |
| `rtl/sd_conv_core.sv` | shared folded engine: step issue, weight ROM, SIMD-group select, PE lanes, accumulators, requant, gather, output FIFO, credits |
| `rtl/sd_conv_dot.sv` | one PE lane: SIMD*KK products + pipelined adder tree |
| `rtl/sd_conv_mul4x8.sv` | int4 x uint8 product (LUT form by default, `SD_MUL_DSP` -> `*` with `use_dsp`) |
| `rtl/sd_conv_requant.sv` | one requant lane (5 stages) |
| `rtl/sd_ram_sdp.sv` | simple dual-port RAM (1W/1R, registered read with enable, STYLE auto/block/distributed) |
| `rtl/sd_rom.sv` | `$readmemh` ROM, registered read |
| `tb/cocotb/conv/` | cocotb tests, runner, lint waiver file, synth script |

## 1. Interfaces

```
module sd_conv3x3 #(CIN=8, COUT=16, SIMD=8, PE=1, MAX_W=128, OUT_KIND=0, W_FILE="", Q_FILE="",
                    ODEPTH=16, LPS=2, OBITS=(OUT_KIND==0)?8:16)
module sd_conv1x1 #(CIN=32, COUT=12, SIMD=1, PE=1, MAX_W=128, OUT_KIND=1, W_FILE="", Q_FILE="",
                    ODEPTH=16, LPS=2, OBITS=(OUT_KIND==0)?8:16)
  input  clk, rst_n                      // synchronous active-low reset
  input  [10:0] cfg_w, cfg_h             // this layer's input W,H (3x3: 2..MAX_W, H >= 2); static while frames are in flight
  input  s_valid; output s_ready; input [CIN*8-1:0] s_data; input s_sof, s_eol
  output m_valid; input m_ready; output [COUT*OBITS-1:0] m_data; output m_sof, m_eol
```

* Channel c of a pixel vector at `data[c*8 +: 8]` (input) / `m_data[c*OBITS +: OBITS]` (output).
* `OUT_KIND` 0: ReLU + saturate to uint8 (`OBITS`=8); 1: int16 (`OBITS`=16), no ReLU.
* `W_FILE` / `Q_FILE`: `romfmt.write_weight_rom` / `romfmt.write_qparam_rom` hex files (exact formats of
  `python/streamdet/romfmt.py`; weight ROM depth = fold, address `pe_grp*(CIN/SIMD)+simd_grp`).
* `ODEPTH` (power of 2): output FIFO depth = max pixels in flight (credit limit), LUT-RAM.
* `LPS`: adder-tree levels per pipeline stage (2 = at most two <=20-bit adds per stage).
* AXI-stream rules: `s_ready` and `m_valid` are pure state (registers / compares of registers): no
  combinational `s_valid -> s_ready` or `m_ready -> m_valid` path, so chaining layers cannot form loops.
  `m_data/m_sof/m_eol` come straight from the FIFO read register.
* `s_sof/s_eol` are not used for control (the engine counts with cfg_w/cfg_h); they are checked by
  immediate assertions (`ifndef SYNTHESIS`). `m_sof/m_eol` are generated from the output counters.
* Elaboration checks (instantiate a non-existent module, so every tool stops): fold = CIN*COUT/(SIMD*PE) >= 2,
  SIMD | CIN, PE | COUT, CIN/SIMD power of two, ODEPTH power of two. **fold == 1 is not supported.**

## 2. Architecture

```
                 sd_conv3x3 front end                                    sd_conv_core (shared with 1x1)
 s_* ──► writer ──we──► slot0 ┐                                ┌──────────────────────────────────────────────────────┐
  (s_ready = D < 2W)    slot1 ├─rd(all 3, addr f_c)─► rotate ─►│ px_start ─► S1 step regs k=0..FOLD-1 (pg outer,sg inner)│
                        slot2 ┘  (fetch: D >= W+1 / D >= 1)  + │      │            │                                   │
                        sd_ram_sdp, depth MAX_W, CIN*8 bits  mask   │ W ROM[k]    win[sg] (NSG:1 AND-OR mux)          │
        D = #written - #fetched                   │            │      ▼            ▼                                   │
                                     column queue Q0,Q1 ──pop──►window wc0|wc1|wc2 (3 cols x 3 rows x CIN B) ─► win     │
                                     (2 x 3*CIN bytes)  (0/1/2 per px)│ S2: PE x SIMD x 9 mul4x8 ─► product regs       │
                                                               │      ▼                                                │
                                                               │ adder tree per PE (NT stages) ─► acc (+bias on sg=0)   │
                                                               │      ▼ (sg == NSG-1)                                   │
                                                               │ requant x PE (5 st.) ─► gather G[pg] ─► out FIFO ─► m_*│
                                                               │ credits: started - popped < ODEPTH                    │
                                                               └──────────────────────────────────────────────────────┘
```

### 2.1 Line memories and the dependency rules (3x3)

Rows are numbered globally across frames; global row g is stored in slot `g mod 3` (3 instances of
`sd_ram_sdp`, depth MAX_W, width CIN*8, 1W/1R). Only the zero-padding masks know about frames.

* **Write** of input pixel (g, c) goes to slot g mod 3, address c.
* **Fetch** (r, j) reads address j of all 3 slots at once = column j of input rows r-1, r, r+1 (registered
  read), rotates them into {top, mid, bottom} by `slot(r)`, zeroes top if r is the first row of its frame and
  bottom if r is the last row, and pushes the column into a 2-entry column queue.
* Pixels and fetches walk the same global raster order, so a single register `D = #written - #fetched`
  expresses all dependencies exactly:

| action | allowed iff | meaning |
|---|---|---|
| fetch (r,j), r not last row of its frame | `D >= W+1` | input (r+1, j) already written (earlier clock) |
| fetch (r,j), r last row of its frame | `D >= 1` | input (r, j) written (bottom row is zero padding) — the last row is flushed by the layer itself, it never waits for the next frame |
| write (g,c) | `D <= 2W-1` (`s_ready = D < 2W`) | fetch (g-2, c), the last reader of the slot entry (g-3, c) that is overwritten, was issued in an earlier clock |

* Compute (output pixel (r,c)) pops columns from the queue: c=0 pops 2 (cols 0 and 1, window = {0, col0, col1}),
  0<c<W-1 pops 1 (col c+1, window shifts), c=W-1 pops 0 (window shifts in a zero column). Hence output (r,c)
  starts exactly when input (r+1, min(c+1, W-1)) (or (r, min(c+1,W-1)) for the last row) has been written,
  which is the required reader rule; left/right padding is the explicit zero column, top/bottom padding the
  fetch masks. Nothing padded is ever stored.
* Read-during-write: a fetch never reads an address written in the same clock except for a masked
  (padding) row, whose value is discarded.

**No deadlock (incl. W = 2, H = 2, back-to-back frames).** The writer only stops at `D = 2W`; there the
fetch condition `D >= W+1` holds because `W+1 <= 2W-1 < 2W` for every W >= 2 (W = 2: 3 <= 3). The fetcher
only stops for a full column queue, and a full queue (2 columns) always satisfies the next pixel's need (<= 2),
so compute proceeds unless the output credits are exhausted, i.e. unless downstream does not accept data.
Frame boundaries change no rule (the last row only needs `D >= 1`, the next frame's first row needs `D >= W+1`
which the writer can always reach), so every wait is either for upstream input or for downstream space.
This was also exercised with W=2/H=2, W=2/H=3, W=3/H=2 frames back-to-back under random valid/ready.

### 2.2 Folded MAC engine (`sd_conv_core`)

Fold step k = 0..FOLD-1 of one pixel: `pg = k / NSG` (outer, PE group), `sg = k % NSG` (inner, SIMD group),
weight-ROM address = k (= `pg*NSG + sg`, romfmt). Each step computes PE output channels x SIMD input channels
x KK taps. The window `win` (byte `(ci*KK + t)*8`, t = ky*3+kx) makes SIMD group sg a contiguous slice that is
selected by an AND-OR multiplexer; the ROM nibble order `(pe*SIMD+s)*KK+t` then lines up lane by lane.

Pipeline (stage numbers relative to the step register S1; one step per clock, free running after S1):

| stage | work |
|---|---|
| S0 | issue: `px_start = px_avail & (idle or last step) & credit_ok`; window/queue update on px_start |
| 0 (S1) | weight ROM read (addr k), SIMD-group select -> `act_r` |
| 1 | PE*SIMD*KK `sd_conv_mul4x8` products -> product registers |
| 2 .. A-1 | adder tree, `NT = ceil(clog2(SIMD*KK)/LPS)` register stages, `A = 2+NT` |
| A | `acc = (sg==0 ? bias : acc) + tree` (bias preloaded, exact), q-param ROM read one stage earlier |
| A+1 .. A+5 | requant (R1 DSP partial products, R2 50-bit add, R3 barrel shift, R4 round, R5 clamp) |
| A+6 | gather register G (COUT*OBITS), slice pg |
| A+7 | output FIFO write (complete pixel vector + sof/eol) |
| A+9 | `m_valid` (FIFO registered read) |

Requant (`sd_conv_requant`, per PE lane, 1 value/clock): `t = a*M0` is computed as two 18x18 products
(`a[16:0]*M0` unsigned and `a[32:17]*M0` signed -> 2 MULT18X18D per lane) and one 50-bit add;
`y = (t + 2^(s-1)) >>> s` is computed exactly as `((t >>> (s-1)) + 1) >>> 1`
(floor((floor(t/2^(s-1)) + 1)/2) = floor((t + 2^(s-1))/2^s)), then clamped to [0,255] or [-32768,32767].

### 2.3 Widths

| quantity | bound | width |
|---|---|---|
| product int4 x uint8 | [-8*255, 7*255] (int4 incl. -8) | 12 bit signed |
| dot product per step | SIMD*KK*2040 | 12 + clog2(SIMD*KK) |
| sum over all taps/channels | 9*CIN*8*255 (CIN=32: 587520 < 2^20; contract weights [-7,7] give 9*CIN*7*255) | `SUMB = clog2(KK*CIN*8*255+1)+1` = 21 for CIN=32 |
| acc + bias (bias int32, preloaded) | 2^31 + 2^20 | `ACCW = max(32, SUMB) + 1` = 33 (exact, no reliance on the golden `<2^31` assertion) |
| (acc+bias)*M0 | 2^32 * 2^16 | `ACCW+17` = 50 bit signed (>= 48) |
| shift | s in 1..47 (ROM [5:0]) | 6 bit, s-1 used |

### 2.4 Zero-bubble argument (fold >= 2)

* **Issue:** the step register advances every clock inside a pixel; on the last step `can_start` is true, so
  the next pixel's first step issues in the very next clock if `px_avail & credit_ok`. The window is updated
  on the px_start edge and read one stage later (S1), while the previous pixel's last step reads the old window
  in the same clock: no overlap hazard, no gap.
* **Columns:** a fetch may issue in the same clock as a pop (the queue room check `qn + inflight - pop < 2`
  includes this clock's pop); a column is usable 2 clocks after its fetch. Pixel c (0<c<W-1) needs 1 new column
  per FOLD >= 2 clocks; the row-start pixel needs 2, which are fetched during the two preceding pixels
  (pixel W-1 pops nothing). With W = 2 the 2 columns of row r+1 are fetched in the 2*FOLD clocks of row r.
* **Input:** the writer is only blocked at `D = 2W`, which needs the fetcher (hence compute) to be 2 rows
  behind the input. With an input pixel every FOLD clocks the compute keeps pace (it is at most W+1 pixels +
  a few clocks behind), so `s_ready` never drops.
* **Output:** the pipeline after S1 never stalls. Space is reserved at px_start by a credit counter
  (pixels started - pixels popped < ODEPTH = 16); with `m_ready = 1` at most `ceil((FOLD+A+9)/FOLD)+1 <= 11`
  pixels are outstanding at FOLD = 2, so credits never limit a ready downstream.
* 1x1: the hold register is freed on px_start and refilled one clock later; FOLD >= 2 leaves >= 1 clock slack.

Measured (section 4): cycles per output pixel == FOLD exactly for every configuration, across row and frame
boundaries (frames back-to-back), and 0 back-pressure cycles with one input pixel exactly every FOLD clocks.

### 2.5 Latency

* `A = 2 + ceil(clog2(SIMD*KK)/2)`: 3x3 SIMD 1/2/4/8/16 -> A = 4/5/5/6/6; 1x1 SIMD 1/2/4 -> A = 2/3/3.
* px_start of a pixel -> its `m_valid`: **FOLD + A + 9** clocks (e.g. L3@F4: 64+6+9 = 79).
* 3x3: write of the last input pixel an output depends on ((r+1, c+1), or (r, c+1) for the last row)
  -> px_start >= 3 clocks later (D update, fetch, queue) -> `m_valid` at **+FOLD + A + 12**.
  Row/frame latency is therefore ~W+2 input pixels plus that pipeline latency.
* 1x1: input accepted -> px_start next clock -> `m_valid` after **FOLD + A + 10**.

### 2.6 Resources (formulae)

| block | 3x3 | 1x1 |
|---|---|---|
| line memory | 3 x MAX_W x CIN*8 bit (block RAM) | - |
| weight ROM | FOLD x PE*SIMD*KK*4 bit (= KK*4*CIN*COUT bit) | same, KK=1 |
| q-param ROM | PE copies of COUT x 64 bit (LUT ROM) | same |
| window / queue / act FF | 3*24*CIN + 2*24*CIN + 72*SIMD | 2*8*CIN + 8*SIMD |
| multipliers (LUT) | PE*SIMD*9 x (6 CCU2C + ~40 LUT4) | PE*SIMD x same |
| adder trees | PE x (SIMD*KK - 1) adders, 13..20 bit | same |
| DSP | 2 MULT18X18D per PE lane (requant) | same |
| output | ODEPTH x (COUT*OBITS + 2) LUT-RAM + COUT*OBITS FF gather | same |

For single-engine resource estimates run `tb/cocotb/conv/synth_conv.sh` against this revision.

## 3. `SD_MUL_DSP`

`sd_conv_mul4x8` holds the only multiplier description. Default: LUT form
`p = (x*{b1,b0}) + hi + b3`, `hi` in {0, 4x, ~8x, ~4x} (one LUT level + one carry chain, no `*`).
With `` `define SD_MUL_DSP `` it becomes `(* use_dsp = "yes" *) wire signed [11:0] prod = $signed(w) * $signed({1'b0,x})`
for a Vivado DSP48-vs-LUT comparison. Both are checked exhaustively (all 4096 operand pairs,
`tb/cocotb/conv/tb_mul4x8.sv`) and the cocotb matrix runs two full configs with `-DSD_MUL_DSP`.

## 4. Verification

`tb/cocotb/conv/run_all.sh [-j N]` (from anywhere) runs: Verilator `--lint-only -Wall` (6 configs x
{LUT, SD_MUL_DSP}), yosys `proc; check -assert` (3 configs), the exhaustive multiplier check (both forms) and
the cocotb/Icarus matrix `run_conv.py`; exit status != 0 on any failure.

* Reference: `golden.conv_acc` + `golden.requant` only (`tb/cocotb/conv/conv_ref.py`).
* Configs: every distinct (KK, CIN, COUT, SIMD, PE) from `romfmt.fold_params(..., layer_intervals(F))` for
  F in {16, 8, 4, 2}, plus extras (3x3 with int16 output, 1x1 with uint8 output, `SD_MUL_DSP` 3x3 and 1x1,
  int4 weights including -8). Each config: 2 builds with different random weights/q-params (seeds 1, 2).
* Weights random in [-7,7] (-8 in the "m8" builds) plus all-+7, all--7 and all-0 filters; q-params mix
  normal channels with M0=1, M0=65535, shift=1, shift=47 (with M0=65535 and |bias| up to 2^30), bias
  ~ -2^30 (all-zero output / -32768), bias ~ +2^30 (saturation at 255 / 32767).
* Images: random uint8 with rectangular runs of 0 and 255, full-255 rows, some all-0 / all-255 frames;
  every frame different.
* Sizes (W x H x frames back-to-back): 2x2x3, 2x3x2, 3x2x2, 4x4x2, 8x4x2, 5x7x1, 16x8x1, 16x16x1 (1x1: 2x2,
  1x3, 3x1, ...); groups are trimmed for large fold to keep Icarus fast. cfg_w/cfg_h change only between groups
  after a full drain.
* Runs per build: `rnd_a` (P(valid)=0.6, P(ready)=0.5), `rnd_b` (0.25/0.9), `rnd_c` (0.95/0.3, fold<=64),
  `full` (valid=1, ready=1: cycles/pixel), `periodic` (one input pixel exactly every FOLD clocks, ready=1:
  back-pressure count). Output data, `m_sof`, `m_eol` compared beat by beat; no extra beats allowed.
* Sanity of the checker: deliberately broken RTL (rounding without +1; wrong `px_sof`; fetch room check
  ignoring the same-clock pop) is caught (265 / 72 mismatches; 2-vs-3-cycle intervals at fold 2).

Results (all 46 builds PASS, 0 mismatches):

| config (k,CIN,COUT,SIMD,PE,kind) | used by | fold | seed | pixels | mismatches | full-rate cycles/px (min/max) | periodic back-pressure | cycles | status |
|---|---|---|---|---|---|---|---|---|---|
| 3x3,1,8,1,1,u8 | L1@F16 L1@F8 | 8 | 1 | 983 | 0 | 8/8 | 0 | 8813 | PASS |
| 3x3,1,8,1,1,u8 | L1@F16 L1@F8 | 8 | 2 | 983 | 0 | 8/8 | 0 | 8764 | PASS |
| 3x3,8,16,2,1,u8 | L2@F16 | 64 | 1 | 695 | 0 | 64/64 | 0 | 46377 | PASS |
| 3x3,8,16,2,1,u8 | L2@F16 | 64 | 2 | 695 | 0 | 64/64 | 0 | 46377 | PASS |
| 3x3,16,32,2,1,u8 | L3@F16 | 256 | 1 | 228 | 0 | 256/256 | 0 | 61306 | PASS |
| 3x3,16,32,2,1,u8 | L3@F16 | 256 | 2 | 228 | 0 | 256/256 | 0 | 61302 | PASS |
| 3x3,32,32,1,1,u8 | L4@F16 | 1024 | 1 | 180 | 0 | 1024/1024 | 0 | 194891 | PASS |
| 3x3,32,32,1,1,u8 | L4@F16 | 1024 | 2 | 180 | 0 | 1024/1024 | 0 | 194879 | PASS |
| 1x1,32,12,1,1,s16 | L5@F16 L5@F8 | 384 | 1 | 89 | 0 | 384/384 | 0 | 34365 | PASS |
| 1x1,32,12,1,1,s16 | L5@F16 L5@F8 | 384 | 2 | 89 | 0 | 384/384 | 0 | 34380 | PASS |
| 3x3,8,16,4,1,u8 | L2@F8 | 32 | 1 | 695 | 0 | 32/32 | 0 | 23554 | PASS |
| 3x3,8,16,4,1,u8 | L2@F8 | 32 | 2 | 695 | 0 | 32/32 | 0 | 23556 | PASS |
| 3x3,16,32,4,1,u8 | L3@F8 | 128 | 1 | 420 | 0 | 128/128 | 0 | 56632 | PASS |
| 3x3,16,32,4,1,u8 | L3@F8 | 128 | 2 | 420 | 0 | 128/128 | 0 | 56642 | PASS |
| 3x3,32,32,2,1,u8 | L4@F8 | 512 | 1 | 180 | 0 | 512/512 | 0 | 97616 | PASS |
| 3x3,32,32,2,1,u8 | L4@F8 | 512 | 2 | 180 | 0 | 512/512 | 0 | 97637 | PASS |
| 3x3,1,8,1,2,u8 | L1@F4 | 4 | 1 | 983 | 0 | 4/4 | 0 | 4787 | PASS |
| 3x3,1,8,1,2,u8 | L1@F4 | 4 | 2 | 983 | 0 | 4/4 | 0 | 4819 | PASS |
| 3x3,8,16,8,1,u8 | L2@F4 | 16 | 1 | 983 | 0 | 16/16 | 0 | 16846 | PASS |
| 3x3,8,16,8,1,u8 | L2@F4 | 16 | 2 | 983 | 0 | 16/16 | 0 | 16848 | PASS |
| 3x3,16,32,8,1,u8 | L3@F4 | 64 | 1 | 695 | 0 | 64/64 | 0 | 46410 | PASS |
| 3x3,16,32,8,1,u8 | L3@F4 | 64 | 2 | 695 | 0 | 64/64 | 0 | 46411 | PASS |
| 3x3,32,32,4,1,u8 | L4@F4 | 256 | 1 | 228 | 0 | 256/256 | 0 | 61339 | PASS |
| 3x3,32,32,4,1,u8 | L4@F4 | 256 | 2 | 228 | 0 | 256/256 | 0 | 61297 | PASS |
| 1x1,32,12,2,1,s16 | L5@F4 | 192 | 1 | 329 | 0 | 192/192 | 0 | 63431 | PASS |
| 1x1,32,12,2,1,s16 | L5@F4 | 192 | 2 | 329 | 0 | 192/192 | 0 | 63422 | PASS |
| 3x3,1,8,1,4,u8 | L1@F2 | 2 | 1 | 983 | 0 | 2/2 | 0 | 2999 | PASS |
| 3x3,1,8,1,4,u8 | L1@F2 | 2 | 2 | 983 | 0 | 2/2 | 0 | 3032 | PASS |
| 3x3,8,16,8,2,u8 | L2@F2 | 8 | 1 | 983 | 0 | 8/8 | 0 | 8823 | PASS |
| 3x3,8,16,8,2,u8 | L2@F2 | 8 | 2 | 983 | 0 | 8/8 | 0 | 8824 | PASS |
| 3x3,16,32,16,1,u8 | L3@F2 | 32 | 1 | 695 | 0 | 32/32 | 0 | 23555 | PASS |
| 3x3,16,32,16,1,u8 | L3@F2 | 32 | 2 | 695 | 0 | 32/32 | 0 | 23566 | PASS |
| 3x3,32,32,8,1,u8 | L4@F2 | 128 | 1 | 420 | 0 | 128/128 | 0 | 56697 | PASS |
| 3x3,32,32,8,1,u8 | L4@F2 | 128 | 2 | 420 | 0 | 128/128 | 0 | 56654 | PASS |
| 1x1,32,12,4,1,s16 | L5@F2 | 96 | 1 | 329 | 0 | 96/96 | 0 | 31846 | PASS |
| 1x1,32,12,4,1,s16 | L5@F2 | 96 | 2 | 329 | 0 | 96/96 | 0 | 31837 | PASS |
| 3x3,8,16,4,1,s16 | extra:int16-out | 32 | 1 | 695 | 0 | 32/32 | 0 | 23554 | PASS |
| 3x3,8,16,4,1,s16 | extra:int16-out | 32 | 2 | 695 | 0 | 32/32 | 0 | 23556 | PASS |
| 1x1,32,12,4,1,u8 | extra:u8-out | 96 | 1 | 329 | 0 | 96/96 | 0 | 31846 | PASS |
| 1x1,32,12,4,1,u8 | extra:u8-out | 96 | 2 | 329 | 0 | 96/96 | 0 | 31837 | PASS |
| 3x3,8,16,8,2,u8+SD_MUL_DSP | extra:SD_MUL_DSP | 8 | 1 | 983 | 0 | 8/8 | 0 | 8823 | PASS |
| 3x3,8,16,8,2,u8+SD_MUL_DSP | extra:SD_MUL_DSP | 8 | 2 | 983 | 0 | 8/8 | 0 | 8824 | PASS |
| 3x3,1,8,1,4,u8 | extra:w=-8 | 2 | 1 | 983 | 0 | 2/2 | 0 | 2999 | PASS |
| 3x3,1,8,1,4,u8 | extra:w=-8 | 2 | 2 | 983 | 0 | 2/2 | 0 | 3032 | PASS |
| 1x1,32,12,4,1,s16+SD_MUL_DSP | extra:1x1 SD_MUL_DSP | 96 | 1 | 329 | 0 | 96/96 | 0 | 31846 | PASS |
| 1x1,32,12,4,1,s16+SD_MUL_DSP | extra:1x1 SD_MUL_DSP | 96 | 2 | 329 | 0 | 96/96 | 0 | 31837 | PASS |

## 5. Known limitations / notes

* fold == 1 (stretch F=1) is rejected at elaboration. It would need a deeper column queue (fetch-to-use is
  2 clocks) and a hold-register bypass in the 1x1 front end.
* `cfg_w`, `cfg_h` must be static while frames are in flight (drain between size changes).
* The 3x3 window plumbing (column rotation, 2-entry queue, shifting window) costs ~9 LUT/byte of CIN*3
  (~7k LUT4 for CIN=32) — the biggest non-MAC item for L4. A slot-ordered window with rotation folded into
  the SIMD-group select would trade it against a 3x wider select mux; not done.
* The q-param ROM is replicated per PE lane (tiny: COUT x 64 bit LUT ROM each).
* Read-during-write on the masked padding row of a line memory returns undefined data on hardware; it is
  discarded by the mask.
