# FIFO sizing (analytic)

The generator (`python/streamdet/gen_rtl.py`, functions `boundary_model`, `fifo_depths`,
`det_fifo_depth`) computes every FIFO depth from the formulas below and writes the
intermediate numbers to `rtl/generated/F*/params.json` (`fifos.*`). The system-level
simulation can compare measured maximum occupancy (`sd_fifo.level`) to
`expected_max_level` from that file.

Notation: `T_l` = input pixel interval of layer l (contract §5: F, 4F, 16F, 64F, 64F),
`fold_l` = service time of conv l per output pixel (= clocks per input pixel when busy),
`W'` = width of the consumer conv's input, `W_min = 16` (smallest legal image width).

## 1. What the conv engine buffers by itself (sd_conv3x3, RTL-A)

* 3 row slots (line memories) per conv. Write side accepts while
  `D = written − fetched ≤ 2W'−1` (the slot entry being overwritten has had its last fetch).
* Fetch of row r column j needs `D ≥ W'+1` (pixel (r+1, j) written), except for the last
  row of a frame (`D ≥ 1`): the last row is computed without waiting for the next frame.
* So in steady state the engine idles at `D ≈ W'+1` and can absorb roughly `W'−2` pixels of
  **write-ahead** before back-pressuring (`s_ready = D < 2W'`). This is the main elastic
  buffer of the pipeline; the inter-layer FIFOs only need to cover what exceeds it.
* `sd_conv1x1` (L5): 1-entry hold register, freed every `fold_5` clocks.
* Each engine's output side has a 16-entry credited output FIFO (ODEPTH), so the engine
  never stalls mid-pipeline; that does not change the analysis below because downstream
  pools/FIFOs are never full in nominal operation.

## 2. Burst pattern after a 2x2 pool

The producer conv l emits its output rows in raster order. A 2x2 pool emits **nothing in
even rows** and **one pixel per two input pixels in odd rows**. So for the consumer conv
l+1 one input row (W' = W_l/2 pixels) arrives as a burst during one producer row, followed
by a gap of one producer row.

* Nominal producer rate: one pixel per `T_l` → burst interval `2·T_l`.
* Worst case: a producer with `fold_l < T_l` (utilisation < 1) runs at its fold rate
  whenever it has a backlog. That happens at **every frame end**: its last row is
  computable as soon as it is written (no row below), right after the previous row
  finished, so the last row is produced at `1/fold_l`. Burst interval then is `2·fold_l`.
  The model uses the worst case `2·fold_l` for every row.
  (Measured: F=16, L1 fold 8 < T 16 — pool1 output every 16 clocks at frame ends instead
  of every 32.)

## 3. Peak line-buffer demand of the consumer

During a burst of `W'` pixels at interval `2·fold_l` the consumer (service `fold_{l+1}`)
consumes `W'·a` pixels with `a = 2·fold_l / fold_{l+1}`. Starting from the fetch
threshold `W'+1` (+1 column in flight in the fetch/queue stage):

```
peak_D(W') = W' + 2 + ceil(W' · max(0, 1 − a))
cap_D(W')  = 2·W' − 1                           (write side of the 3-slot line buffer)
excess(W') = max(0, peak_D − cap_D)              words that must wait in the FIFO
depth      = 2 + excess(W'_min)                  (1 word in flight + 1 margin + excess)
```

`excess` decreases with W' (the slack `W'−2` grows linearly, the burst excess grows only
with `(1−a)·W'`), so the smallest image (W = 16 → W' = 8, 4, 2 for L2, L3, L4) is the
sizing case. For the no-pool boundary L4→L5 (conv1x1, hold register freed every
`fold_5 ≤ fold_4`) the FIFO never holds more than the word in flight: excess 0.

### Results

| F | boundary | fold prod → cons | a | W'min | peak_D / cap at W'min | peak_D / cap at W'max (MAX_W=128) | **depth** | expected max level (W=16 / W=128) |
|---|---|---|---|---|---|---|---|---|
| 16 | L1→L2 | 8 → 64 | 0.25 | 8 | 16 / 15 | 114 / 127 | **3** | 2 / 1 |
| 16 | L2→L3 | 64 → 256 | 0.5 | 4 | 8 / 7 | 50 / 63 | **3** | 2 / 1 |
| 16 | L3→L4 | 256 → 1024 | 0.5 | 2 | 5 / 3 | 26 / 31 | **4** | 3 / 1 |
| 16 | L4→L5 | 1024 → 384 (1x1) | – | – | – | – | **2** | 1 / 1 |
| 4 | L1→L2 | 4 → 16 | 0.5 | 8 | 14 / 15 | 98 / 127 | **2** | 1 / 1 |
| 4 | L2→L3 | 16 → 64 | 0.5 | 4 | 8 / 7 | 50 / 63 | **3** | 2 / 1 |
| 4 | L3→L4 | 64 → 256 | 0.5 | 2 | 5 / 3 | 26 / 31 | **4** | 3 / 1 |
| 4 | L4→L5 | 256 → 192 (1x1) | – | – | – | – | **2** | 1 / 1 |

All inter-layer FIFOs are tiny (2–4 words): the conv line buffers carry the bursts.
The model is an upper bound (it ignores the consumer's fetch running ahead into its
2-entry column queue and the pool's own output register, ~2–3 words of extra slack).

### Measured (cocotb smoke test `test_top_smoke`, nominal pacing 1 pixel / F clocks)

| run | L2 peak D (model) | L3 peak D | L4 peak D | FIFO max levels L1→L2, L2→L3, L3→L4, L4→L5 |
|---|---|---|---|---|
| F=16, 32x32 (W'=16,8,4) | 26 (30) | 10 (14) | 5 (8) | 1, 1, 1, 1 |
| F=4, 32x32 | 22 (26) | 10 (14) | 5 (8) | 1, 1, 1, 1 |
| F=16, 16x16 (W'=8,4,2) | 12 (16) | 5 (8) | 3 (5) | 1, 1, 1, 1 |
| F=4, 16x16 | 10 (14) | 5 (8) | 3 (5) | 1, 1, 1, 1 |
| F=16, 16x16 + zero-fill frame | 16 = cap+1 | 5 | 3 | **3 (full)**, 1, 1, 1 — expected back-pressure, see below |

IN_STALL_CNT = 0 in all nominal runs (the source was never throttled). Every measured
peak is below the model bound and no inter-layer FIFO exceeded level 1, i.e. the sizes are
conservative by the 2–3 words of un-modelled slack.

History: the first version of the generator used a burst interval of `2·T_l` (depth 2
everywhere). A trace of the F=16 32x32 run showed pool1 delivering one pixel every 16
clocks around every frame boundary (L1's last row computed at its fold rate), violating
the `2·T_l` assumption; the measured L2 peak (26) equalled the old bound with zero margin.
The model was changed to the `2·fold_l` worst case (bound 30), which adds one word at
L1→L2 for F=16 (depth 3).

### Zero fill and fast sources (not part of the sizing)

`sd_in_stage` zero-fills a broken frame at one pixel per clock, and an AXI source may send
faster than 1 pixel / F. Both exceed the throughput the pipeline is folded for; the
result is ordinary lossless back-pressure: line buffers reach `2W'`, FIFOs fill to their
depth, `s_axis_tready` drops (counted in IN_STALL_CNT). FIFO occupancy measured in such
runs is therefore expected to hit the depth.

## 4. Detection output FIFO (sd_det_fmt, OUT_DEPTH)

* Two horizontally adjacent cells can never both be detections (the right one needs
  `left < s_r`, the left one needs `s_r <= s_l`), likewise vertically/diagonally, so at
  most `ceil(Wg/2)` detections per grid row (`Wg = MAX_W/8 = 16` → 8) and
  `ceil(Wg/2)·ceil(Hg/2)` per frame.
* `sd_peak` emits the detections of grid row r−1 while row r arrives, i.e. at most
  `ceil(Wg/2)` beats (+1 footer at frame end) per grid-row time (8·W·F clocks).
* With `m_axis_tready = 1` the FIFO holds ≤ 1 beat. The depth is chosen to absorb one
  full grid row of detections plus a footer while TREADY is low without throttling the
  peak unit: `ceil(Wg/2)+1 = 9` → rounded up to a power of two, minimum 16 (contract):
  **OUT_DEPTH = 16**. Longer TREADY-low periods back-pressure the pipeline (lossless).

## 5. Frame-info FIFO (in_stage → det_fmt, 1 bit × 8)

One entry per frame, pushed when the last pixel of the frame leaves `sd_in_stage`, popped
when its footer is built. Frames in flight = frames whose last pixel passed the input stage
but whose footer has not been built. Latency last pixel → footer with free-flowing output:
each conv lags its input by one of its own rows (computes row r while row r+1 arrives) and
then needs one row time for its last row: L1 1 + L2 2 + L3 4 + L4 8 input rows ≈ 15 input
rows, plus the fixed pipeline latency of the five engines (MAC tree, requant, output FIFO,
some tens of clocks each) and the peak flush (~6 clocks/cell). For the smallest frame
(16x16, 16 rows) this is about one frame time, so

  frames in flight ≤ 1 + ceil(latency / frame_time) = **3** (W=H=16), 2 for larger frames.

Measured max `u_fi.level`: 3 (F=4, 16x16), 2 (F=16, 16x16), 1 (32x32). The frame-info
FIFO entry is pushed at the last pixel (not at SOF), which is why the count is that low.
Depth 8 leaves margin for TREADY-low periods: every
module downstream (line buffers, 16-entry conv output FIFOs, det FIFO) can hold several
frames' worth of data for tiny images (e.g. 16x16: L4 frame = 4 pixels). If the FIFO is
full, `sd_in_stage` holds the **last pixel** of the next frame (`s_axis_tready` low) until a
footer is built — lossless and deadlock free, because every frame already past the input
stage can drain without new input (convs compute the last row without the next frame,
`sd_peak` flushes on frame end).
