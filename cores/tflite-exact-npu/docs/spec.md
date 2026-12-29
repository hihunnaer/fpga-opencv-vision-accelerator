# tflite-exact-npu — hardware/software interface specification

This document is the contract between the compiler (`compiler/`), the integer
reference (`golden/int_ref.py`) and the RTL (`rtl/`). Every binary format below
is normative. If the RTL and this file disagree, the RTL is wrong.

## 1. Arithmetic contract (TFLite INT8, re-verified against BUILTIN_REF)

* Activations are stored in the **uint8 domain** `a = q + 128` (all CONV/FC inputs
  have zero point -128, so `q - zp_in = a`). SAME padding inserts `a = 0`.
* Weights int8 in [-127, 127], per output channel, zero point 0.
* Accumulator `acc = sum(a * w)` (s32; bound 25 M).
* PPU, per output channel `c` with parameters `bias[c]` (s32), `M[c]` (u31,
  in [2^30, 2^31)), `rs[c]` (u5, `rs = -sh >= 0`):

```
x = acc + bias                     (fits s32 for all legal programs; use >= 33 bits in RTL)
p = x * M                          (signed 64-bit)
round_mode 0 (DOUBLE, CONV_2D):
    t = p + (p >= 0 ? 2^30 : 1 - 2^30)
    h = trunc_toward_zero(t / 2^31)
    y = RDPOT(h, rs)
        RDPOT(v, e) = (v >> e) + ((v & (2^e-1)) > (((2^e-1) >> 1) + (v < 0)) ? 1 : 0)
round_mode 1 (SINGLE, FULLY_CONNECTED):
    y = (p + 2^(30+rs)) >>> (31+rs)        (arithmetic shift, 64-bit)
q   = clamp(y + zp_out, act_min, 127)       (act_min = zp_out for fused ReLU, else -128)
out = q + 128  (u8, written to ASRAM)       or q (s8, sent to RESULT path)
```

* **DEPTHWISE_CONV_2D** (v1.4): 3x3, depth_multiplier 1, stride 1, SAME/VALID, per-channel
  weights `w[c][ky][kx]`, `acc[c] = sum a[c] * w[c]`, then the PPU above with **round_mode 0
  (double rounding)**, measured against BUILTIN_REF (`golden/add_rounding.py`,
  `reports/add_dw_rounding.md`: double 0 mismatches, single 98 / 188,340).
* **1x1 CONV_2D** (pointwise, v1.4): as CONV_2D with K = Cin, round_mode 0.
* **ADD** (v1.4, same shapes, no broadcast), TFLite reference int8 arithmetic with
  `left_shift = 20`. Per layer (scales are the float32 tensor scales, arithmetic in double):
  `tm = 2*max(s1, s2)`; `(M1, e1) = QM(s1/tm)`, `(M2, e2) = QM(s2/tm)`,
  `(Mo, eo) = QM(tm / (2^20 * s_out))` (QM = QuantizeMultiplier, every `e <= 0`, `rs = -e`).
  Per element, with `MBQM(x, M, rs) = RDPOT(SRDHM(x, M), rs)` (double rounding, **measured**:
  0 / 786,432 mismatches on every int8 pair of 12 random ADD models; single rounding 1):

```
v_i   = q_i - zp_i                       (= a_i - 128 - zp_i; s10)
s_i   = MBQM(v_i << 20, M_i, rs_i)        (SRDHM(v << 20, M) == (v*M + 2^10) >>> 11 exactly)
sum   = s_1 + s_2                         (s32)
q     = clamp(MBQM(sum, Mo, rso) + zp_out, act_min, 127)
```
  The output stage is the PPU (bias 0, `M = Mo`, `rs = rso`, round_mode 0). Compiler limits:
  `rs1, rs2 <= 27`, `rso <= 31`.
* MAXPOOL 2x2/2 VALID: max in the uint8 domain, output H = floor(H/2).
* Class = lowest index among maximal int8 logits (`numpy.argmax`).

## 2. Memories

| name  | depth x width | content |
|-------|---------------|---------|
| ASRAM A, B | 2048 x 64 b | activations, HWC8: word `(y*W + x)*CG + cg`, lane `l` = bits `[8l+7:8l]` holds channel `cg*8+l` (u8). `CG = ceil(C/8)`. Lanes `>= C` hold don't-care values (the compiler gives them zero weights). |
| WSRAM | 4096 x 64 b | weight tiles. Tile = 8 consecutive words. Word `r` of a tile = input lane `r`; byte `c` (bits `[8c+7:8c]`) = int8 weight of output channel `nt*8+c`. |
| PSRAM | 128 x 68 b | per output channel: bits `[31:0]` bias s32, `[62:32]` M u31, `[67:63]` rs u5. |
| DESC  | 16 x 128 b | layer descriptors, executed 0 .. NUM_LAYERS-1. |
| ACC   | 1024 x 256 b | 8 x s32 accumulators (internal; lane c = bits `[32c+31:32c]`). |

All memories are simple-dual-port (1 write port + 1 registered read port).

### Weight image layout

For a CONV3x3 layer with `CGi = ceil(Cin/8)`, `KT = 9*CGi` K-tiles, `NT = ceil(Cout/8)` N-tiles:
K-tile index `kt = (ky*3 + kx)*CGi + cg`. Tile address
`w_base + (nt*KT + kt)*8 + r` holds, in byte `c`, `W[o = nt*8+c][ky][kx][i = cg*8+r]`
(TFLite OHWI), or 0 when `o >= Cout` or `i >= Cin`.

For FC (`K = Cin` inputs, `KT = ceil(K/8)`): `kt = cg`, byte `c` of word `r` holds
`W[o = nt*8+c][i = kt*8+r]` (TFLite [out, in]), 0 outside range. When the FC input is a
flattened HWC tensor whose C is not a multiple of 8, the compiler maps flatten index
`(y*W+x)*C + c` to word `(y*W+x)*CG + c//8`, lane `c%8` and inserts zero weights for pad lanes.

For DEPTHWISE (v1.4, COLS = 8 only): **diagonal tiles**, `KT = 9`, `kt = ky*3 + kx`; tile
`(nt, kt)` word `r` byte `c` = `w[nt*8+c][ky][kx]` if `r == c`, else 0. The K-tile reads the
input channel group `cg = nt` only (one HWC8 word per output pixel and tap).

For 1x1 CONV (v1.4): FC-style tiles, `KT = CGi`, `kt = cg`, word `r` byte `c` = `W[nt*8+c][kt*8+r]`.

PSRAM for ADD (v1.4): 16 entries at `p_base`: entries 0..7 = `{bias 0, Mo, rso}` (the PPU lanes),
entry 8 = `{bias = -128 - zp_1 (s32, low 10 bits used), M1, rs1}`, entry 9 = same for input 2,
entries 10..15 = `{0, 2^30, 0}`.

PSRAM: channel `o` of a layer is at `p_base + o`. The compiler emits `NT*8` entries per layer;
pad channels `o >= Cout` get `{bias 0, M 2^30, rs 0}` so pad lanes are deterministic.

## 3. Layer descriptor (128 b)

| bits | field | meaning |
|------|-------|---------|
| [3:0]   | op | 0 = CONV3X3 (stride 1), 1 = MAXPOOL2 (2x2/2 VALID), 2 = FC, 3 = DWCONV3X3 (v1.4), 4 = ADD (v1.4) |
| [4]     | pad | 1 = SAME (pad 1), 0 = VALID (CONV only) |
| [5]     | relu | informational (act_min already encodes it) |
| [6]     | src_bank | 0 = A, 1 = B |
| [8:7]   | dst | 0 = A, 1 = B, 2 = RESULT |
| [9]     | round_mode | 0 = double (CONV), 1 = single (FC) |
| [10]    | 1x1 | CONV only. Descriptor 0 (conv1 tap packing): the source holds 2 words per output pixel (§6); the layer runs as a 1x1 layer over the Ho x Wo grid with Cin = 9 (CGi = 2, KT = 2). Any other descriptor (v1.4): **1x1 CONV** (pointwise) with pad = 1 (Ho = H, Wo = W, no padding words), KT = CGi |
| [15:11] | reserved, 0 |
| [23:16] | H | input height (1..255; FC: 1) |
| [31:24] | W | input width (1..255; FC: 1) |
| [43:32] | Cin | input channels (FC: K) 1..2047 |
| [55:44] | Cout | output channels (FC: N) 1..255 |
| [63:56] | zp_out | s8 |
| [71:64] | act_min | s8 |
| [83:72] | w_base | WSRAM word address of the first tile. **ADD: `src2_off`** = ASRAM word offset of input 2 (bits [82:72]) |
| [90:84] | p_base | PSRAM address of channel 0 |
| [91]    | reserved |
| [96:92] | n_classes | RESULT only: number of logits emitted (1..16), = Cout |
| [107:97] | src_off | v1.4: ASRAM word offset of the source tensor (all ops; ADD: input 1) |
| [118:108] | dst_off | v1.4: ASRAM word offset of the destination tensor (not for RESULT) |
| [119]   | src2_bank | v1.4, ADD only: bank of input 2 (0 = A, 1 = B) |
| [127:120]| reserved, 0 |

Output geometry: CONV SAME `Ho=H, Wo=W`; CONV VALID `Ho=H-2, Wo=W-2`; POOL `Ho=H/2, Wo=W/2` (floor);
FC `Ho=Wo=1`. CONV/FC output is HWC8 with `CGo = ceil(Cout/8)` in dst bank. POOL keeps C (Cout = Cin).
DW: `Ho, Wo` as CONV, Cout = Cin. ADD: `Ho = H, Wo = W`, Cout = Cin.
Constraint (v1.4): a destination region `[dst_off, dst_off + Ho*Wo*CGo)` must not overlap any
source region of the same layer **in the same bank** (the same bank at disjoint offsets is legal:
SDP RAMs read and write different addresses in one cycle); `off + size <= 2048`;
dst=RESULT only for FC with Cout <= 16 (dst_off = 0). DW and ADD require COLS = 8.

**Activation memory planning (compiler).** Each tensor gets (bank, offset). A layer's output
goes to the bank other than its first input, at the lowest offset that overlaps neither the
layer's inputs nor any tensor still needed later (the residual input of a pending ADD); if no
region fits there, the input's bank at a free disjoint offset. Net-DS: conv1 A -> B@0, pool
B -> A@0 (residual), DW A@0 -> B@0, PW B@0 -> A@392, ADD (A@0, A@392) -> B@0, pool B -> A@0, FC -> RESULT.

## 3a. v2.0 descriptor extension (256 bits) and new layers (COLS = 8)

A v2.0 descriptor is `{hi[127:0], lo[127:0]}`. `lo` is the v1.4 format above. **lo bit 15 = EXT**: only then is
`hi` decoded, and `w_base` / `p_base` come from `hi`. Field positions are counted over the 256 bits; the single
source of truth is `FIELDS` in `compiler/vit_compile.py`.

| bits | field | meaning |
|---|---|---|
| [141:129] | w_base | WSRAM word address (13 b, WSRAM is 8,192 words) |
| [152:142] | p_base | PSRAM entry (11 b, PSRAM is 2,048 entries) |
| [156:153] | src_stride | MAC layers: source words per row (0 = CGi) |
| [160:157] | dst_stride | MAC layers: destination words per row (0 = CGo) |
| [171:161] | src2_off | BIN: operand-2 word offset (bank = lo[119]) |
| [173:172] | src2_mode | BIN: 0 same layout, 1 one value per row (lane 0 broadcast), 2 one row for all rows |
| [175:174] | sub_op | BIN: 0 ADD, 1 SUB, 2 MUL |
| [179:176] | lut_slot | LUT: table 0..15 |
| [184:181] | act_kt_mod | MAC layers: activation K-tile index modulo (BATCH_MATMUL correction tiles), 0 = off |
| [188:185] | seg_words | SOFTMAX: words per segment (segment = seg_words*8 channels) |
| [195] | mean_axis | MEAN: 0 = over the channels of each row, 1 = over the rows of each channel |
| [196] | wc_transpose | WCOPY: 1 = 8x8 transposed tiles |
| [205:197] | wc_zpa | WCOPY: 128 + zp of the activation operand |
| [213:206] | wc_negzw | WCOPY: −zp of the weight operand (s8) |
| [221:214] / [229:222] | wc_K / wc_N | WCOPY: K, N (multiples of 8). Descriptor 0 in patch mode: image H / W |
| [231:230] | loader_mode | descriptor 0: 2 = patch loader |
| [235:232] | patch | patch size P <= 8 |
| [246:236] | p_tmpl | WCOPY: PSRAM template entry {B0, M, rs} |
| [248:247] | exp_slot | SOFTMAX: EXP table 0..3 |

New op codes (lo[3:0]): 5 LUT, 6 BIN, 7 MEAN, 8 SOFTMAX, 9 WCOPY. Layers use H = rows, W = 1, Cin = channels.

* **Patch loader** (descriptor 0, loader_mode 2): pixel (y, x) → ASRAM A word (y/P)·W + (x/P)·P + y%P, lane
  x%P (lanes >= P = 0). The P pixels of a patch row are written as one word. The patch embedding is a 1x1 layer
  over (H/P)·(W/P) rows with Cin = 8P (channel ky·8 + kx = tap (ky, kx)).
* **MAC layer with strides**: source word = src_off + m·src_stride + (kt mod act_kt_mod), destination word =
  dst_off + m·dst_stride + nt.
* **LUT**: one read per word, `out = table[a]` per lane (stored byte = q_out), written 5 cycles after the issue.
* **BIN**: the v1.4 ADD pipeline (16 PSRAM prologue entries, two reads per word). MUL: entries 8 / 9 carry
  only `c = −128 − zp`; the vpu_alu product (q1−z1)(q2−z2) goes to the PPU with entries 0..7 = {0, M, rs}.
* **MEAN**: a 1-entry PSRAM prologue `{bias = −n(128+zp_in), M', rs'}` is loaded into all 8 PPU lanes, where
  (M', rs') = QuantizedMeanOrSum's multiplier with 1/n folded in. One read per word; the PPU input is the
  sum of the valid lanes (axis 0) or the per-lane sums (axis 1). Written 12 cycles after the last issue.
* **SOFTMAX** per segment of S words: S max reads, 1 gap cycle, S exp-sum reads, 31 reciprocal wait cycles, then
  8·S output-lane reads (one lane per cycle). The word is written after lane 7, 11 cycles after its last
  issue. EXP RAM: 4 × 256 × 32 bit, written over MEM_SEL 7 at addresses 8192 + slot·256 + index (v2.0: 4096).
* **WCOPY**: 1 template read; per N-tile and K-tile, 8 reads, 2 wait cycles and 8 WSRAM writes; then KT·8
  constant-tile writes (bytes −zw) and 8 PSRAM writes `{B0 − (128+za)·colsum_c, M, rs}`.

Per-layer cycles: `compiler/vit_compile.py: layer_cycles_v2` (== PERF in the RTL, checked on every layer).

**AXI v2.0:** NUM_LAYERS is 8 bits (1..128) and MEM_ADDR 13 bits. MEM_SEL 5 = DESC high halves, 6 = per-layer
cycle RAM (read; also readable while BUSY, MEM_ADDR then does not advance), 7 = VPU tables (write only:
addr < 4096 LUT bytes slot·256 + index, addr >= 4096 EXP words). v2.2 changes this map, see §3c.

## 3b. v2.1: DRAM, DMA engine and MobileNetV2 layers

**Ports and sizes.**
* `npu_top` gains an AXI4 master: 64-bit data, 32-bit byte address, INCR bursts of 1..256 beats, never
  crossing a 2 KB (256-word) boundary, one read or write burst outstanding.
* DESC: 1,024 x 256 b. NUM_LAYERS: 11 bits (1..1024). The per-layer cycle RAM has 1,024 entries.
* The host preloads weights and parameters into DRAM, writes the input tensor (HWC8 words, a = q + 128) to
  DRAM, and starts a ONESHOT inference. The logits arrive on `m_axis_res` as before.

**Descriptor fields** (`compiler/mbv2_compile.py: FIELDS21` is the authority).

*Compute descriptors (low half):*

| field | bits | meaning |
|---|---|---|
| `v21` | 120 | enables the v2.1 fields of a MAC layer |
| `stride2` | 121 | stride 2 (CONV 3x3 and DW 3x3) |
| `pad_t` / `pad_b` / `pad_l` / `pad_r` | 122..125 | one zero row/column on each side, per band |
| `wait_en` | 126 | before the layer starts, wait until the DMA engine has at most `wait_n` commands outstanding |
| `wait_n` | 11..14 | the count `wait_en` waits for (0..4) |

*Compute descriptors (high half):*

| field | bits | meaning |
|---|---|---|
| `dst_stride8` | 214..221 | HWC8 words per output pixel when a layer is split into N-tile chunks |

*DMA descriptor (op 10):*

| field | bits | meaning |
|---|---|---|
| `dma_dram` | 129..152 | DRAM word address |
| `dma_sram` | 153..165 | SRAM word / entry address |
| `dma_len` | 166..179 | 64-bit words |
| `dma_mem` | 180..181 | 0 ASRAM A, 1 ASRAM B, 2 WSRAM, 3 PSRAM (two beats per 68-bit entry) |
| `dma_dir` | 182 | 0 DRAM → SRAM, 1 SRAM (B only) → DRAM |

A DMA descriptor takes 4 cycles (fetch). It pushes a command into the engine's 4-entry in-order queue, and
waits only while the queue is full.

**Hazard rule (compiler).**
* DMA writes A / WSRAM / PSRAM and reads B. Compute reads A / WSRAM / PSRAM and writes B (or RESULT).
* A compute descriptor's `wait_n` is the number of DMA commands issued after the last command it depends
  on: RAW on any region it reads, WAR on the region it writes.
* Because commands complete in order, "outstanding ≤ wait_n" means every dependency has completed.

**DMA timing** (mirrored by `program_timing`, exact for a DRAM with fixed latency L ≥ 1 and one beat every P ≥ 1
cycles).
* *Pop.* A command is popped in S_IDLE at cycle p. A pop needs the queue to have been non-empty since a push
  at p−1 or earlier. The address phase follows at p+1.
* *Read burst.* AR handshake at a, then beats at a+L+k·P. The next address phase is one cycle after the
  last beat.
* *Write burst.* AW at a. W beats come from a 4-entry SRAM read-ahead queue, one every P cycles at the
  earliest a+3. B comes L cycles after the last beat, and the next address phase one cycle after B.
* *Completion.* The outstanding count drops at the end of the command's S_FIN cycle.

**SOFT_RESET and DMA.**
* SOFT_RESET also resets the DMA engine. If a burst is in flight, it is abandoned in the middle: RREADY stays
  low, or W beats are never sent. That violates AXI4 and leaves the slave waiting.
* So for v2.1 programs, SOFT_RESET must only be issued while STATUS.busy = 0. Every inference ends with no
  DMA outstanding, because the FC's input DMA is waited for with `wait_n = 0`.
* Not fixed in RTL (v2.1 review R2). A fix would let the engine finish or drain the current burst before
  honouring the reset.

**MAC layers.**
* CONV 3x3 / DW 3x3 at stride 2 address source pixel (2·oy+ky−pad_t, 2·ox+kx−pad_l).
* A band of output rows reads its input rows plus the halo. The output size per band is
  Ho = (H + pad_t + pad_b − 3) / s + 1, and likewise for Wo.
* The 1x1 CONV path is v1.4's packed path. MEAN (global average pool) is v2.0's MEAN with axis 1.

## 3c. v2.2: MobileNetV3-Small (5x5 depthwise, pad value, channel chunks, tables, SE, 2-D MEAN)

**Descriptor fields** (all apply only with `v21` = 1; every v2.1+ descriptor also has `ext` = 1):

| field | bits | meaning |
|---|---|---|
| `k5` | 250 | DEPTHWISE_CONV_2D 5x5: 25 diagonal K-tiles, `kx`, `ky` in 0..4 |
| `pad_t2` / `pad_b2` / `pad_l2` / `pad_r2` | 251..254 | high bit of each per-side pad, so a pad is 0..2 = low bit (v2.1 field) + 2 × high bit |
| `pad_val` | 197..204 | activation byte of an out-of-bounds tap. The compiler writes zp_in + 128, because TFLite pads with the input zero point. HARD_SWISH outputs have zero points such as −122, so 0 (q = −128) would be wrong |
| `src_stride8` | 205..212 | words per source pixel of a CONV / DW tap walk (0 = CGi). A depthwise layer whose 25·NT weight tiles do not fit a WSRAM half is split into channel chunks. Chunk *c* reads input group nt0 + (src_off + nt0), writes output group nt0 + (dst_off + nt0, `dst_stride8` = CGo of the layer), and steps pixels by the layer's CGi |
| `lut_slot` | 176..180 | 5 bits (32 table slots) |

**Output size of a CONV / DW band:** Ho = (H + pt + pb − k) / s + 1 with k = 5 when `k5` is set, else 3. The band
is empty if H + pt + pb < k.

**Layer operations:**
* *MEAN with `mean_axis` = 1* walks H × W pixels (oy, ox) per channel group. Earlier programs set W = 1, so
  their behaviour is unchanged. The multiplier folds 1/(H·W) (QuantizedMeanOrSum).
* *Squeeze-and-excite scale* is the v2.0 BIN multiply with `src2_mode` = 2. Word i of the band is multiplied by
  word src2_off + (i mod CGi): one C-vector, written by DMA into the A slot after the band, broadcast over all
  pixels.
* *HARD_SWISH, LOGISTIC, TANH and scalar-constant MUL / ADD* are v2.0 LUT layers (op 5) over a band. Their
  tables are read out of BUILTIN_REF at compile time and written by the host.

**AXI (v2.2).**
* MEM_ADDR is 14 bits. In the VPU table window (MEM_SEL 7), addresses below 8192 are LUT bytes slot·256 + index
  (32 slots), and addresses from 8192 up are EXP words 8192 + slot·256 + index.
* DRAM programs load their table image (`lut.hex`) with the descriptors.

## 4. Sequencer loop nest (CONV / FC)

```
M_total = Ho*Wo ; chunks of <= 1024 output pixels (m = oy*Wo + ox, linear)
for nt in 0..NT-1:
  for chunk in chunks:
     load PSRAM[p_base + nt*8 + c], c=0..7  (8 PPU lane parameter registers)
     for kt in 0..KT-1:                 (weights of tile (nt,kt) in the active register bank)
        for m in chunk:                 (one activation word / cycle)
           im2col: (ky,kx,cg) = kt ; y = oy+ky-pad ; x = ox+kx-pad
                   word = (y*W+x)*CGi+cg  or ZERO if y,x outside [0,H)x[0,W)
                   FC: word = kt
           psum[c] = sum_r a[r]*w[r][c]  (8 x s20)
           ACC[m-m0][c] = (kt==0 ? 0 : ACC[m-m0][c]) + psum[c]
     drain: for m in chunk: q = PPU(ACC[m-m0][c]) ; write dst word (m*CGo + nt) (or RESULT for c < n_classes)
```
If a K-tile has fewer than `KT_MIN` activation cycles (small M, e.g. FC with M = 1) the
sequencer inserts bubbles so each K-tile lasts at least `KT_MIN` cycles; this hides the
8-cycle weight-tile load into the shadow registers and removes ACC read-modify-write hazards.

POOL: for each output word (oy, ox, cg) read the 4 input words (2oy+dy, 2ox+dx), lane-wise max, write.

DW (v1.4): the CONV loop nest with `KT = 9` and the input channel group fixed to `cg = nt`
(K-tile address steps: kx +CGi, ky +W*CGi - 2*CGi; source base `+ nt`). 1x1: the CONV loop nest
with `KT = CGi` and no padding. All source addresses add `src_off`, destination addresses `dst_off`.

ADD (v1.4): prologue of 16 cycles (PSRAM entries 0..15; entries 8/9 go to the ADD parameter
registers), then for each word `i` in `0 .. H*W*CG-1`: read input 1 at `src_off + i` (cycle 2i),
input 2 at `src2_off + i` (bank src2_bank, cycle 2i+1); the add unit (`rtl/add_unit.sv`, 6
stages, one 10x31 multiplier per lane shared by both operands) feeds the PPU; write `dst_off + i`.
Cycles: `4 + 16 + 2*H*W*CG + 17` (last read issue -> write = issue reg + ASRAM + read-data
reg + add unit 6 + PPU 8).

## 5. Cycle accounting

The core has one global clock enable `ce = !(m_axis_res_tvalid && !m_axis_res_tready)`.
All perf counters advance only on `ce` cycles. Per-layer counter `PERF_LAYER[l]` counts the
`ce` cycles during which the sequencer is executing layer `l` (descriptor fetch to last write),
and is deterministic for a given descriptor; `compiler/cycle_model.py` is a cycle-level Python
mirror of the sequencer FSM with the same fixed pipeline latencies and must equal it exactly.
Counters are reset at the start of every inference and hold their values afterwards.

* PERF_TOTAL — ce cycles from the first layer's start to the done of the last layer (excludes image load and result streaming)
* PERF_MAC_ACTIVE — cycles in which the array consumes a valid activation word
* PERF_WLOAD_STALL — bubble cycles inserted for KT_MIN (weight load / RMW) plus initial tile loads
* PERF_PPU — drain cycles (ACC read issued to PPU)
* PERF_POOL — cycles spent in MAXPOOL layers (ADD layers are counted only in PERF_TOTAL / PERF_LAYER;
  their 16-cycle prologue counts as PERF_WLOAD_STALL)

## 6. Streams

* `s_axis_img`: 8-bit TDATA = pixel (uint8, so a = pixel), TUSER[0] = SOF on the first pixel,
  TLAST = EOL on the last pixel of each row, raster order. Geometry = descriptor 0 (H, W).
  The loader writes ASRAM bank A word `y*W+x` = `{56'h0, pixel}`. TREADY is high only while the
  core waits for / receives an image (and `ce`). Framing rules (`rtl/img_loader.sv`):
  * **Waiting for a frame** (no frame in progress): a pixel without SOF is accepted (TREADY) and
    dropped. It is not written, is not counted and raises no error, even if it carries TLAST.
  * **SOF inside a frame**: STATUS.error (code 1) is set and the loader **resynchronizes**. The
    frame restarts at this pixel, which is stored as pixel 0 (`x = y = 0`). The partial frame is
    discarded and no inference runs on it.
  * **TLAST** must be set exactly on the last pixel of each row (`x == W-1`). An **early** TLAST
    (`x < W-1`) or a **missing** TLAST (on `x == W-1`) sets STATUS.error (code 1). Loading
    continues, because the frame geometry always comes from descriptor 0, not from TLAST.
  * So a frame that is short by one row and is followed by the next frame's SOF raises error 1.
    The next frame is then loaded and classified correctly. The two frames are never spliced.
    A frame with extra pixels completes after `H*W` pixels. The extra pixels are held off while
    the core computes. Once the core waits for the next frame, they are accepted without SOF and
    dropped.
  * The loader has no timeout. A truncated frame that is never followed by an SOF keeps the core
    waiting (BUSY) until SOFT_RESET.
* **Packed taps** (descriptor 0 is CONV with bit 10 set; compiler: first CONV layer, Cin = 1,
  input bank A, W <= 64, 2*Ho*Wo <= 2048; otherwise it falls back to the unpacked layout).
  Descriptor 0 keeps the image H, W and pad and sets Cin = 9. For output pixel `m = oy*Wo + ox`
  the loader writes word `2m` = taps 0..7 (lane `t` = tap `t = ky*3+kx`, i.e. pixel
  `(oy+ky-pad, ox+kx-pad)`, 0 outside the image) and word `2m+1` = `{56'h0, tap 8}`. Weights are
  repacked as an FC-style tile pair (K = 9, input lane = tap). The loader keeps two 64-byte line
  buffers and a 3x3 window, and writes an output's two words as soon as its last tap (or the frame
  edge) has arrived, with TREADY low during those writes (about 2 cycles per output pixel; these
  cycles are image load, outside PERF_*). All framing rules above are unchanged; a resync discards
  the partial frame's words in the same way (they are overwritten by the next frame).
* `m_axis_res`: 32-bit TDATA. Beat 0 = class index; beats 1..n_classes = int8 logits sign-extended
  to 32 bits; TLAST on the last beat. While TREADY is low on a valid beat, `ce` = 0 and the
  whole core stalls, including `s_axis_img` TREADY. The next image is accepted only after the
  packet's last beat. The harness tests this with `npu_sim --burst-stall N`.

## 7. AXI4-Lite register map (32-bit data, byte addresses)

| addr | name | access | description |
|------|------|--------|-------------|
| 0x00 | CTRL | RW | bit0 RUN (continuous: wait image -> layers -> result, repeat); bit1 SOFT_RESET (self-clearing, resets FSMs/counters, not memories); bit2 IRQ_EN; bit3 ONESHOT (self-clearing: run the layers once on current ASRAM contents, no image load) |
| 0x04 | STATUS | R / W1C | bit0 BUSY; bit1 DONE (sticky, W1C); bit2 ERROR (sticky, W1C); [11:8] error code |
| 0x08 | IRQ | R | irq output = DONE & IRQ_EN |
| 0x0C | NUM_LAYERS | RW | 1..16 (a smaller value stops after that layer: used for intermediate-tensor readback) |
| 0x10 | MEM_SEL | RW | 0 WSRAM, 1 PSRAM, 2 DESC, 3 ASRAM A, 4 ASRAM B |
| 0x14 | MEM_ADDR | RW | word address, auto-increments after each WDATA0 write and each RDATA0 read |
| 0x18..0x24 | MEM_WDATA0..3 | W | bits [31:0], [63:32], [95:64], [127:96]; writing WDATA0 commits the word (write 3,2,1 first) |
| 0x28..0x34 | MEM_RDATA0..3 | R | reading RDATA0 reads the word at MEM_ADDR, returns bits [31:0], latches [127:32] for RDATA1..3 |
| 0x40 | PERF_TOTAL | R | |
| 0x44 | PERF_MAC_ACTIVE | R | |
| 0x48 | PERF_WLOAD_STALL | R | |
| 0x4C | PERF_PPU | R | |
| 0x50 | PERF_POOL | R | |
| 0x54 | IMG_COUNT | R | inferences completed since reset |
| 0x80..0xBC | PERF_LAYER[0..15] | R | |

Memory windows may only be accessed while BUSY = 0 (RUN = 0 and no inference in flight).
Otherwise:
* A **write** of MEM_WDATA0 is ignored and MEM_ADDR does not advance.
* A **read** of MEM_RDATA0 returns 0, MEM_ADDR does not advance, and RDATA1..3 keep their
  previous latch.
* Both set STATUS.error with code 2.

STATUS.error code: 1 = image-stream framing error (§6), 2 = memory-window access while busy.
The code field holds the code of the most recent error.

SOFT_RESET resets the sequencer, image loader and result unit FSMs, plus the perf counters and
IMG_COUNT. It does not reset memories, the AXI register file (NUM_LAYERS, MEM_*) or the sticky
DONE / ERROR bits. RUN and IRQ_EN take the values of the same CTRL write, so write
`CTRL = 2` to reset and stop, or `CTRL = 3` to reset and keep running (the core then waits for a
new image). **SOFT_RESET takes precedence over ONESHOT:** a CTRL write with both bits set
(e.g. `0xA`) only resets; the ONESHOT bit of that write is ignored and no layer runs (BUSY = 0,
DONE not set, PERF_LAYER* = 0). Write ONESHOT in a separate, later CTRL write.

The core reset is registered (one cycle after the SOFT_RESET pulse), and the register file holds
AWREADY / WREADY / ARREADY low for those two cycles. The externally visible contract is
therefore that of an immediate reset at the CTRL write's B response: from the cycle after the
cycle in which BVALID of the SOFT_RESET write is first asserted,
* every AXI transaction observes the post-reset state (BUSY = 0 when RUN = 0, so a memory-window
  access issued right after the B response is not refused with error 2);
* `m_axis_res` asserts neither TVALID nor TLAST for the old packet;
* `s_axis_img` accepts no beat for the old frame (TREADY = 0 until the reset FSM waits again);
* the old inference sets no DONE / ERROR, and IMG_COUNT is 0.
Beats transferred in the AW/W and B cycles of the CTRL write itself still belong to the old
packet / frame. A SOFT_RESET while a result packet is being streamed on
`m_axis_res` **drops the rest of that packet**: TVALID goes low with no TLAST beat. The consumer
must discard a packet that is not terminated by TLAST. A SOFT_RESET during an image load discards
the partial frame, and the loader then waits for a new SOF.
