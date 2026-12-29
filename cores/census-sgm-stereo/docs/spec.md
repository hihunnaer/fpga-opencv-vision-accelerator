# sgm_top specification

## 1. Function

`sgm_top` computes a dense disparity map from a rectified gray stereo pair, one pixel pair per clock:

```text
gray  = (9798 R + 19235 G + 3735 B + 16384) >> 15            (done by the host; == cv2 RGB2GRAY)
cL,cR = census 5x5, edge replicate, bit = neighbour < centre, raster order skipping the centre,
        (dy,dx) = (-2,-2) is bit 23 (MSB)
C(p,d)   = popcount(cL(x,y) ^ cR(x-d,y))  in [0,24];   C = 24 when x < d
L_r(p,d) = C(p,d) + min(L_r(q,d), L_r(q,d-1)+P1, L_r(q,d+1)+P1, m_r(q)+P2) - m_r(q),  q = p - r
           m_r(q) = min_d L_r(q,d);  terms with d-1 < 0 or d+1 >= D are dropped
           restart L_r(p,d) = C(p,d) when q is outside the image:
           H (-1,0): x = 0;  TL (-1,-1): x = 0 or y = 0;  T (0,-1): y = 0;  TR (+1,-1): x = W-1 or y = 0
S(p,d) = sum over paths of L_r(p,d)        (PATHS = 4: H,TL,T,TR;  PATHS = 3: TL,T,TR)
disp   = argmin_d S(p,d), lowest d on ties  (== numpy.argmin)
optional 3x3 median, cv2.medianBlur(.,3) semantics (replicate border)  [MEDIAN_EN]
INVALIDATE_LEFT: x < D -> 0xFF (after the median)
```

The bit-exact reference is `golden/sgm_ref.py` (vectorized NumPy int64), cross-checked against an independent
Python-int loop (`golden/naive_ref.py`), against `cv2.cvtColor` (gray, 2,000,000 colours) and against
`cv2.medianBlur` (median).

## 2. Bit widths and bounds

| Quantity | Range | Width | Argument |
|---|---|---|---|
| C | 0..24 | 5 b | popcount of 24 bits |
| min(...) - m | 0..P2 | | every candidate is >= m (m is the minimum of L(q,.)); the m+P2 candidate caps it |
| L | 0..24+P2 <= 63 | 6 b | requires **P2 <= 39**; the P2 register clamps writes > 39 (sticky STATUS[5]) |
| S | 0..4 x 63 = 252 | 8 b | |
| internal step result | | 8 b | upper 2 bits are asserted zero (formal proof on D=4/8, simulation assertions at D=64) |

## 3. Interfaces

### AXI4-Stream video

| Port | Width | Meaning |
|---|---|---|
| `s_axis_tdata` | 16 | `[7:0]` = left gray, `[15:8]` = right gray |
| `s_axis_tuser` | 1 | SOF on the first pixel of a frame |
| `s_axis_tlast` | 1 | EOL on the last pixel of every row |
| `m_axis_tdata` | 8 | disparity `0..D-1`, `0xFF` = invalid |
| `m_axis_tuser` / `tlast` | 1 | identical framing: SOF on (0,0), EOL on x = W-1 |

Exactly one output pixel per input pixel, in raster order. `s_axis_tready` never depends on `s_axis_tvalid`;
`m_axis_tvalid` and the data stay stable while `m_axis_tready` is low.

### AXI4-Lite (32-bit data, byte addresses)

| Addr | Name | Access | Reset | Notes |
|---|---|---|---|---|
| 0x00 | VERSION | RO | 0x53474D01 | "SGM" v1 |
| 0x04 | CTRL | RW | 1 | [0] ENABLE (0: TREADY held low between frames) |
| 0x08 | STATUS | W1C | 0 | sticky: [0] early SOF, [1] short line, [2] long line, [3] data before SOF, [4] WIDTH/HEIGHT clamped, [5] P1/P2 clamped |
| 0x0C | WIDTH | RW | 640 | clamped to [MIN_W = 16, 1024] |
| 0x10 | HEIGHT | RW | 480 | clamped to [1, 2047] |
| 0x14 | P1 | RW | 4 | clamped to <= 63 |
| 0x18 | P2 | RW | 24 | clamped to <= 39 (6-bit L bound) |
| 0x1C | D | RO | D | synthesis parameter |
| 0x20 | MEDIAN_EN | RW | 0 | |
| 0x24 | INVALIDATE_LEFT | RW | 1 | |
| 0x28 | FRAMES | RO | 0 | output frames completed |
| 0x2C | CYCLES | RO | 0 | clock cycles from the first tick of the last frame to its last output |
| 0x30 | PATHS | RO | PATHS | synthesis parameter |

WIDTH, HEIGHT, P1, P2, MEDIAN_EN and INVALIDATE_LEFT are latched when a frame starts, so they can be written at any time.
WSTRB is ignored (full-word writes).

## 4. Timing model: the virtual raster

Every block advances on one global clock enable `ce`. Each `ce` tick is one raster position `(x, y)`:

* **RUN**: one tick per accepted input pixel.
* **FLUSH**: after the last pixel, `s_axis_tready` is low and the frame guard keeps generating ticks with pixel 0
  at positions beyond the frame. This drains 2 census lines + 1 median line + the pipeline, exactly
  `3W + 3 + LAT` ticks (LAT = 10 + ceil(log2 D / 2); 12 at D=16, 13 at D=64; v1.3 added one census register stage), until the last output (W-1, H-1)
  is pushed. Then the next SOF is accepted. Frames therefore never overlap inside the pipeline and one latched
  configuration is sufficient. Measured: `CYCLES = 191` for a 16x8 frame at D=16 (= 128 + 51 + 12).
* Ticks at `y >= H+3` are marked not-live: the last output only depends on ticks with `y <= H+2`, and dead ticks
  guarantee that stale flush entries can never look valid to the next frame (whose HEIGHT may be larger).

The census window centre lags the input by `2W + 2` ticks, the median centre by another `W + 1`. Edge replication
is done with muxes on the column shift register (horizontal) and on the line-buffer outputs (vertical); centres
W-2 and W-1 are produced while the input is already in columns 0 and 1 of the next row, without a bubble.

## 5. Row-buffer write-delay rule (diagonal paths)

TL/T/TR read the previous row's word `{m, L[D-1:0]}` (6D+6 bits, 390 b at D=64) from a W-deep simple-dual-port
memory built from 1024 x 18 b banks (22 DP16KD per path at D=64). For pixel `(x, y)` at the cost stage in tick `k`:

* the read of address `x + DX` is issued in tick `k-1`;
* the new word for `(x, y)` is written at the end of tick `k + L_w - 1`.

Constraint: **2 <= L_w <= MIN_W - 2**.

* `L_w >= 2` (TL hazard): in row y, TL reads address `a = x-1` in tick `yW + a`; row y overwrites `a` in tick
  `yW + a + L_w - 1`. The read must be strictly earlier, so `L_w >= 2`. `L_w = 1` would be a same-address
  read/write in one cycle (read-during-write behaviour of the EBR).
* `L_w <= W - 2` (TR): in row y+1, TR reads address `a = x+1` in tick `(y+1)W + a - 2`; row y wrote it in tick
  `yW + a + L_w - 1`. The write must be strictly earlier, so `L_w <= W - 2`. WIDTH is clamped to `>= MIN_W = 16`
  (flagged in STATUS[4]), so the rule holds for every legal width.

The implementation uses `L_w = 2` (combinational min tree before the write); `path_diag` refuses to elaborate if a
parameter change breaks the rule. The testbench shadow model (`tb/verilator/rowbuf_shadow.sv`, bound into every
`path_diag`) checks every consumed read: (1) the address was last written by row y-1, (2) the RAM returns exactly
that word, (3) no same-cycle read/write of one address. Result: 0 violations in all runs (see reports/sim).

## 6. Framing errors

| Error | Detection | Action |
|---|---|---|
| early SOF | TUSER inside a frame | the SOF pixel is held, the current frame is padded to W x H, the held pixel starts the next frame (no data lost) |
| short line | TLAST at x < W-1 | pad the frame, discard input until the next SOF |
| long line | no TLAST at x = W-1 | pad the frame, discard input until the next SOF |
| data before SOF | pixel without TUSER while idle | dropped |

The output of a padded frame is a well-formed W x H frame whose content after the error is undefined; the next frame
is bit-exact (verified on 10 injected cases incl. SOF+TLAST on the first pixel and two bad frames back to back,
see reports/sim/errors_d16.json).

Specified corner behaviour (found by the adversarial review, kept and documented rather than changed):

* **Config sampling for a held SOF.** Configuration registers are sampled on the *first tick* of a frame. For a
  normal frame that is the cycle the SOF beat is accepted; for an early-SOF frame it is the cycle the held pixel is
  replayed, after the padded frame has drained. A host that reprograms WIDTH/HEIGHT/P1/P2 between sending the
  early SOF beat and that replay gets the new values for the held frame. Hosts should only reprogram after the
  previous frame's last output (FRAMES increments) - which is also the only safe point for a normal frame.
* A held SOF pixel is replayed even if CTRL.ENABLE was cleared meanwhile (ENABLE only gates TREADY).
* A TLAST on the held SOF pixel itself (a 1-pixel line) is not flagged; WIDTH >= 16 makes such a line always short,
  and the following beats are reported as the next error.
* D must be a power of two (heap-ordered argmin tree; the lowest-index tie rule relies on it). This is a
  documented parameter restriction, not checked at elaboration.

## 7. Parameters

| Parameter | Default | Notes |
|---|---|---|
| D | 64 | power of 2, 4..128 |
| PATHS | 4 | 3 removes the horizontal loop (Fmax ablation) |
| AW | 10 | row-buffer depth 2^AW = maximum WIDTH |
| MIN_W | 16 | minimum WIDTH; bounds the write delay |
| WTA_REG_EVERY | 2 | WTA argmin tree register every 2 levels |
| DIAG_MIN_REG_EVERY | 0 | min tree before the row-buffer write (0 = combinational, L_w = 2) |

## 8. Stretch options (synthesis parameters, all off by default)

| Parameter | Effect |
|---|---|
| `II = 2` | One tick every other clock. The off cycle after each tick precomputes everything that does not depend on `m`: in the horizontal path `uc = min(L(d), L(d-1)+P1, L(d+1)+P1) + C` and `cp2 = C + P2` (C of the next tick is already stable), plus the last levels of the min tree into `m`; in the diagonal paths `u = min(Lq(d), mq+P2, Lq(d+-1)+P1)` straight from the EBR word. The tick cycle is then `L' = min(uc - m, cp2)` (H) or `C + u - mq` (diagonal), the restart mux and two min-tree levels. The median network's second stage is split in two (+1 tick latency). Throughput is 0.5 pixel/clock; the golden model is unchanged. Use with `DIAG_MIN_REG_EVERY = 2` and `WTA_REG_EVERY = 1`. |
| `CENSUS_R = 3` | 7x7 census (48-bit codes, module `census_win`), cost `C = popcount >> 1` (0..24) so all widths stay; the frame drain keeps ticks live up to row `H + CENSUS_R`. Golden: `sgm(..., census_radius=3)`. |
| `D = 128` | Supported up to 128 (power of two). Verified by `run_rtl.py bigd`; D = 128 with PATHS = 4 does not fit an LFE5U-85F (99 % of the logic slices). |
| `LRU = 1` | Left-right consistency check and uniqueness ratio (module `post_wta`). |
| `SUBPIX = 1` | Q4 parabola sub-pixel output; `m_axis_tdata` becomes 16 bits = disparity x 16, `0xFFFF` = invalid. The 3x3 median (if enabled) runs on the Q4 values. |

Golden semantics (`golden/sgm_ref.py`, cross-checked against `golden/naive_ref.py` on 30 random frames):

```text
dR(xr)   = argmin_{d : xr + d < W} S(xr + d, d)            right view by diagonal search, lowest d on ties
LR bad   = (x - dL < 0) or |dL - dR(x - dL)| > LR_THR       dL = raw WTA result
uniq bad = exists d with |d - dL| > 1 and S[d] * (100 - U) < S[dL] * 100      (OpenCV StereoSGBM rule)
Q4       = 16 dL + floor((32 (a - b) + den) / (2 den)),  den = 2 (a + b - 2c),  a, c, b = S[dL-1], S[dL], S[dL+1]
           (offset 0 when dL is 0 or D-1 or den = 0; |offset| <= 8 because c is the minimum)
output   = median(raw or Q4) if MEDIAN_EN else (raw or Q4);  invalid if LR/uniq bad (mask from the raw WTA,
           applied after the median);  then INVALIDATE_LEFT
```

Streaming right view: `post_wta` keeps an accumulator `acc[k]` (k = 0..D-1) for right pixel `xr = x - k`. Every
tick the array shifts and entry k takes the candidate `(S(x,k), k)` only if `k <= x`, so entries that belong to the
previous row finish without new candidates; `acc[D-1]` is final. A D-deep register chain of final values serves the
left pixel that is `D - WTA_LAT` ticks old, so the LR decision has a fixed latency `K = D - WTA_LAT + 1` after the
WTA. The decision travels to the output as a flag through the median line buffer (one extra bit next to the
row-1 slot), so MEDIAN_EN does not change the alignment.

Additional registers (LRU builds; read 0 otherwise):

| Addr | Name | Access | Reset | Notes |
|---|---|---|---|---|
| 0x34 | LR_CTRL | RW | 0x2 | [0] LR check enable, [3:1] LR_THR |
| 0x38 | UNIQ | RW | 0 | uniqueness ratio in percent, 0 = off, clamped to <= 99 |
| 0x3C | FEATURES | RO | | [0] LRU, [1] SUBPIX |

## 9. Rectification front end (v2.0, `stereo_top`)

`stereo_top` = `rect_core` (raw pair -> rectified pair) followed by the unchanged `sgm_top`. The streams keep the
conventions of section 3; `s_axis` now carries the **unrectified** pair. `RECT_ONLY = 1` leaves the SGM engine out and
puts the rectified pair (`{right, left}`, 16 bit) on `m_axis`.

**Function.** `rect(x, y) = cv2.remap(raw, map, INTER_LINEAR, BORDER_CONSTANT, 0)` with a fixed-point map
(CV_16SC2 + CV_16UC1), exactly:

```text
node offsets N[gy][gx] = (dx, dy)   signed 16 bit, 1/32 px, one per 2^G x 2^G cell corner (default 16 x 16)
V(gx) = 2^G N[gy][gx] + fy (N[gy+1][gx] - N[gy][gx])          gy = y >> G, fy = y mod 2^G
o     = (2^G V(gx) + fx (V(gx+1) - V(gx)) + 2^(2G-1)) >> 2G   arithmetic shift, gx = x >> G, fx = x mod 2^G
s     = 32 (x, y) + o;   (sx, sy) = s >> 5;   (a, b) = s mod 32
rect  = ((32-a)(32-b) p00 + a (32-b) p01 + (32-a) b p10 + a b p11 + 512) >> 10
p_ij  = raw[sy+i][sx+j], or 0 if outside the image or outside the line window
```

OpenCV's weights are `32 (32-a)(32-b)` etc. with sum 2^15 and rounding 2^14, i.e. the same value; its (0,0) table
entry (32767 + 1 because of the int16 limit) rounds to the same pixel.

**Line window.** The circular buffer keeps `N = 2^LOGN = 32` rows per camera. For output row y only source rows
`y-U .. y-U+N-1` are available; `U` (register ROWS_UP) = max over the frame and both cameras of `y - (source row)`.
With `Dn` = max of `(source row) - y` (lower bilinear neighbour included), a map is exact if `U + Dn + 1 <= N` and
`U <= N - 3` (the ROWS_UP clamp).
A needed in-image row outside the window reads 0 and sets STATUS[5]; it never blocks the stream.

**Node limit.** A frame needs `(((W-1) >> G) + 2) * (((H-1) >> G) + 2)` nodes per camera and the memory holds
`2^NA = 2048`. With 16 x 16 cells that covers 640x480 (1,271), 741x500 (1,584) and 1024x480 (2,015), but not 1024x768
(3,185): build with `NA = 12` or `G = 5` for that. A frame that needs more raises STATUS[6]; its picture is invalid.

**Registers** (`0x100` + offset; `sgm_top` registers stay at `0x000`):

| Offset | Name | Access | Notes |
|---|---|---|---|
| 0x00 | VERSION | RO | 0x52454301 |
| 0x04 | CTRL | RW | [0] ENABLE (reset 1). 0: the current frame finishes, then nothing is consumed; up to 2 beats wait in the input FIFO |
| 0x08 | STATUS | W1C | [0] early SOF, [1] short row, [2] long row, [3] data before SOF, [4] value clamped, [5] line-window miss, [6] too many map nodes |
| 0x0C / 0x10 | WIDTH / HEIGHT | RW | clamped to 16..1024 / 1..2047; must equal the `sgm_top` values |
| 0x14 | ROWS_UP | RW | U, clamped to N-3 |
| 0x18 | GEOMETRY | RO | {NA, LOGN, G} |
| 0x1C | MAP_ADDR | RW | [15] camera (1 = right), node index `gy * NX + gx`, `NX = ((W-1) >> G) + 2` |
| 0x20 | MAP_DATA | WO | {dy, dx}; MAP_ADDR auto-increments |
| 0x24 | FRAMES | RO | |

**When registers may change.** The node map is read during the whole frame, and WIDTH / HEIGHT / ROWS_UP are sampled
when a frame *starts* (up to `Dn + 1` rows after its SOF was accepted if the previous frame is still draining). So
change all of them only while no frame is in flight (FRAMES at 0x24 has caught up). `sgm_top` latches P1, P2, MEDIAN_EN, ... at *its* SOF, which now comes about `Dn + 1` rows after
the raw SOF: write them only after the previous frame has left the SGM engine (FRAMES at 0x28), otherwise the
previous frame may already use them (docs/bug_log.md #30).

**Framing errors.** Every accepted SOF yields exactly W x H output pixels: a short row and the rest of a frame cut
by an early SOF are filled with 0, surplus beats of a long row are dropped, data before SOF is dropped. The next
frame is bit-exact.

**Timing.** One pixel per clock if `U + Dn + 2 <= N`. With `U + Dn + 1 = N` the result is still exact, but reader and
writer take turns and the frame takes almost twice as long (200x200: 80,584 instead of 44,000 clocks). Output row y starts when row `y + Dn` has been written; a frame takes
`W (H + Dn + 1) + 2H` clocks (measured on Motorcycle: 383,358; formula 383,356).
