# streamdet periphery modules

Everything around the conv engines: input protocol stage, pooling, FIFOs, peak/NMS,
packet formatter, CSR, plus the top-level generator. Binding spec: `docs/contract.md`;
bit-exact reference: `python/streamdet/golden.py`.

```
 s_axis_video ─► sd_in_stage ─px─► L1 conv3x3 ─► sd_maxpool2 ─► sd_fifo ─► L2 conv3x3 ─► pool ─► fifo
                   │  │                                                                          │
                   │  └─fi push─► sd_fifo(1b x 8) ─────────────────────────────┐                ▼
                   │                                                           │      L3 ─► pool ─► fifo ─► L4 ─► fifo ─► L5 conv1x1
                   └─counters/err_evt─► sd_axil_csr ◄─► s_axil                 │                                          │ head cells
                                           │ cfg_w/h, thresh                   ▼                                          ▼
                                           └──────────────────────────► sd_det_fmt ◄── det records / eof ◄── sd_peak ◄────┘
                                                                            │
                                                                            ▼ m_axis_det (64b, TLAST on footer)
```

All internal streams are `valid/ready/data/sof/eol`; every module tracks row/col with its
own counters from the CSR size (divided by the cumulative stride) and only *checks* the
incoming `sof/eol` (simulation `$error`s and Verilator SVA binds).

HDL subset: no packages, no multi-dim packed arrays, no `return`, no unpacked-array ports,
no concurrent SVA in `rtl/` (Verilator-only checkers live in `tb/sva/`). Every memory is
simple dual port (1 write port, 1 registered read port).

---

## sd_fifo

```
            ┌──────────── storage: DEPTH-1 words, 1W/1R RAM ────────────┐
 s_data ─┬─►│ mem[wptr] <= s_data (wr)        rq <= mem[rptr] (rd)      │──► rq ─┐
         │  └────────────────────────────────────────────────────────────┘        ├─mux(sel_b)─► m_data
         └──────────────── bypass: bq <= s_data (byp) ────────────────────► bq ─┘
 s_ready = (cnt != DEPTH-1)            m_valid = register          level = cnt + m_valid
```

| port | dir | width | |
|---|---|---|---|
| `clk, rst_n` | in | 1 | synchronous active-low reset |
| `s_valid, s_ready, s_data` | | 1,1,WIDTH | write side |
| `m_valid, m_ready, m_data` | | 1,1,WIDTH | read side (first word fall through) |
| `level` | out | `$clog2(DEPTH+1)` | occupancy 0..DEPTH (storage + output stage) |

* Capacity exactly `DEPTH` (≥ 2): `DEPTH-1` RAM words + 1 output-stage word.
* `byp = push & cnt==0 & (!m_valid | m_ready)`: the word goes straight to the output stage
  (1-cycle latency). Otherwise it is written to RAM; `rd = cnt!=0 & (!m_valid | m_ready)`
  moves the RAM head into the output stage through the registered read port.
* RAM write and read never address the same word in one cycle (`cnt` ∈ 1..DEPTH-2 when
  both happen), so no read-during-write behaviour is relied on.
* No combinational path `m_ready → s_ready` (count compare) nor `s_valid → m_valid`.
  One transient: if the output stage drains while the RAM is full, `s_ready` stays low for
  one cycle with `level = DEPTH-1` (the refill happens in that cycle).
* Full throughput (push and pop every clock) for every `DEPTH ≥ 2` — the first version had
  no bypass and ran at half rate for `DEPTH = 2` (bug log #1).

## sd_in_stage

```
 s_axis ──► input slice (head d_* + skid sk_*) ──► decode (state, col,row) ──► output register ──► m_*
            tready = !sk_valid (register)           │                         ▲  zero pixels in FILL
                 ├─► frame-info push (dropped) on the last pixel of every frame
                 └─► err_cnt / drop_cnt / frame_cnt / stall_cnt / err_evt pulse
```

Ports: `cfg_w, cfg_h [10:0]`; `s_axis_tdata[7:0], tvalid, tready, tuser(SOF), tlast(EOL)`;
`m_valid, m_ready, m_data[7:0], m_sof, m_eol`; `fi_valid, fi_ready, fi_dropped`;
`frame_cnt, err_cnt, drop_cnt, stall_cnt [31:0]`, `err_evt` (1-clk pulse per protocol
error), `in_busy` (frame open or a beat waiting in the input slice; part of CSR busy).

Input register slice (review round 1, finding 8): every s_axis beat is first captured in a
2-entry skid buffer; the decoder below works on its head register exactly as it used to work
on the port. `s_axis_tready = !sk_valid` is a flip-flop: no combinational path from
TVALID/TUSER/TLAST to TREADY across the IP boundary. Full rate (1 beat/clock) is kept, the
latency grows by one clock; a held beat (e.g. the mid-frame SOF during a fill) sits in the
head register and TREADY drops once the skid register is also full.

State machine (exactly `golden.frames_from_stream`):

```
          SOF beat (emit px at (0,0))                       pixel W*H-1 emitted
  IDLE ─────────────────────────────────► RUN ───────────────────────────────► IDLE
   │ ▲  non-SOF beat: discard;               │ early EOL / missing EOL: emit the offending
   │ │  first of a run counts 1 error        │ pixel, err++ drop++ ─────────────────► FILL
   │ │  (not while `dropping`)               │ SOF beat (mid-frame): NOT accepted,
   │ │                                       │ err++ drop++ ────────────────────────► FILL
   │ └──────────── last zero pixel emitted ◄─┴──────────────── FILL: emit zeros;
   │                                                          accept+discard non-SOF beats,
   └ SOF with TLAST (error on pixel 0) → FILL                 hold an SOF beat (tready=0)
```

* Error on the very last pixel (missing EOL at (H-1,W-1)): the pixel is emitted, the frame
  closes immediately (dropped), no fill.
* After any error `dropping=1`: later non-SOF beats are discarded **without** counting
  (golden `dropping`); the junk counter `in_junk` is only for beats outside any frame
  after a regularly closed frame; both are cleared by the next SOF.
* Mid-frame SOF: the SOF beat stays in the input slice during the fill and is consumed by
  IDLE as the first pixel of the next frame — no beat is lost.
* `m_sof`/`m_eol` are regenerated from the own counters, never copied from the input.
* The last pixel of a frame is emitted only if `fi_ready` (frame-info FIFO has room);
  `fi_valid` is the registered push one clock later. `sd_fifo.s_ready` is count based, so
  it cannot drop between check and push (asserted in simulation).
* `stall_cnt` counts clocks with `TVALID & !TREADY` on the port (including the clocks the
  input slice is full while an SOF is held during a zero fill).
* Timing (docs/bug_log_system.md #2): the limits `W-1`, `H-1` are registered locally from
  the CSR (static while a frame is open), and the four counters increment one clock after
  the event (`inc_*` registers) so the 32-bit counter enables are not on the s_axis decode
  path.
* Zero fill runs at one pixel per clock (output-register limited), i.e. faster than the
  nominal 1 pixel / F; the pipeline throttles it by back-pressure (see fifo_sizing.md).

## sd_maxpool2

```
 even row: even col  h <= px            odd col  lb[col/2] <= max(h, px)
 odd  row: even col  h <= px,           odd col  m <= max(h, px, lb_q)  → output register
                     lb_q <= lb[col/2]  (registered read, issued one beat earlier)
```

Parameters `C`, `MAX_W`; ports `cfg_w, cfg_h` (input dims), `s_*` (C×8 bit), `m_*`.
Line buffer `MAX_W/2 × C×8` simple dual port: written only in even rows, read only in odd
rows (no same-row conflict). `s_ready = !(odd row & odd col) | !m_valid | m_ready`: beats
that do not produce an output are always accepted, one beat per clock when the output is
drained. `m_sof` on output (0,0), `m_eol` on output col `W/2-1`. Works for any even W, H ≥ 2.

## sd_peak

```
           ┌── argmax(10 x int16, ties → smallest) + clamp(w,h) + offset codes ──┐
 head cell ┤                                                    ▼ n_cell {dx,dy,cls,score,w,h} (46b)
           └──────────────► 2-row cell memory  mem[{row parity, col}] (2·MAX_WG × 46, SDP)
                                    │ RD0: R-2[C]   RD1: R-1[C]   SH: write R[C]
                                    ▼
                3x3 score window (registers) st/sm/sb × col0..2, col valid cv0..2
                 decide centre (R-1, col1):  score > THRESH, earlier nbrs <, later nbrs <=
```

Parameters: `MAX_WG`, `NCH` (head channels: 12, or 14 with the v2.2 centre-offset channels), `WH_MAX`
(w/h clamp: 1023 for packet v1, 511 for packet v2). Ports: `cfg_wg, cfg_hg [7:0]` (≥ 2), `cfg_thresh[15:0]`,
`s_valid, s_ready, s_data[16·NCH−1:0], s_sof, s_eol`; output records `m_valid, m_ready, m_eof, m_y[5:0],
m_x[5:0], m_cls[3:0], m_score[15:0], m_w[9:0], m_h[9:0], m_dx[2:0], m_dy[2:0]` (offset codes
`clamp(ch12/13, −4, 3) + 4`, computed in RD0 next to the w/h clamp; constant 4 = cell centre when NCH = 12).

Sequencer (one cell at a time; ≈ 6–9 clocks per cell, the head delivers one cell per 64·F
clocks). Timing (docs/bug_log_system.md #1, #3): the argmax is a tournament tree pipelined
over IN (register the cell) / RD0 (levels 1-2) / RD1 (levels 3-4 -> `n_cell`); the detection
decision is registered in an extra state EVP before EV uses it; THRESH is registered locally.
In the diagram below every `EV` is entered through `EVP`.

```
 IN ─accept cell (R,C)─► RD0 ─► RD1 ─► SH (shift window, write cell) ─┬─ R≥1 & C≥1 ─► EV
  ▲                                                                   └─ else ──► advance
  │  EV: decide (R-1,C-1) [wait for output slot if detection]
  │      C = Wg-1 & !end ─► SHE (shift in empty column) ─► EV (decide (R-1,Wg-1)) ─► advance
  │  advance: next (R,C); after the last cell of the frame R becomes Hg = *virtual row*:
  │           RD0/RD1/SH run without input (bottom row absent, nothing written) and decide
  │           the last grid row; after the virtual row ─► EOF (emit m_eof) ─► IN
```

* The last grid row is flushed by the frame end itself (virtual row) — never by the next
  frame's data.
* Out-of-grid neighbours are masked with row validity (`R≥2` top, `R≥1` middle, `R<Hg`
  bottom) and column validity (`cv*`, cleared at C=0, empty column shifted in at row end).
* Raster tie rule: neighbours top row + left are "earlier" (`<`), right + bottom row are
  "later" (`<=`); centre must satisfy `score > THRESH` (signed).
* Output register with valid/ready: a detection is only latched when the slot is free.
* Corner cases covered by tests: 2x2/2x3/3x2 grids, all-equal (flat) plateaus, class ties,
  THRESH = −32768 / 32767, all-below-threshold frames (EOF only).

## sd_det_fmt

```
 PKT=2: peak record ─► {2'b11,2'd2,frame_id[3:0],y,x,cls,score,dx,dy,w[8:0],h[8:0]} ─┐
        peak eof ────► {2'b10,frame_id,det_count,000,DROPPED,4'd2,28'b0} + TLAST ──┤
 PKT=1: peak record ─► {2'b01,frame_id,y,x,cls,score,w,h} ─────────────────────────┤
        peak eof ────► {2'b10,frame_id,det_count,000,DROPPED,32'b0} + TLAST ───────┴─► sd_fifo(65b × OUT_DEPTH) ─► m_axis
                         ▲ fi FIFO pop (DROPPED)
```
Packet formats: contract §4.4 (v2 in every generated F-top since v2.2, v1 in the nano top).

`s_ready = fifo.s_ready & (!s_eof | fi_valid)`; the frame-info FIFO is popped exactly
when the footer is pushed. `frame_id` (10 bit) increments per footer and wraps at 1024,
`det_count` (16 bit) resets per footer. `det_cnt`/`footer_cnt` count beats actually
transferred on `m_axis` (CSR DET_CNT / FOOTER_CNT). `TREADY` low fills the FIFO, then
`s_ready` falls and the peak unit, the head stream, the conv engines and finally
`s_axis_tready` stall — nothing is lost or duplicated (heavy back-pressure test).

## sd_axil_csr

Parameters `F`, `FOLD_CFG`, `RESET_W`, `RESET_H`, `MAX_W`, `MAX_H` (512). Contract §6 map.

```
 AW ─► aw_have/aw_addr ─┐
                        ├─ both & !bvalid ─► register write ─► bvalid (OKAY / SLVERR) ─► bready
 W  ─► w_have/w_data ───┘
 AR (when !rvalid) ─► rdata <= mux(araddr) ─► rvalid (OKAY) ─► rready
```

* AW and W are independent (`awready = !aw_have`, `wready = !w_have`): either order or
  simultaneous; a second AW/W pair may be captured while a B response is pending; it is
  executed after the B handshake. One read outstanding.
* WSTRB honoured. IMG_W, IMG_H, THRESH are 16-bit registers (`[31:16]` read 0).
* IMG_W / IMG_H are protected (review round 1, findings 1, 3, 9): the WSTRB-merged value is
  written only if `busy` = 0 and it is legal (multiple of 8, 16..MAX_W resp. 16..512);
  otherwise the register is unchanged and B answers **SLVERR**. Only legal values can be
  stored, so the 16-bit read-back always equals the size in use (`cfg_img_w/h` = bits
  `[10:0]` lose nothing).
* STATUS bit0 sticky ERR: set by `err_evt`, cleared by writing 1 to bit 0 (byte lane 0);
  a set in the same clock as the clear wins. Bit1 BUSY = `in_busy | FRAME_CNT != FOOTER_CNT`
  (frame open, beat waiting in the input slice, or a started frame whose footer has not been
  sent yet).
* Unmapped addresses read 0 and ignore writes (OKAY); SLVERR only for refused IMG_W/IMG_H writes.
  Address bits [1:0] are ignored.

## Verification

`tb/cocotb/periph/run_all.sh` runs Verilator `-Wall` lint, `yosys proc; check -assert`,
all cocotb/Icarus benches (`run_periph.py`) and the Verilator SVA bench
(`tb/sva/run_sva.sh`). `run_periph.py top` (or `--all`) additionally runs the generated
top-level smoke tests (needs `rtl/generated/F16`, `rtl/generated/F4`).

| bench | stimulus | reference |
|---|---|---|
| `test_sd_fifo` (DEPTH 2,3,5,16) | phases fill/drain/stream, random | occupancy model, order, full-rate check |
| `test_sd_in_stage` | 16x16, 32x16, legal + 9 error scenarios, random TVALID/m_ready, frame-info back-pressure | `golden.frames_from_stream` (pixels, sof/eol, dropped, ERR/DROP/FRAME/STALL counters) |
| `test_sd_maxpool2` (C 1,3,8) | 2x2 … MAX_W, ties/extremes, random valid/ready + full-rate | `golden.maxpool2` |
| `test_sd_peak_fmt` | grids 2x2…16x16, plateaus, class ties, thresholds −32768/32767/…, random TREADY, 1032 frames (frame_id wrap) | `golden.frame_beats` |
| `test_sd_axil_csr` | all registers, WSTRB, W1C, set/clear collision, AW/W order permutations, pending-B | register model |
| `test_top_smoke` | generated top, 16x16 + 32x32, F=16 and F=4 | `golden.expected_output` + every head logit |
| `tb/sva` (Verilator) | random traffic, bursty back-pressure | bound checkers (stream stability, FIFO invariants, frame structure, AXI-Lite) |
