# Design decisions and trade-offs

> Historical design notes. Earlier resource, clock and throughput measurements used a faulty signed clamp. They are invalid for this build. See [current verification](../PUBLIC_STATUS.md).

This guide records implementation choices, alternatives and trade-offs.

---

## 1. Layer-pipelined dataflow instead of a systolic NPU

**Decision.** Every layer has its own engine: L1–L4 conv3x3, L5 conv1x1, plus pools, peak/NMS and formatter. The engines are chained by valid/ready streams. Pixels flow through the whole network once, in raster order. All weights live on chip in ROMs (68,128 ROM bits in total, `params.json` `rom_bits_total`).

**Alternative: a systolic / NPU-style array**, one MAC array reused layer after layer.

| | layer-pipelined (streamdet) | systolic NPU |
|---|---|---|
| memory | line buffers only. Data storage is 70,406 bits at F=16, of which 52,224 are line buffers; one 128×128 frame alone would be 131,072 bits (`reports/resources.md`) | needs whole intermediate feature maps (e.g. 8×64×64 B = 32 KiB after L1+pool) plus usually a frame buffer / DRAM |
| latency | **lines**: 25–32 input lines from a cell's last row to its packet (`reports/latency.md`) | at least one frame, because each layer finishes before the next starts |
| utilisation | each layer is folded to its own input rate, so 4 of 5 layers run at 100 % at F=4 | the array shape fits some layers badly (L1 has CIN = 1, L5 is 1×1) |
| flexibility | the network is baked into the generated top and ROMs; a new net means `make gen` and a new bitstream | general: a new net is just new instructions/weights |
| area scaling | grows with the number of layers | fixed array |

**Why it fits here.** The network is tiny (15,532 weights, `docs/ml_notes.md`), fixed, and the target is a camera-rate stream. The dataflow style gives the two properties a camera pipeline cares about, latency in lines and no external memory, and the area cost is bounded because the net is small. The price is flexibility, and §12 lists it honestly.

## 2. The folding rule

Contract §5: `T_l` = input pixel interval of layer l = F, 4F, 16F, 64F, 64F, because each 2×2 pool divides the pixel rate by 4. For each conv, `P = SIMD·PE` is the **smallest power of two** with `fold = CIN·COUT/P ≤ T_l`. Then SIMD = min(CIN, P) and PE = P / SIMD (`python/streamdet/romfmt.py:fold_params`).

* **fold ≤ T.** This is the throughput constraint: an engine needs `fold` clocks per output pixel and gets one input pixel every `T` clocks.
* **Smallest P.** This is the cheapest engine that keeps up. A larger P only buys idle cycles.
* **Power of two.** CIN/SIMD and COUT/PE become powers of two, so the fold counter `k` splits into bit fields: `pg = k >> log2(NSG)` and `sg = k & (NSG-1)`. The weight-ROM address is simply `k`. The SIMD-group select is an NSG:1 AND-OR mux, and the generator never has to deal with remainders. `sd_conv_core` checks this at elaboration (`CIN/SIMD must be pow2`).
* **SIMD first, then PE.** Input channels are consumed in parallel before output channels are replicated. One accumulator per PE lane, plus one requant lane per PE (2 DSPs each), keeps the expensive per-lane logic low.

Result (`params.json`): F=16 → (SIMD, PE, fold) = (1,1,8) (2,1,64) (2,1,256) (1,1,1024) (1,1,384), 55 MAC/clk. F=4 → (1,2,4) (8,1,16) (8,1,64) (4,1,256) (2,1,192), 200 MAC/clk. Utilisation fold/T is 1.0 for L2–L4 at F=16 and for L1–L4 at F=4. **Those layers have no slack, so zero bubbles is a requirement, not an optimisation.**

**Limitation.** fold = 1 (F = 1 makes L1 fold 1) is rejected at elaboration. The fetch-to-use distance of the column queue is 2 clocks, and the 1×1 hold register needs one clock of slack (`docs/conv_engine.md §5`).

## 3. The 3-slot decoupled line buffer and the single D-counter rule

**Decision** (`rtl/sd_conv3x3.sv`). Three row slots (`sd_ram_sdp`, depth MAX_W, width CIN·8). Global row g lives in slot g mod 3. A **writer** stores input pixels and a **fetcher** reads one column (rows r−1, r, r+1) of all three slots into a 2-entry column queue. Both walk the same global raster order, so one register

```
D = #written − #fetched                (dcnt, sd_conv3x3.sv:61, updated at :125)
```

expresses every dependency:

| action | allowed iff | why |
|---|---|---|
| fetch (r, j), r not the last row of its frame | D ≥ W+1 | input (r+1, j) has been written |
| fetch (r, j), r the last row of its frame | D ≥ 1 | the bottom row is zero padding; **the layer flushes its own last row** instead of waiting for the next frame |
| write | D ≤ 2W−1 (`s_ready = D < 2W`) | the slot entry being overwritten, (g−3, c), had its last read (fetch (g−2, c)) in an earlier clock |

**Why 3 slots instead of the classic "2 line buffers + current row".** With 2 line buffers, writer and compute are in lock-step: input (r+1, c+1) is written in the same step that output (r, c) is computed. After a 2×2 pool, though, the consumer receives a whole row **as a burst** (W' pixels at ≥ 2·fold_producer intervals), followed by a silent row (§5). Lock-step would need either a consumer as fast as the burst (more area) or an input FIFO about one row deep. The third slot lets the writer run up to about W'−2 pixels ahead of the fetcher. **The line buffer itself becomes the elastic buffer**, and the inter-layer FIFOs shrink to 2–4 words (`params.json` `fifos.*.depth`).

Cost: one extra row per conv. That is 1 + 4 + 4 + 4 kbit, about 13 kbit across L1–L4 (row-slot sizes in `reports/resources.md`). It is also why the line-buffer total (52,224 bits including the pool lines) is above the reviewer's < 30 kbit estimate (`STATUS.md` item 3).

**No deadlock, even at W = 2.** The writer stops only at D = 2W. There the fetch condition D ≥ W+1 holds, because W+1 ≤ 2W−1 < 2W for every W ≥ 2 (at W = 2: 3 ≤ 3). The fetcher stops only on a full queue, and a full queue (2 columns) always covers the next pixel's need (≤ 2). So every wait is either for upstream data or for downstream space. Frame boundaries do not change the rules: the last row needs D ≥ 1, and the next frame's first row needs D ≥ W+1, which the writer can always reach. This was simulated with W = 2/H = 2, W = 2/H = 3 and W = 3/H = 2 back-to-back under random valid/ready (`docs/conv_engine.md §2.1`).

**Padding is never stored.** The top and bottom rows are masked at fetch (`fp_top0/fp_bot0`, `sd_conv3x3.sv:150`). Left and right padding is an explicit zero column shifted into the window (`:180-192`).

## 4. The zero-bubble argument (fold ≥ 2)

`docs/conv_engine.md §2.4`. Briefly:

1. **Issue.** The step register advances every clock inside a pixel. On the last step `can_start` is true (`sd_conv_core.sv:96`), so the next pixel's first step issues in the very next clock if its window is available and an output credit is free. The window is loaded on the `px_start` edge and read one stage later, so the previous pixel's last step still reads the old window and there is no hazard.
2. **Columns.** A fetch may issue in the same clock as a pop, because the room check includes this clock's pop (`q_after`, `sd_conv3x3.sv:98`). A column is usable 2 clocks after its fetch. Interior pixels need 1 new column per ≥ 2 clocks. The row-start pixel needs 2 columns, which are fetched during the previous row's last two pixels, and pixel W−1 pops nothing.
3. **Input.** The writer blocks only at D = 2W, which would mean compute is two rows behind. With one input per `fold` clocks, compute keeps pace, so `s_ready` never drops.
4. **Output.** The pipeline after the step register never stalls. Space is reserved at `px_start` by a credit counter (`outst < ODEPTH = 16`, `sd_conv_core.sv:93-122`). With a ready consumer at most ⌈(fold + A + 9)/fold⌉ + 1 ≤ 11 pixels are outstanding at fold = 2, so credits never limit throughput.

Evidence: unit level, cycles/output pixel = fold exactly in 52/52 jobs, including MAX_W 64/128 configs (`docs/conv_engine.md §4`); system level, 0 input-stall clocks at 1 px / F in `stream128`, `sizes_periodic`, `oddw_periodic`, `tall_periodic` and `lat16/24` for both F (`reports/regression.md` gate d). The mutation M4 (write-ahead capped at W'+2 instead of 2W') still gives bit-exact data but makes the zero-stall gate fail with 9.0 M stall clocks (`docs/bug_log_system.md`). So the gate measures throughput, not only correctness.

## 5. Bursts after pooling and analytic FIFO sizing

`docs/fifo_sizing.md`, `python/streamdet/gen_rtl.py:boundary_model/fifo_depths`.

* A 2×2 pool emits **nothing in even rows** and one pixel per two inputs in odd rows. The consumer therefore sees one row of W' pixels as a burst, then a gap.
* **The worst-case burst rate is 2·fold_producer, not 2·T_producer.** A producer with fold < T, such as L1 at F=16 (fold 8, T 16), runs at its fold rate whenever it has a backlog. That happens at **every frame end**, because the last row is computable right after the previous one. This was a real modelling bug (periphery bug #3): the first model assumed 2·T, and the measured L2 line-buffer peak (26) equalled the old bound with zero margin. The fix adds one word at L1→L2 for F=16.
* Model: during a burst the consumer drains `a = 2·fold_l / fold_{l+1}` of it, so `peak_D(W') = W' + 2 + ⌈W'·max(0, 1−a)⌉`. The line buffer holds `cap = 2W'−1`. Then `depth = 2 + max(0, peak_D − cap)` at the **smallest** width W'_min (W = 16 → W' = 8, 4, 2), because the slack W'−2 grows faster with W' than the excess does.
* Results: depths F=16: 3/3/4/2, F=4: 2/3/4/2. Measured maxima at nominal pacing are all ≤ the model, for example the L2 line buffer 110 vs model 114 at F=16 and 94 vs 98 at F=4; every inter-layer FIFO peaks at level 1 (`reports/fifo_occupancy.md`). Under stress they fill exactly to their depth, which is lossless back-pressure (`sd_sva_fifo` asserts they never exceed it).
* **Detection FIFO.** Two adjacent cells can never both be detections, by the asymmetric tie rule of §8. So a grid row has at most ⌈Wg/2⌉ = 8 detections. Depth 16 covers one row plus a footer while TREADY is low.

## 6. int4 × uint8 multipliers in LUTs, DSPs for requant

* The ECP5-85 has 156 MULT18X18D. F=4 needs 200 products per clock. Putting a 4×8 product into an 18×18 DSP wastes about 90 % of it, and there are not enough DSPs anyway.
* `sd_conv_mul4x8.sv` writes `w = −8·b3 + 4·b2 + 2·b1 + b0` as `p = lo + hi + b3`, where `lo = x·{b1,b0}` and `hi ∈ {0, 4x, ~8x, ~4x}`. The two's-complement +1 of the negative terms becomes the carry-in. That is one LUT level plus one carry chain: **~40 LUT4 + 6 CCU2C per product**, compared with ~65 LUT4 + 6 CCU2C + 12 PFUMX for the naive four-term sum (conv bug log #5). Both forms are checked exhaustively over all 4096 operand pairs (`tb/cocotb/conv/tb_mul4x8.sv`).
* The DSPs go where wide products are unavoidable. Requant `(acc+bias)·M0` is 33 × 16 bit, so it uses 2 MULT18X18D per PE lane: 10 at F=16 and 12 at F=4, which match the netlist (`reports/resources.md`).
* `` `define SD_MUL_DSP `` turns every product into a plain `*` with `use_dsp`, which is meant for the Vivado DSP48-vs-LUT comparison (**NOT YET RUN**). Xilinx DSP48E1 can pack two narrow products per slice, so the answer there may differ.

## 7. Requant and every bit width

Contract §2: `t = (acc + bias)·M0` (signed, ≥ 48 bit), `y = (t + 2^(s−1)) >> s` (arithmetic, so round half up), then clamp to [0, 255] (hidden layers, ReLU + saturation) or to [−32768, 32767] (head). The widths in the RTL:

| quantity | width | where |
|---|---|---|
| weight | int4, values [−7, 7] (−8 supported by the hardware and tested) | ROM nibbles, `sd_conv_mul4x8.sv` |
| activation | uint8 (zero point 0) | |
| product | 12 bit signed (|w·x| ≤ 8·255 = 2040) | `sd_conv_mul4x8.sv` |
| dot product per fold step | 12 + ⌈log2(SIMD·KK)⌉: F=4 L1 16, L2/L3 19, L4 18, L5 13; F=16 L1/L4 16, L2/L3 17, L5 12 | `sd_conv_dot.sv` (`WO`) |
| exact sum bound | `SUMB = ⌈log2(KK·CIN·8·255+1)⌉+1` = 16 / 19 / 20 / 21 / 17 for L1…L5 | `sd_conv_core.sv:71` |
| **acc + bias** (bias int32, preloaded on the first SIMD group) | **ACCW = max(32, SUMB) + 1 = 33 bit** for every layer | `sd_conv_core.sv:72`, `:182-184` |
| partial products | `pl = acc[16:0]·M0` (17u × 16u → 33 bit), `ph = acc[32:17]·{0,M0}` (16s × 17s → 33 bit) | `sd_conv_requant.sv` R1 |
| **t = (acc+bias)·M0** | **TW = ACCW + 17 = 50 bit** signed (≥ 48 required) | R2 |
| M0 / shift | uint16 (exported 33,166–64,821) / 6-bit field, s ∈ [1, 47] (exported 16–22), the RTL stores s−1 | q-ROM word {bias[63:32], M0[31:16], rsvd[15:6], shift[5:0]} |
| rounding | `((t >>> (s−1)) + 1) >>> 1` = floor((t + 2^(s−1)) / 2^s) exactly | R3–R4 |
| output | uint8 (hidden) / int16 (head) | R5 clamp |
| box w / h in the packet | 10 bit, clamp(head ch10/11, 0, 1023) | `sd_peak.sv:165-166` |

The largest |acc| actually observed is 23,290 (`reports/onnx_crosscheck.md`), so 33 bits is conservative. It is chosen so that **the hardware never relies on the golden model's `|acc+bias| < 2^31` assertion**: any int32 bias the exporter writes is handled exactly. The rounding identity is verified by the ONNX gate against Python ints and exact `Fraction`s, including forced .5 ties (0 mismatches in 30,000 cases). Since review round 1 it is also checked in ONNX integer ops alone: requant + ReLU + saturation per layer (48.1 M activations), the whole network as one ONNX graph (614,400 head values), and 1,022 constructed exact .5 ties, all with 0 mismatches. ONNX `BitShift` is unsigned-only, so the arithmetic floor shift is built with a 2^62 offset (`reports/onnx_crosscheck.md` section R). The mutant "`+1` removed" is killed with 8192 head-cell mismatches (system M2).

## 8. The asymmetric NMS tie rule

Contract §3: cell (r, c) is a detection iff `score > THRESH` and **earlier neighbours (raster order) are strictly smaller (`<`) while later neighbours are smaller or equal (`<=`)**.

* With a symmetric strict rule (`<` everywhere), two adjacent equal maxima both fail, so the object is **lost**.
* With a symmetric non-strict rule (`<=` everywhere), both pass, so you get **duplicates**.
* The asymmetric rule keeps exactly the raster-earliest of a plateau. It also proves that two adjacent cells can never both be detections, which bounds the detection FIFO (§5).
* The RTL (`sd_peak.sv:113-121`) implements it with masks for out-of-grid neighbours. The argmax over 10 logits breaks ties toward the **smallest class index**. The tournament tree keeps the left (lower-index) candidate unless the right one is strictly greater, which preserves the serial-loop semantics (`:68-79`).
* Sensitivity: flipping one `<=` to `<` is killed with 1030 m_axis mismatches (system M1) and with 1669 / 239 / 2299 beat mismatches at unit level.

## 9. Why the LUT count is 20–26k (the reviewer estimated 6–10k)

`reports/resources.md`: 20,051 LUT4 at F=16 and 27,349 at F=4 (TRELLIS_COMB 31,943 / 44,611 of 83,640, including carry and LUT-RAM slots). The per-engine synthesis at F=4 (`docs/conv_engine.md §2.6`) is L1 2,109 + L2 5,758 + L3 7,492 + L4 9,421 + L5 1,251 ≈ 26.0k LUT4. So **almost all of it is the conv engines**, and the periphery is small. Where it goes:

1. **LUT multipliers.** About 40 LUT4 + 6 CCU2C per product × 200 products at F=4, plus adder trees of PE × (SIMD·KK − 1) adders, 13–20 bit wide. This was a deliberate choice instead of DSPs (§6).
2. **3×3 window plumbing.** Column rotation, a 2-entry column queue and a shifting 3-column window: roughly 7k LUT4 for CIN = 32 (L4), the biggest non-MAC item. A slot-ordered window, with the rotation folded into the SIMD-group select, would trade it for a 3× wider select mux. Not done.
3. **Requant per lane.** A 50-bit add, a 6-level barrel shifter, round and clamp, 5 pipeline stages wide.
4. **LUT-RAM / LUT-ROM.** 920–937 DPR16X4 for the small line buffers and all FIFOs; the L1 / L5 / L2@F4 weight ROMs and every q-param ROM are LUT logic.
5. **Bubble-free control.** Credits, the column queue and the D-counter logic. The critical path is control (`s1_v → px_start → pop → fetch → D add`), not the datapath (`docs/conv_engine.md §2.6`).

The 6–10k estimate assumes DSP multipliers and BRAM for everything. For a DSP-rich Xilinx part, `SD_MUL_DSP` is the knob to turn (NOT YET RUN). On the ECP5-85 the design uses 38 % / 52 % of the LUT slots (F=16 / F=4), so there was no pressure to trade correctness margin or throughput for area.

## 10. Protocol errors: zero-fill, not drop

Contract §4.2, `rtl/sd_in_stage.sv`.

* **The constraint is that there is no frame buffer.** By the time the input stage sees a broken frame (early EOL, missing EOL, mid-frame SOF), the convs have already consumed its first rows. Detections for rows above may already have left `m_axis`, and **they cannot be recalled**.
* **The decision.** The input stage **synthesises the rest of the frame as zeros** (state FILL, one pixel per clock, throttled by normal back-pressure), counts ERR / DROP, and pushes a DROPPED flag through the frame-info FIFO. The formatter sets `DROPPED=1` in that frame's footer. Downstream logic discards beats by frame_id. A mid-frame SOF beat is held, not consumed, during the fill, and it then starts the next frame, so no beat is lost.
* **Why.** Every layer counts rows and columns itself and assumes whole frames (contract §4.3). Zero-fill keeps that invariant system-wide with logic in one module, instead of putting abort paths into nine engines. It is also exactly modelled in `golden.frames_from_stream`, so the system regression checks it bit for bit (51 frames, 30 errors, 24 dropped per F).
* **The alternative.** Buffer a frame's worth of detections at the output and release them only at a clean footer (at most ⌈Wg/2⌉·⌈Hg/2⌉ = 64 beats at 128×128). That is cheap, but it adds a whole frame of latency to every detection, and that is what the design avoids.

## 11. CSR

`rtl/sd_axil_csr.sv`, contract §6.

* **Small AXI4-Lite slave.** AW and W are accepted independently in either order, with one read outstanding, OKAY responses, WSTRB honoured, and unmapped addresses reading 0.
* **Frame size changes only while idle, enforced in hardware** (since review round 1, system bug #9). Every layer derives its counters from `cfg_w/cfg_h`, so a mid-frame size change would wedge the pipeline. Before the review this was only a software obligation, and the reviewer showed that one mid-frame IMG_W write wedges the core until reset.
  * Now the WSTRB-merged IMG_W/IMG_H value is stored only if `busy = 0` and the value is legal: a multiple of 8, 16 ≤ W ≤ MAX_W, 16 ≤ H ≤ 512 (`legal_size`, `w_ok/h_ok`, `sd_axil_csr.sv:79-90`).
  * Otherwise the register keeps its value and **B answers SLVERR** (`:142-144`), so the read-back always equals the size in use.
  * `busy` covers the whole pipeline: a frame is open, or a beat is waiting in the input register slice, or FRAME_CNT ≠ FOOTER_CNT (generated top, `streamdet_top.sv:49-51`).
  * H ≤ 512 keeps Hg ≤ 64, so `cell_y` fits its 6 bits. That was the reviewer's critical finding (system bug #7).
  * THRESH is **not** protected: a mid-frame write takes effect at an unspecified cell.
* **Timing.** The blocks register the derived limits locally (`sd_in_stage.sv:70-74`, `sd_peak.sv:108-110`), which also took the CSR fan-out off the critical path (system bugs #2 and #3: 43.9 MHz → 60 MHz; 61.7 / 57.5 MHz after review round 1).
* **Registered TREADY** (system bug #11). `sd_in_stage` now has a 2-entry input register slice (head plus skid register), and `s_axis_tready = !sk_valid` is a flip-flop (`sd_in_stage.sv:82-104`). That removes the TUSER→TREADY combinational path across the IP boundary. It keeps full rate and costs 1 clock of latency.
* **Observability.** FRAME / DET / ERR / DROP / FOOTER counters, the sticky ERR flag (W1C, and a set wins over a simultaneous clear) and **IN_STALL_CNT**. The zero-stall gate requires the harness count and the CSR count to agree, so the claim is also visible from software. FOLD_F / FOLD_CFG identify the build.

## 12. What was gained and what was lost

| gained | lost / paid |
|---|---|
| Latency of about 28 input lines, about 0.2 of a 128-line frame (`reports/latency.md`) | flexibility: a new network means regenerating RTL and ROMs |
| No frame buffer and no DRAM: about 70 kbit of data storage (`reports/resources.md`) | LUT area: 20–26k LUT4, the multipliers are LUTs |
| Throughput set by one knob F. F=4 gives 878 fps @ 57.5 MHz at 128×128; F=16 gives 236 fps @ 61.8 MHz with 55 MAC/clk | fold = 1 unsupported, so F ≥ 2 |
| Analytic FIFO sizing: every inter-layer FIFO is 2–4 words and the model is ≥ every measurement | the model has to be right; it was wrong once (2·T vs 2·fold) and the measurement caught it |
| Bit-exact to the golden model, with the golden checked against onnxruntime | integer-only semantics fixed by the contract (round half up, int4 [−7, 7]); a different QAT recipe needs the same export |
| Lossless back-pressure end to end (long TREADY=0 bursts in the regression) | frame size only when idle (SLVERR otherwise); dropped frames still emit detections (flagged) |
| Latency gate met at 128×128 with about 9 lines of margin | latency in lines grows like 64/W per grid cell: at W = 16, F = 4 the maximum is 39.95 lines, a 3-clock margin (reported, not gated, `reports/latency.md`) |

## 13. Sub-cell centre offset head and packet v2 (v2.2)

**Problem.** Up to v2.1 a box centre could only be a cell centre `(8c+4, 8r+4)`: up to ±4 px off per axis. For
14–36 px objects that alone caps IoU-based quality: the oracle bound (a perfect detector restricted to the cell
centre) reaches only 0.466 averaged over IoU 0.50:0.95 on the MNIST test set (`reports/map_mnist.md`), and the
measured COCO mAP@[.5:.95] was 0.308.

**Decision.** Two more int16 head channels (L5 32→14) regress the offset of the box centre from the cell centre,
exported so that the int16 value *is* the offset in input pixels (like w/h). The peak unit turns it into a 3-bit
code `d = clamp(v, −4, 3) + 4`, centre = `8c + d` (1-px resolution, code 4 = cell centre). A 12-channel head is
equivalent to offset 0, so models without the offset channels drop into the same format (dx = dy = 4).

| option | bits | centre error from quantisation | verdict |
|---|---|---|---|
| no offset (v1) | 0 | ≤ 4 px | the limit we are removing |
| **3-bit code, 1 px** | 6 | ≤ 0.5 px (MNIST GT centres are on a 0.5-px grid) | **chosen**: the 1-px oracle bound is 0.949 (IoU 0.5..0.95 mean); the network's own error (mean 1.46 px at IoU ≥ 0.5) dominates |
| 4-bit code, 0.5 px | 8 | ≤ 0.25 px | 2 bits more for a gain hidden by the regression error |
| finer w/h (0.5 px) | +2 | ≤ 0.25 px on the size | not done: mean \|w − w_gt\| is 2.0 px, \|h − h_gt\| 1.5 px — the network, not the field, limits size |

**Hardware cost.** In `sd_peak` two clamps (compare against −4 / 3) in the RD0 state next to the w/h clamps, 6 more
bits per cell in the 2-row cell memory (40 → 46 bit) and in the window registers; `sd_det_fmt` only rewires; L5
gains 2 output channels (fold 384 → 448 at F = 16, 192 → 224 at F = 4; still ≤ the interval, MAC/clk unchanged,
weight ROM +17 %). The overlay ring grows 29 → 35 bit per record and the delay line by 4 rows (9,088 → 9,600 px):
a box of grid row R can now start at row 8R − HMAX_HALF instead of 8R + 4 − HMAX_HALF, so a video row has to wait
for one more half cell of grid rows (docs/overlay.md §5).

**Packet v2 (contract §4.4).** v1 used all 64 bits; 6 bits for dx/dy and 2 for a version had to come from
somewhere:

* **frame_id → 4-bit frame tag in detection beats.** Detections always precede their own footer, which carries the
  full 10-bit frame_id; a consumer has to buffer a frame's detections until the footer anyway (DROPPED is only
  known there). The tag still lets the decoder check the association (`golden.decode_stream`).
* **w/h 10 → 9 bit (clamp 511).** Frames are at most 512 px in both directions and the network's receptive field
  is ~38 px; 1023 was never a meaningful box size.
* Kept: cell_y/cell_x (6+6, needed for H, W ≤ 512), class 4, score 16 (the THRESH domain; reducing it would create
  score ties in the AP ranking).

**Versioning so that old consumers fail loudly.** v2 detection beats use type `11`, which no v1 decoder accepts
(the v2.1 `decode_beat` returned `{"type": "bad"}` for it — never a mis-decoded detection), plus a 2-bit version
field (= 2) for future formats. The v2 footer keeps the v1 layout (so frame_id / det_count / DROPPED stay readable)
and puts version 2 in bits [31:28] that v1 defines as zero; the strict v1 decoder rejects it, and the v2 decoder
rejects every unknown version. CSR `VERSION[31:16]` reports the packet version (2 on every top; the nano top was 1 until v2.2b). Alternative
considered: a version only in the footer and a v1-shaped detection beat — rejected because a v1 decoder would
then silently mis-decode every detection (dx/dy bits read as part of w).

**Result** (MNIST held-out set, integer model; `reports/map_mnist.md`, before = v2.1): COCO mAP@[.5:.95]
0.308 → **0.557**, VOC mAP@0.5 0.829 → **0.934**, AP75 0.132 → 0.628; centre F1 0.946 → 0.942 (−0.004, within the
0.01 budget: same network size, the trunk now also serves the offset loss and THRESH was re-chosen on validation).

**Part B (v2.2b): the other models.** Same recipe per model, every selection on validation only (test sets
evaluated once; PCB through the logged `eval_pcb --rerun-reason`, pre-registered rules in reports/pcb_selection.md):

| model (test set) | centre F1 before → after | VOC mAP@0.5 (all maxima) | COCO mAP@[.5:.95] (all maxima) |
|---|---|---|---|
| shapes 320x240 (1,000 scenes) | 0.9875 → 0.9880 | 0.906 → **0.990** | 0.376 → **0.712** |
| PCB 2-ch (1,000 pairs) | 0.843 → 0.832 (−0.012) | 0.259 → **0.772** | 0.056 → **0.338** |
| nano (1,000 MNIST scenes) | 0.814 → 0.828 | 0.671 → **0.773** | 0.222 → **0.350** |

The PCB drop exceeds the 0.01 budget. It was already visible on val (0.845 → 0.830, rule: report, don't tune on
test) and sits almost entirely in mousebite (test F1 0.524 → 0.427; short and spur improve). Most likely cause:
mousebites are 0.7–1.4 px notches, the smallest and least separable class, and the 32-channel L4 trunk now also
has to encode the sub-cell position of every defect, so the class with the least margin pays for the shared
capacity; a single training run per variant cannot separate this from run-to-run variance (v2.1's four
exact-epoch checkpoints alone spread 0.838–0.845 on val). Accepted: the offset head lifts the IoU metrics 3–6x
for the price of −0.012 centre F1.

**v2.5a follow-up (PCB).** Pre-registered and selected on val only
([reports/pcb_selection.md](../reports/pcb_selection.md)). The diagnosis rules out offset decoding, the global
THRESH and offset loss at empty cells. The heatmap itself is weaker: the offset regression competes for the
32-channel trunk.

RTL-neutral fixes tried:
* Stop-gradient into the trunk, offset weight 0.25, mousebite ×2. Each restores centre F1, but at the cost of the
  offsets (val COCO 0.085 / 0.294) or of other classes.
* A second seed of the unchanged recipe reaches val 0.8425 and keeps the offsets (val COCO 0.395). It is the v2.5a
  model: test centre F1 **0.837** (−0.006 vs v2.1, within the budget), COCO mAP 0.393, mousebite 0.459.
* Seed spread is 0.012–0.023 val F1 for both heads, and at equal seed the 14-channel head still costs 0.015–0.026.
  So the trade-off stands, smaller than it looked; the fallback (12-channel PCB default) was pre-registered but not
  needed.

**Nano moves to v2 (decided with numbers).** Cost of the offset path on the iCE40 UP5K, measured with the same
flow (Yosys `synth_ice40 -dsp -abc9 -dff`, nextpnr-ice40 24 MHz, no `--timing-allow-fail`): the v1 nano top
4,667 LC / 22 EBR / 6 DSP / 30.00 MHz; the v2 top **4,700 LC (89 %) / 22 EBR / 6 DSP / 26.80 MHz** (seeds 2, 3:
27.64 / 26.20 MHz, all pass 24 MHz). `sd_nano_peak` keeps its serial structure: the two offset codes are clamped
when the cell is accepted (the head engine still holds `s_data`) and stored with the record (40 → 46 bit, the
3-EBR cell memory is 48 bit wide anyway), the head conv gets 32 more MAC steps per cell (224 of 5,632 clocks),
`sd_det_fmt #(.PKT(2))` is the shared formatter. +33 LC and −3.2 MHz of slack buy COCO mAP 0.222 → 0.350
(AP75 0.07 → 0.24) and F1 0.814 → 0.828, and remove the last v1 top, so one decoder serves every variant.
