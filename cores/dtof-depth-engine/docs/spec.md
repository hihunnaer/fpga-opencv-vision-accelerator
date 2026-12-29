# dToF Photon-to-Depth Engine — Specification (the integer contract)

This document is normative. `golden/dtof_ref.py` implements exactly what is written here, and
the RTL must match it bit for bit. Anything not fixed here is a micro-architecture choice that
must not change any output bit.

## 1. Parameters (synthesis time)

| Name       | Default | Meaning |
|------------|---------|---------|
| `LOG2B_P`  | 10      | log2 of the physical bank depth. `B_P = 1 << LOG2B_P` (16 .. 1024). Formal uses 4. |
| `TDC_W`    | 10      | TDC code width (fixed). |
| `FOURIER_P` | 0      | 1: the optional compressive Fourier-domain mode (§4.F, stretch 2) is built in: CTRL.bit1 selects it per frame. 0 (default): no Fourier unit, CTRL.bit1 is not implemented (reads 0, writes ignored), PARAMS.bit17 = 0. The FOURIER_P = 0 build is proven sequentially equivalent to the engine before stretch 2 (v1.1; `formal/run_equiv_nofourier.py`) at LOG2B_P = 4 with COATES_P = 1 and with COATES_P = 0 only; LOG2B_P = 10 is not proven (memory mapping of the 1024-bin banks is not attempted) and is covered by the bit-exact simulation of the default build. |
| `BPC_P`    | 1       | Bins per clock of the post-pixel histogram scan + matched filter + argmax (stretch 3, §5.T): 1 (default) or 4. Every output bit is the same for both values (the golden has no BPC parameter); only timing changes: the scan-bound pixel period is B + 3 clk at 1 bin/clk and B/4 + 2 clk at 4 bins/clk (measured, reports/pixel_period.md). BPC_P = 4 requires COATES_P = 0 and FOURIER_P = 0 (elaboration stops otherwise). Photon accumulation stays 1 photon/clk. |
| `TOP2_P`   | 0       | 1: the optional top-2 peak search (§4.T, stretch 3) is built in: CTRL.bit2 selects it per frame. 0 (default): CTRL.bit2 is not implemented (reads 0, writes ignored), PARAMS.bit19 = 0. Requires FOURIER_P = 0. The BPC_P = 1 / TOP2_P = 0 build is proven sequentially equivalent to the engine before stretch 3 (v1.2; `formal/run_equiv_notop2.py`) at LOG2B_P = 4 with COATES_P = 1 and 0 (FOURIER_P = 0). |
| `COATES_P` | 1       | 1: the optional Coates pile-up correction (§4.2a) is built in; 0: it is left out together with the CTRL / SHOTS registers (0x30 / 0x34 are then unmapped: read 0, writes ignored; PARAMS.bit16 = 0). The COATES_P = 0 build is proven sequentially equivalent to the engine before the Coates stretch (`formal/run_equiv_nocoates.py`). The stream formal proofs (PROTO, FRAMING unbounded, covers) run at both values. |

## 2. Runtime registers (AXI4-Lite, 32-bit, byte addresses)

All "config" registers are **shadowed**: a write lands in the *staging* copy (and is what a read
returns); the *active* copy is loaded from staging when the first beat of a pixel carrying SOF is
**accepted** (see §4). That SOF beat itself is already processed with the new values.
Before the first SOF after reset, the active copy holds the reset values.

| Addr | Name        | Bits used | Reset | Effective value |
|------|-------------|-----------|-------|-----------------|
| 0x00 | ID          | RO        | 0x64544F46 ("dTOF") | |
| 0x04 | VERSION     | RO        | 0x0001_0000 | |
| 0x08 | W           | [11:0]    | 32    | `W_eff = max(W,1)` |
| 0x0C | H           | [11:0]    | 24    | `H_eff = max(H,1)` |
| 0x10 | LOG2B       | [3:0]     | LOG2B_P | `L = clamp(LOG2B, 4, LOG2B_P)`; `B = 1 << L` |
| 0x14 | TAPS        | {h3[31:24], h2[23:16], h1[15:8], h0[7:0]} | {3,35,155,255} | u8 each |
| 0x18 | T_DET       | [31:0]    | 2000  | u32 |
| 0x1C | MM_PER_BIN  | [15:0]    | 9600 (37.5 mm, Q8.8) | u16 |
| 0x20 | OFFSET_MM   | [15:0]    | 19    | s16 |
| 0x24 | CONF_SHIFT  | [4:0]     | 8     | u5 |
| 0x28 | DBG_PIXEL   | [23:0]    | 0     | u24 raster index inside the frame |
| 0x2C | PARAMS      | RO        | {12'd0, TOP2_P[19], (BPC_P == 4)[18], FOURIER_P[17], COATES_P[16], 8'd TDC_W, 8'd LOG2B_P} | |
| 0x30 | CTRL        | [2:0]     | 0     | bit0 `COATES_EN`: Coates pile-up correction of the pixel histogram (§4.2a), implemented only when COATES_P = 1; bit1 `FOURIER_EN`: compressive Fourier-domain depth (§4.F), implemented only when FOURIER_P = 1; bit2 `TOP2_EN`: top-2 peaks, a second depth word per pixel (§4.T), implemented only when TOP2_P = 1; bits 31:3 reserved (read 0). A bit that is not implemented reads 0 and its write is ignored; the whole register is unmapped when COATES_P = FOURIER_P = TOP2_P = 0 |
| 0x34 | SHOTS       | [15:0]    | 1000  | `N` = laser shots per pixel (u16) used by the Coates correction; ignored while COATES_EN = 0. Unmapped (reads 0, writes ignored) when COATES_P = 0 |
| 0x40 | CNT_FRAMES  | RO        | 0     | SOF pixels accepted (SOF on the first beat of a pixel; SOF on other beats is ignored, §3.1) |
| 0x44 | CNT_PHOTONS | RO        | 0     | beats accepted with has_photon=1 |
| 0x48 | CNT_SAT     | RO        | 0     | increments that hit a counter already at 65535 |
| 0x4C | CNT_STALL   | RO        | 0     | cycles with s_axis_evt TVALID=1 and TREADY=0 |
| 0x50 | ERR_FLAGS   | RO (sticky) | 0   | bit0 short frame: SOF accepted while 0 < pixels_in_frame < W_eff*H_eff; bit1 overrun: a pixel completed with pixels_in_frame already == W_eff*H_eff; bit2 SOF seen on a non-first beat of a pixel (ignored) |
| 0x54 | CNT_CLR     | WO        |       | writing bit0=1 (byte lane 0 enabled) clears 0x40..0x50 and 0x58 |
| 0x58 | CNT_PIXELS  | RO        | 0     | pixels emitted = primary depth words (the top-2 second word, §3.2, is not counted) |

WSTRB: each enabled byte lane updates the corresponding byte of the staging register (disabled
lanes keep their old value); CNT_CLR acts only when lane 0 is enabled and bit0 = 1.
CTRL and SHOTS are config registers (shadowed like the others; added with the Coates stretch, reset
values chosen so that the default behaviour is bit-identical to the engine without them). CTRL.bit1 was
added with the Fourier stretch (same rule: reset value 0 = histogram mode), CTRL.bit2 with stretch 3 (reset
value 0 = one depth word per pixel).
Counters are 32-bit wrapping. Unmapped reads return 0; unmapped writes are ignored; all responses OKAY.
AW and W may arrive in either order or together; a write is performed when both have been received.
Registers are word-addressed: only address bits [7:2] are decoded (bits [1:0] are ignored, so an unaligned access such as 0x09 targets the word at 0x08).

Host policy (not hardware): software sets `T_DET` per operating point. The regression harness uses
`T_DET = max(ceil(K_DET * sqrt(bg_bin * sum(h^2))), 2*h0)` with K_DET from `sim/params.yaml`, where
`bg_bin` is the expected background photon count per bin; the `2*h0` floor keeps a lone photon
(y0 = h0) from being declared valid at very low counts; see `sim/photons.py`.

## 3. Streams (AXI4-Stream video conventions)

### 3.1 `s_axis_evt` (input, 16 bit)
`TDATA = {has_photon[15], reserved[14:10], tdc[9:0]}`; reserved bits are ignored.
`TUSER[0] = SOF` — meaningful only on the **first beat of a pixel** (otherwise ignored and
ERR_FLAGS.bit2 is set). `TLAST` = last beat of a pixel's integration window. A pixel is the
sequence of beats up to and including a TLAST beat. A beat with has_photon=0 contributes nothing to
the histogram (it may carry SOF and/or TLAST). An empty pixel is one beat {has_photon=0, TLAST=1}.

### 3.2 `m_axis_depth` (output, 32 bit)
`TDATA = {valid[31], 7'b0, conf[23:16], depth_mm[15:0]}`, one beat per input pixel, same order.
`TUSER[0] = 1` on the depth word of a pixel whose first input beat carried SOF.
`TLAST = 1` when that pixel's column index == W_eff-1 (EOL). Column index: reset to 0 by a
pixel whose first beat carries SOF; otherwise previous column + 1, wrapping W_eff-1 → 0.
Column counting before the first SOF starts at 0 after reset. W_eff is the value active for the pixel.

In Fourier mode (CTRL.bit1 = 1 in the pixel's frame, FOURIER_P = 1) `{valid, conf, depth_mm}` of the
word come from the compressive decode (§4.F); TUSER and TLAST are unchanged.

**Top-2 (TOP2_P = 1 and CTRL.bit2 = 1 in the pixel's frame, §4.T):** each pixel emits two beats, in order:
the *primary* word above (unchanged; bit 30 = 0), then the *second* word
`TDATA = {valid2[31], 1'b1[30], found2[29], 5'b0, conf2[23:16], depth2[15:0]}` (bit 30 = 1 marks it).
TUSER is set only on the primary word (of a SOF pixel), never on a second word. TLAST is set on the
*last beat of the pixel* when the pixel ends a line: on the second word, and the primary word of a top-2
pixel never carries TLAST. A line of W_eff top-2 pixels is therefore 2 W_eff beats, TLAST on the last.
Pixels of frames with CTRL.bit2 = 0 (and every pixel when TOP2_P = 0) emit the primary word only, exactly
as above. Consumers that do not enable top-2 see the stream of the default engine.

### 3.3 `m_axis_hist` (debug output, 16 bit)
For every pixel whose raster index inside its frame equals DBG_PIXEL, the B histogram bins
(bin 0 first) are emitted, `TDATA = count[15:0]`, `TLAST` on bin B-1. The bins are the histogram
fed to the matched filter: `Hc` (§4.2), or the Coates-corrected `C` (§4.2a) when COATES_EN = 1 for
that pixel's frame. The Fourier mode does not change this stream (the histogram is still built).
Raster index = number of
pixels since the last SOF pixel (the SOF pixel has index 0), not wrapped; before the first SOF it
counts from 0 after reset. If m_axis_hist stalls, the scan of that pixel stalls (no data loss).

## 4. Per-pixel integer pipeline (normative)

All arithmetic below is on unbounded integers unless a width is stated; widths are proven sufficient
in §6. `L`, `B`, `h0..h3`, `T_DET`, `MM`, `OFF`, `CS` are the active values for the pixel's frame.

1. **Binning:** `bin(tdc) = tdc >> (10 - L)`.
2. **Histogram:** `Hc[b] = min(#{photons with bin == b}, 65535)` for b in 0..B-1 (16-bit saturating
   counters; saturation of a monotone counter equals min()). Photon count
   `PC = min(#photons, 2^20 - 1)` (20-bit saturating).
2a. **Coates pile-up correction (only when COATES_EN = 1 in the pixel's frame; `N` = SHOTS[15:0]).**
   With COATES_EN = 0 this step is skipped and `Hc` is used unchanged (bit-identical to the engine
   without the correction). Otherwise `Hc` is replaced by `C` in steps 3 and §3.3 (PC and step 4 keep
   the raw photon count):
   * `D[0] = N`, `D[i+1] = max(D[i] - Hc[i], 0)` for i = 0..B-1 (shots still "alive" before bin i; u16).
   * `lam[i] = LNQ(D[i]) - LNQ(D[i+1])` (u20, Q4.16; always >= 0 because D is non-increasing and LNQ
     is monotone). `lam[i]` is the integer form of the Coates estimate `-ln(1 - Hc[i]/D[i])`
     = `ln D[i] - ln(D[i] - Hc[i])`; the sum telescopes exactly to `LNQ(N) - LNQ(D[B])`.
   * `C[i] = min((N * lam[i] + 2^15) >> 16, 65535)` (round half up, u16 saturating).
   * `LNQ(x)` for x in 0..65535 (u20, an approximation of `ln(2x) * 2^16`): `LNQ(0) = 0`; for x >= 1,
     `e = floor(log2 x)`, `f = (x << (15 - e)) & 0x7FFF`, `k = f >> 7`, `r = f & 0x7F`,
     `LNQ(x) = E[e] + T[k] + ((DT[k] * r + 64) >> 7)` with the tables
     `T[k] = round(ln(1 + k/256) * 2^16)` (k = 0..256), `DT[k] = T[k+1] - T[k]` (k = 0..255, <= 256),
     `E[e] = round((e + 1) * ln 2 * 2^16)` (e = 0..15), `round` = Python `round()` of the IEEE double.
     The tables are generated only by `golden/coates_lut.py`, which the golden imports and which writes
     the committed RTL ROM `rtl/coates_ln_rom.sv` (`make lint` fails if the file is stale).
     Accuracy (exhaustive, reports/golden_selftest.md): |LNQ(x) - ln(2x) 2^16| <= 1.51 LSB.
   * Corner rules: `D[i] - Hc[i] = 0` (every remaining shot detected) gives
     `lam = LNQ(D) - LNQ(0) ~ ln(2D)` (the float yardstick uses ln(D+1); equal for D = 1) instead of
     +infinity; more photons than N (D would go negative) saturates D at 0, after which `lam = 0`;
     `N = 0` gives `C = 0`; empty bins give exactly `C = 0`.
3. **Matched filter** with zero padding (`Hc[j] = 0` for j < 0 or j >= B):
   `y[i] = h0*Hc[i] + h1*(Hc[i-1]+Hc[i+1]) + h2*(Hc[i-2]+Hc[i+2]) + h3*(Hc[i-3]+Hc[i+3])`.
   Max: 65535 * 7 * 255 = 116,980,725 < 2^27 → 27-bit unsigned.
4. **Background:** `bg = (PC >> L) * (h0 + 2*(h1+h2+h3))` (≤ 65535*1785 < 2^27).
5. **Argmax (first maximum):** `y_max = -1`; for i = 0..B-1: if `y[i] > y_max` (strict) then
   `y_max = y[i]`, `k = i`. Then `y0 = y[k]`, `ym1 = y[k-1]` (0 if k == 0), `yp1 = y[k+1]` (0 if k == B-1).
   Because y ≥ 0 an empty histogram yields k = 0, y0 = 0.
6. **Detect:** `diff = y0 - bg` (signed); `valid = (diff > T_DET)` (T_DET unsigned 32-bit, so diff ≤ 0 is never valid).
7. **Sub-bin fraction:** `num = 256*(ym1 - yp1)`, `den = 2*(ym1 - 2*y0 + yp1)`.
   If `den == 0`: `frac = 0`. Else `q = min(|num| div |den|, 128)` (integer floor of magnitudes)
   and `frac = -q` if `(num < 0) != (den < 0)` and `num != 0`, else `q`.
   (= truncation toward zero, then clamp to [-128, 128].)
8. **Depth:** `P = (k*256 + frac) * MM` (signed; |P| < 2^34, RTL holds it in ≥ 36-bit signed),
   `S = P >> 16` (arithmetic shift = floor), `D = S + OFF`, `depth_mm = clamp(D, 0, 65535)`.
   With MM=9600, OFF=19: depth = (k + frac/256) * 37.5 mm + 19 mm (19 mm ≈ half a bin, undoing the
   −0.5 bin bias of floor() quantization in the TDC).
9. **Confidence:** `conf = 0` if `diff <= 0`, else `min(diff >> CS, 255)`.
10. Output `{valid, 7'b0, conf, depth_mm}`; depth and conf are output even when valid = 0.

### 4.T Top-2 peaks (TOP2_P = 1 and CTRL.bit2 = 1 in the pixel's frame; stretch 3, added after the gate freeze)

Multi-return scenes (glass, foliage, edges) put two surfaces in one pixel. The second word reports the
best *other* peak of the same matched-filter output y (step 3, zero padded), separated from the primary
peak k (step 5) by a guard distance:

1. **Local peaks (non-maximum suppression):** with `y[-1] = y[B] = 0`, bin j is a local peak iff
   `y[j] > y[j-1]` and `y[j] >= y[j+1]` (on a plateau only its first bin; a monotone flank of the primary
   peak is never a local peak).
2. **Guard:** `G = 4` bins (fixed). Candidates `A = {j : j is a local peak and |j - k| >= 4}` (so bins
   k-3 .. k+3 are excluded; a second peak exactly 4 bins away is allowed).
3. **k2** = the first maximum of y over A (smallest j among the maxima: `y_max = -1; for j in A in
   increasing order: if y[j] > y_max then y_max = y[j], k2 = j`). `found2 = 1` iff A is not empty.
   y[j] > y[j-1] >= 0 makes every candidate >= 1, so `found2 = 0` exactly when no other local peak exists.
   A second peak may equal the primary in height (k is the first of equal maxima, k2 a later one).
4. **Fine values:** `y02 = y[k2]`, `ym12 = y[k2-1]`, `yp12 = y[k2+1]` (with the padding above), then steps
   4.6-4.9 unchanged with (k2, y02, ym12, yp12) and the pixel's own bg / T_DET / MM / OFF / CS:
   `diff2 = y02 - bg`, `valid2 = (diff2 > T_DET)`, frac2 from step 7, `depth2` from step 8, `conf2` from
   step 9.
5. **Word:** if `found2 = 1`: `{valid2, 1, 1, 5'b0, conf2, depth2}`; if `found2 = 0`: `{0, 1, 0, 5'b0, 8'd0,
   16'd0}` (= 0x4000_0000).

The primary word is bit-identical with and without top-2 (k, frac, depth, conf, valid unchanged). The
Coates correction (CTRL.bit0) acts before step 3, so with both bits set the second peak is searched on
the corrected histogram's y. Golden: `golden/dtof_ref.py` `top2()`.

### 4.F Compressive Fourier-domain mode (FOURIER_P = 1 and CTRL.bit1 = 1 in the pixel's frame)

Stretch 2, added after the gate freeze. Instead of the B-bin histogram, K = 8 complex Fourier
coefficients of the pixel's photon arrival times are accumulated on the fly (Gutierrez-Barragan et al.,
compressive single-photon 3D cameras), and the depth is decoded from them. The histogram path still runs
(it feeds m_axis_hist and is the result for every pixel with FOURIER_EN = 0); in Fourier mode only the
`{valid, conf, depth_mm}` fields of the depth word are replaced.

1. **Tables.** Accumulation table `TRIG[i] = round(1023 * cos(2*pi*i/1024))` (s11) and decoder table
   `TRIG_D[i] = round(32767 * cos(2*pi*i/1024))` (s16), i = 0..1023 (`round` = Python `round()` of the
   IEEE double). The sine of phase i is `TABLE[(i - 256) mod 1024]`. Both are generated only by
   `golden/fourier_lut.py`, which the golden imports and which writes the committed RTL ROMs
   `rtl/fourier_rom.sv` / `rtl/fourier_drom.sv` (`make lint` fails if a file is stale). Error
   (exhaustive, reports/golden_selftest.md): <= 0.5 LSB per entry. The decoder needs the finer table:
   the 3-point fraction of step 7 reads the curvature of R over one bin (~0.2 % of R at L = 10), and the
   rounding pattern of an 11-bit table in R moves the fraction by up to ~0.35 bin, 0.011 bin with s16
   (measured in reports/golden_selftest.md §5: integer vs float compressive position, L = 10, 400 clean
   Gaussian peaks, sigma 1 bin, centres uniform in bins 5..B-5, 20-2000 photons, no background; not a
   bound for other conditions); the per-pixel state only needs the 11-bit table.
2. **Phase of a photon.** `p = bin << (10 - L)` (= tdc with its 10 - L low bits cleared; the same
   bin as step 4.1), a 10-bit phase of the 1024-phase window.
3. **Accumulation** (one photon per clock, no back-pressure inside a pixel): for k = 1..8,
   `C_k = sum over the pixel's photons of TRIG[(k*p) mod 1024]`,
   `S_k = sum of TRIG[(k*p - 256) mod 1024]`; `NPH` = number of photons of the pixel.
   The RTL accumulators are s24 and wrap; for `NPH <= 8192` no wrap is possible
   (8192 * 1023 < 2^23), so C_k / S_k are the exact sums. **Overflow rule:** if `NPH > 8192` the output is
   `word = 0` (valid = 0, conf = 0, depth_mm = 0) whatever the coefficients. (First-photon operation
   gives NPH <= shots, so the envelope is <= 8192 shots per pixel.)
4. **Band-limited correlation.** For every bin t in 0..B-1:
   `R(t) = sum_{k=1..8} C_k * TRIG_D[(k*(t << (10-L))) mod 1024] + S_k * TRIG_D[(k*(t << (10-L)) - 256) mod 1024]`
   (s43: |R| < 16 * 2^23 * 32767 < 2^42). For a single photon at bin b,
   `R(t) ~ 1023 * 32767 * sum_k cos(2*pi*k*(b - t)/B)`: the photon train correlated with a band-limited
   (Dirichlet) kernel; a uniform background contributes zero mean.
5. **Coarse-to-fine argmax.** `G = max(B >> 5, 1)` (= B / (4K)). Coarse: `c` = the first maximum of R
   over the candidates t = 0, G, 2G, .., B - G (in that order; strict `>`). Refinement: for
   s = G/2, G/4, .., 1: `c` = the first maximum of R over the ordered list
   `[c, (c - s) mod B, (c + s) mod B]` (strict `>`). (B / G + 2 log2 G evaluations: 42 at L = 10.)
6. **Peak values (circular).** `y0 = R(c)`, `ym1 = R((c - 1) mod B)`, `yp1 = R((c + 1) mod B)`.
7. **Sub-bin fraction:** exactly step 4.7 applied to (ym1, y0, yp1) (`num` s52, `den` s46 here).
8. **Depth:** exactly step 4.8 with `k = c` (`P = (c*256 + frac) * MM`, `S = P >> 16`, `D = S + OFF`,
   `depth_mm = clamp(D, 0, 65535)`); the window is circular in this mode, so a peak at bin 0 can
   give a fraction < 0 (clamped like any D < 0) and an echo at bin B - 1 can alias towards bin 0.
9. **Detect / confidence** on `Y = y0 >> 15` (arithmetic shift = floor; s28; Y is R in units of
   1023 x 32767 / 2^15 ~ 1023 per photon and harmonic, so that T_DET (u32) can express the thresholds):
   `valid = (Y > T_DET)` (Y signed, T_DET u32; Y <= 0 is never valid), `conf = 0` if `Y <= 0`, else
   `min(Y >> CS, 255)`. There is no background term: a uniform background has zero mean in R. T_DET and
   CONF_SHIFT are the same registers as in histogram mode; the host writes values in Y units for Fourier
   frames (host policy below).
10. Output `{valid, 7'b0, conf, depth_mm}` (or 0 under the overflow rule of step 3).

`COATES_EN` and `FOURIER_EN` are independent: with both set the Fourier result is output (from the raw
photons; the Coates correction acts on the histogram only, i.e. on m_axis_hist).

Host policy (not hardware, used by the regression data `scripts/gen_fourier_cases.py`): for a Fourier
frame `T_DET = max(ceil(K_DET * 1023 * sqrt(8 * n_b / 2)), 2 * 8 * 1023)` (in Y units) with
`n_b = shots * lambda_b` (pile-up-free expected background photons per pixel), the floor being two
coincident photons;
`CONF_SHIFT = clamp(CS_hist + 5, 0, 31)`. (The Y noise of n uniform photons has std about
`1023 * sqrt(K n / 2)`; a single photon gives Y ~ 8 * 1023 ~ 2^13 instead of h0 ~ 2^8.)

## 5. Histogram unit micro-architecture and RMW forwarding hazard table

Two banks of `B_P x 16` bit, each **strictly one read port + one write port** (simple dual-port,
synchronous read, registered address). One bank is *active* (accumulating the current pixel),
the other *idle* (being scanned and cleared). Each bank's single read address and single write
address are role-muxed by the bank-select bit. Never code two read ports on a bank (it does not
infer block RAM; probe: 50,728 LUT4 on UP5K).

Active-bank RMW pipeline (1 photon/clk):

| Stage | Cycle | Action |
|-------|-------|--------|
| S0 | c   | photon accepted; read address = bin presented to the active bank |
| S1 | c+1 | RAM read data valid |
| S2 | c+2 | read data registered; `new = sat16(base + 1)`; write (bin, new) presented; committed at edge c+2→c+3 |

`base` selection (the forwarding network), for the photon X in S2 at cycle c+2 with bin b and bank k:

| Hazard | Condition | Why RAM data is stale | Resolution |
|--------|-----------|------------------------|------------|
| H1 distance-1 | photon in S2 at c+1 had same bank and bin | its write committed at edge c+1→c+2, after X's read sampled at edge c→c+1 | `base = W1.value` (newest wins) |
| H2 distance-2 | photon in S2 at c had same bank and bin (and H1 false) | its write commits at the same edge c→c+1 at which X's read is sampled (read-during-write: old/undefined) | `base = W2.value` |
| H3 distance ≥3 | — | write committed before X's read was sampled | `base = RAM data` |
| H4 bank swap | W1/W2 belong to the other bank (in-flight photons of the previous pixel) | different bank | bank id is part of the compare; no forwarding |
| H5 scan vs drain | idle-bank scan would start while previous pixel's photons still in S1/S2 | scan would read pre-increment values | scan of the old bank starts only after S1 and S2 hold no photon of that bank |
| H6 clear vs scan | clear-on-write of bin i in the same cycle as the read of bin i | read-during-write same address | the clear write of bin i is issued ≥ 1 cycle after bin i's read was sampled |
| H7 swap vs clear | new active bank not fully cleared | stale counts from two pixels ago | swap only when the idle bank's scan+clear is complete |

`W1`/`W2` are the (valid, bank, bin, value) of the writes presented one and two cycles earlier.
Saturation: if `base == 65535` the value stays 65535 and CNT_SAT increments.

**Back-pressure rule.** The beat following a TLAST beat (i.e. the first beat of the next pixel) is
accepted only after the bank swap has occurred. The swap requires the idle bank's previous scan and clear to be complete (H7); the scan itself
advances only when the peak unit / m_axis_hist accept bins, so a stalled consumer stalls the swap. While the next pixel waits,
`s_axis_evt.TREADY = 0` and CNT_STALL increments every cycle TVALID=1. No beat is ever dropped.
Throughput: 1 beat/clk while not blocked; pixel period ≥ B + O(16) clk.

**Coates unit (COATES_P = 1).** The scan stream passes through `coates_unit` (between hist_unit and
peak_unit) for every pixel, also with COATES_EN = 0 (it then forwards the counts unchanged). It
evaluates LNQ once per accepted bin (D[i] at bin i, D[0] = N at the first bin) in a 10-stage
stall-together pipeline, so bin i leaves with the event of bin i+1 and bin B-1 with one injected
cycle after the last bin (scan input not ready for that one cycle). This adds latency (~11 clk per
pixel) but no throughput loss: peak_unit already refuses a new scan for 3 cycles after the last bin,
so the measured pixel period at L = 10 is unchanged (1027 clk, reports/bitexact*.md) and
s_axis_evt back-pressure still happens only on the first beat of a pixel.

**Fourier unit (FOURIER_P = 1).** `fourier_unit` snoops the accepted input beats (it does not take
part in the histogram data path). Accumulator front end: 3 stages (phase register, 8 dual-port ROM
reads = cos and sin of k*p for k = 1..8, 16 parallel s24 adds), one photon per clock. At a pixel's
last beat the 16 coefficients (with the pixel's L / T_DET / MM / OFF / CS / FOURIER_EN) are moved into a
decode register `H0`; if H0 is still busy the record stays in the accumulators. Decoder: sequential
(one harmonic per clock: one dual-port read of the s16 decoder ROM, two s24 x s16 products), 42 + 2 evaluations of R at
L = 10 (8 clk each plus pipeline drain per batch), a 7-step restoring divider for the fraction and one
multiply for the depth (about 420 clk at L = 10, fewer at smaller L); pixels with FOURIER_EN = 0 pass
through the decoder in one clock. Results enter a 16-entry result FIFO, and dtof_top replaces the
depth word's low 32 bits with the head entry when it is a Fourier result (m_axis_depth TVALID waits
until the head result exists; the histogram word and TUSER/TLAST come from peak_unit unchanged).
**Back-pressure rule (unchanged in kind):** the first beat of a pixel is additionally held
(`s_axis_evt.TREADY = 0`, counted in CNT_STALL) while (a) a completed record is waiting for H0 and
H0 is busy, or (b) 16 pixels have been accepted whose depth words have not left (result FIFO
capacity). Inside a pixel TREADY is never lowered. With FOURIER_EN = 0 neither condition arises in
practice; in Fourier mode (a) bounds the pixel rate by the decode time (about 420 clk per pixel at L = 10,
below the 1027 clk histogram period; at L <= 6 the decode is the limit).

## 5.T 4 bins per clock and top-2 micro-architecture (BPC_P = 4 / TOP2_P = 1; stretch 3)

**hist_unit4 (BPC_P = 4).** Each bank is split into 4 interleaved sub-banks (lane l = bin[1:0], address
bin >> 2), each B_P/4 x 16 with strictly one read and one write port (8 memories). The photon RMW pipeline,
the forwarding network and the hazard table H1-H7 of §5 are unchanged (the photon's lane selects the
sub-bank; forwarding compares the full bin). The idle-bank scan reads all four lanes of group g (bins 4g ..
4g+3) in one clock and clears them one clock after the read (H6), so a scan is B/4 beats of 64 bit. The
post-reset clear sweep takes B_P/4 cycles. The back-pressure rule of §5 is unchanged.

**peak_unit4.** A 3-group window (previous, current, next group; zero padded) feeds a 4-lane FIR (12 pre-adds,
16 multipliers, 8 + 4 adders, 5 register stages) that produces the 4 y values of a group per clock. After
the last group two flush groups are shifted in: the first completes the last group, the second is a pad
group whose y are forced to 0 (= y[B..B+3]). Group g is processed when group g+1 (or the pad) arrives, with
its neighbours y[4g-1] and y[4g+4]: first maximum of the 4 lanes (2-level compare tree, ties to the lower
lane), then the running maximum (new maximum iff group 0 or strictly greater) = step 5 exactly. Top-2
(TOP2_P = 1) runs in the same two group stages: local-peak flags per lane, their in-group prefix / suffix
first maxima, a running prefix maximum PM[l] of the local peaks up to bin 4(g-1)+l, `left` = PM[l1] of the
previous group when a new primary is found at lane l1 (all candidates <= k-4; G = 4 = the lane count puts
the guard boundary exactly one group away), `right` = first maximum of the candidates >= k+4 (lanes >= l1 of
the next group, all lanes after), reset at every new primary; k2 = better(left, right) (left wins ties).
The back end is fully pipelined (`frac_divp`: the 7-step restoring divider of frac_div unrolled into 8
stages; one item per clock): the primary peak enters at `done`, the second peak one clock later. Output FIFO:
2^OFIFO_LOG2 words, doubled to 16 with TOP2_P = 1; a scan starts only with credit for the pixel's words (1
or 2), so nothing behind the front end stalls. Debug histogram: groups of the DBG pixel are serialised (one
bin per m_axis_hist beat); a group is accepted only when the serialiser is empty, so that pixel's scan runs
at 4 bins per 5 clk (lossless).

**BPC_P = 1, TOP2_P = 1.** The 1 bin/clk scan (through coates_unit when COATES_P = 1) is packed 4 bins per
beat by `scan_gb14` (side band latched with each pixel's first bin and carried with its groups) into
peak_unit4; the pixel period stays B + 2 clk (scan bound of hist_unit).

**Pixel period (measured, reports/pixel_period.md):** short pixels (scan bound): B + 3 clk at 1 bin/clk,
B/4 + 2 clk at 4 bins/clk (6 / 66 / 130 / 258 clk at B = 16 / 256 / 512 / 1024), with or without top-2.
A pixel with n input beats takes at least n clk (1 photon per clock): the period is max(n, scan bound), so
4 bins/clk only helps pixels with fewer than about B/4 beats.

## 6. Widths

| Quantity | Range | Width |
|---|---|---|
| Hc | 0..65535 | u16 |
| PC | 0..2^20-1 | u20 |
| y, y0, ym1, yp1, bg | < 2^27 | u27 |
| diff | (-2^27, 2^27) | s28 |
| num | ±256*2^27 = ±2^35 | s36 |
| den | ±2*2*2^27 | s30 |
| q | 0..128 | u8 (+1) |
| k*256+frac | -128 .. 1023*256+128 | s19 |
| P | < 2^19 * 2^16 = 2^35 | s36 |
| N, D[i] (Coates) | 0..65535 | u16 |
| LNQ(x) | 0..772,242 | u20 (Q4.16) |
| lam[i] | 0..772,242 | u20 (Q4.16) |
| N * lam[i] + 2^15 | < 2^16 * 2^20 = 2^36 | u37 (RTL: 16x16 product + 16x4 shift-add) |
| C[i] | 0..65535 (saturated) | u16 (same width as Hc: steps 3-10 and their widths are unchanged) |
| TRIG[i] / TRIG_D[i] (Fourier) | -1023..1023 / -32767..32767 | s11 / s16 |
| C_k, S_k (Fourier) | |sum| <= 8192 * 1023 < 2^23 when NPH <= 8192 | s24 (wrapping; NPH > 8192 forces word = 0) |
| NPH (Fourier) | 0..16383 (saturating at 2^14 - 1; NPH > 8192 = overflow rule) | u14 |
| C_k * TRIG_D | < 2^23 * 2^15 | s40 (RTL) |
| R(t), y0, ym1, yp1 (Fourier) | < 16 * 2^23 * 32767 < 2^42 | s43 |
| Y = y0 >> 15 (Fourier) | < 2^27 | s28 |
| num / den (Fourier) | 256 * 2^43 / 2 * 4 * 2^42 | s52 / s46 |
| y02, ym12, yp12, diff2, num2, den2 (top-2) | as y0, ym1, yp1, diff, num, den | u27 / s28 / s36 / s30 (same back end) |
| peak record (top-2, RTL) | {valid, y, ym1, yp1, bin} | 1 + 3 x 27 + LOG2B_P bit |

## 7. Reset

Single clock `clk`, synchronous active-high reset `rst`. After reset: both banks are logically
zero (the RTL clears them by an initial scan-less clear sweep or by an INIT pass; while clearing,
TREADY = 0), counters zero, registers at reset values.

## 8. File formats used by the regression

* `*.evt` — little-endian u16 per beat: bit15 has_photon, bit14 TLAST, bit13 SOF, bits 9:0 tdc,
  bits 12:10 zero. The harness drives `TDATA = w & 0x83FF`, `TUSER = bit13`, `TLAST = bit14`.
* `*.regs` — text, one write per line: `<frame_index> <addr_hex> <value_hex>`. Writes for frame f
  are performed after the SOF beat of frame f-1 was accepted and before the SOF beat of frame f is
  offered (frame index = ordinal of SOF pixels, 0-based). They take effect at frame f's SOF.
* `*.exp` / `*.out` — little-endian u64 per depth beat: bits 31:0 TDATA, bit 32 TUSER, bit 33 TLAST.
* `*.hexp` / `*.hout` — little-endian u32 per debug-hist beat: bits 15:0 TDATA, bit 16 TLAST.

## 9. CCL chain demo (stretch 5, added after the freeze)

Normative for `rtl/depth_threshold.sv`, `rtl/ccl_blob.sv`, `rtl/depth_ccl_chain.sv` and `rtl/dtof_ccl_chain.sv`.
`golden/ccl_ref.py` implements exactly this section.

### 9.1 Threshold (`depth_threshold`)
Input = the §3.2 depth word. `mask = valid[31] && conf[23:16] >= CONF_TH && depth_mm[15:0] <= DEPTH_TH`
(unsigned compares; bits 30:24 are ignored, so the chain expects one word per pixel, CTRL.bit2 = 0).
Output TDATA[7:0] = `{7'b0, mask}`; TUSER, TLAST, TVALID and TREADY pass through combinationally.
CONF_TH / DEPTH_TH are quasi-static and change only between frames.

### 9.2 Mask stream (`ccl_blob` input)
AXI4-Stream video conventions: TDATA[0] = foreground (bits 7:1 ignored), TUSER[0] = SOF on a frame's
first pixel, TLAST = EOL on each line's last pixel, raster order. `cfg_h` and `cfg_min_area` are sampled
when the SOF beat is accepted.

### 9.3 Framing
* `h = MAX_H` if `cfg_h == 0` or `cfg_h > MAX_H`, else `cfg_h`. If `cfg_h > MAX_H`, **too_tall** = 1.
* A frame opens at an accepted SOF beat (any frame in progress is closed first, see below). Line `y` ends at
  its TLAST beat. The frame closes after the TLAST of line `h - 1`. Beats accepted while no frame is open
  (before the first SOF, or after a frame closed) are ignored.
* **Truncation:** a SOF beat that arrives while a frame is open closes that frame with **truncated** = 1.
  The SOF beat is held (TREADY = 0) until the packet has been handed to the output register, and then it
  opens the next frame. A frame with fewer than `h` lines is therefore emitted only when the next SOF
  arrives (with truncated = 1). The last frame of a stream that is shorter than `h` is never emitted.
* **Columns:** the column index restarts at 0 after each TLAST and after SOF. Pixels at column >= MAX_W
  are background, and the frame's **too_wide** = 1.
* **Uneven lines** are allowed. For the pixel at (x, y) the up neighbours (x-1, y-1), (x, y-1) and
  (x+1, y-1) are used exactly when that column existed in line y-1 and is < MAX_W. This also holds for
  (x+1, y-1) when (x, y) is the last pixel of its line. The left neighbour is (x-1, y).
* With `dtof_ccl_chain`, `cfg_h` must equal the H of the frame whose depth words enter the CCL (§2 H
  register). If `cfg_h` is larger, each frame is emitted only at the next SOF (truncated); if it is smaller,
  the frame is split.

### 9.4 Labelling
* 8-connected components of the foreground pixels inside a frame.
* Provisional labels are allocated from 1 upwards: a foreground pixel with no labelled neighbour gets the
  next label. **Label overflow:** if MAX_LABELS labels are already allocated, that pixel is background
  (it connects nothing) and **label_overflow** = 1. A foreground pixel with labelled neighbours joins them;
  their components are merged.
* A component's identity is its smallest label (its root). This is the label of its first pixel in raster
  order, so the result does not depend on the merge order.

### 9.5 Output packet (64-bit records, one packet per closed frame)
* Order of the box records: one record per component with `count >= cfg_min_area`, in increasing root
  label (= raster order of the component's first pixel).
  * Box record: `{1'b0, count[62:48], ymax[47:36], ymin[35:24], xmax[23:12], xmin[11:0]}`. `count` = the
    component's pixel count, saturated to 32767 in the field (the min-area compare uses the full count).
    Coordinates are frame-relative, zero-extended to 12 bits.
* The trailer is always present (also for 0 boxes):
  `{1'b1, label_overflow[62], truncated[61], too_wide[60], too_tall[59], 11'b0, n_box[47:32],
  n_comp[31:16], n_labels[15:0]}`, where n_box = number of box records in this packet, n_comp = number
  of components (including those below min area), and n_labels = labels allocated.
  `n_box <= n_comp <= n_labels <= MAX_LABELS`.
* TUSER[0] = 1 on the first record of the packet (the trailer when n_box = 0); TLAST = 1 on the trailer
  only. AXI4-Stream hold rules apply under back-pressure.

### 9.6 Parameters and limits
`2 <= MAX_W <= 4096`, `1 <= MAX_H <= 4096`, `1 <= MAX_LABELS <= 65535`. Throughput is multi-cycle per pixel
with TREADY back-pressure; the cycle counts are in the `ccl_blob.sv` header and the measured values in
`reports/bitexact_ccl.md`.
