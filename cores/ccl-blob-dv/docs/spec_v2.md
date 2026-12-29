# v2.0 specification: LiDAR range-image front end + link-gated union-find CCL

Status: implemented (`rtl/v2/`), bit-exact model `golden/rimg_model.py`, independent golden `golden/rimg_bfs.py`.
Acceptance numbers: `reports/v2/*.md`, summary rows `v2:` in `reports/verification_closure.md`.
繁體中文摘要在文末。

The v2.0 pipeline turns one revolution of a rotating LiDAR, delivered as a range image, into a list of 3D
object records. It reuses the verified structure of the v1.x union-find core (union by smaller root, first-hop path
compression, run accumulation and flush, serialised RAM writes) in a new core, `cca_link_core`, that unions only
along *links* decided by the front end. The v1.x RTL is not modified (reused unchanged: `rtl/sdp_ram.sv`,
`rtl/axis_skid.sv`).

## 1. Top level (`rtl/v2/rimg_top.sv`)

```
s_axis (24 b) -> axis_skid -> rimg_fe (10-stage pipeline) -> axis_skid -> cca_link_core -> axis_skid -> m_axis_obj (32 b)
                                                                                       -> axis_skid -> m_axis_dbg (32 b)
s_axil (AXI4-Lite, 8-bit address) -> rimg_regs
```
Parameters: `RINGS` (32), `COLS` (1024), `MAX_LABELS` (1024; labels 1..MAX_LABELS-1 are usable), reset values of
the four link constants. The ring / azimuth ROMs are generated per sensor configuration by
`golden/rimg_model.py write_roms()` into `rtl/v2/rom_<RINGS>x<COLS>/`.

**One frame in flight.** Pixel (0,0) of the next frame is accepted only after the core has sent the previous
frame's footer. The frame configuration (all RW registers) is latched from the register bank in the cycle pixel
(0,0) is accepted, so register writes during a frame apply to the next frame.

### 1.1 Output streams

**m_axis_obj**: one 8-beat record per emitted object (TLAST on beat 7, TUSER = 0), then an 8-beat footer
(TLAST on beat 7, TUSER = 1). A frame with no objects still emits the footer. Records are in ascending root-label
order.

| beat | object record | footer |
|---|---|---|
| 0 | `ring_min[5:0]<<26 \| ring_max[5:0]<<20 \| count[19:0]` | `0xEF<<24 \| frame_id[7:0]<<16 \| n_obj[15:0]` |
| 1 | `col_min<<16 \| col_max` | `n_filtered[15:0]<<16 \| n_alloc` |
| 2 | `x_min<<16 \| x_max` (s16, cm) | obstacle pixels |
| 3 | `y_min<<16 \| y_max` (s16, cm) | points in filtered (count < N_MIN) components |
| 4 | `z_min<<16 \| z_max` (s16, cm) | dropped pixels (overflow) |
| 5 | sum x (s32, cm) | `wrap_unions[15:0]<<16 \| overflow` |
| 6 | sum y (s32, cm) | unions (incl. wrap) |
| 7 | sum z (s32, cm) | STALL_CYCLES (see below) |

**No field saturates.** Every counter and sum is a plain binary counter that wraps (sums: two's complement) or is
truncated to its field width; none of this is reachable at the supported sizes:
* count: internal width clog2(RINGS x COLS + 1), sent as 20 bits: exact up to 1,048,575 pixels. ring fields 6 bits
  (RINGS <= 64), column fields 16 bits (COLS <= 65,536). n_obj, n_filtered, n_alloc <= MAX_LABELS - 1 (16-bit
  fields, MAX_LABELS <= 65,536); wrap_unions <= RINGS per frame; frame_id wraps after 255 (by design).
* sums x / y / z (s32, cm): a 16-bit range in 2 mm units is at most 131.07 m, so |x_cm|, |y_cm| <= 13,107 per
  point (|z_cm| <= 13,107 + H_SENSOR/5); a 32-bit sum is exact for up to 163,840 points (H_SENSOR <= 4 m): every
  frame up to 64 x 2048 (131,072 points) fits, a 128 x 2048 frame (262,144 points) could overflow the sums.
* obstacle / filtered-point / dropped-pixel / union counters and STALL_CYCLES are 32 bits.

**STALL_CYCLES** (footer word 7, register LAST_STALL) counts every clock cycle in which the core is not in its
pixel-accept state S_PIX, from the first accepted pixel of the frame up to the acceptance of its last pixel: finds
(hops + 3), unions (4), run flushes (3 each), the row prefetch (1 per row change). Cycles in S_PIX are not counted,
so neither input bubbles nor debug-stream back-pressure (which holds the accept in S_PIX) appear in it; the end-of-
frame phases (wrap pass, dump, scan, footer) are not counted either. It equals the model's cycle count exactly.

**m_axis_dbg** (only when CTRL.DBG_EN = 1): one beat per pixel in stream order
`01 | class[1:0] | link_left | link_up | link_wrap | 0.. | provisional label`, then the parent-table dump
`10 | label[13:0]<<16 | parent` for labels 1..n_alloc (after the wrap pass), then `11 | n_alloc` with TLAST.
Labels resolved through the dumped parent table give the final partition (`rimg_model.resolve`).

### 1.2 Registers (AXI4-Lite, 32-bit, byte addresses)

| addr | name | access | reset | meaning |
|---|---|---|---|---|
| 0x00 | VERSION | RO | 0x52494D21 | "RIM!" v2.1 (v2.0: 0x52494D20) |
| 0x04 | CTRL | RW | wrap_en 1, dbg_en 0, up_ring 1 | bit 0 WRAP_EN (azimuth-wrap merge), bit 1 DBG_EN (debug stream), bit 2 UP_RING (v2.1: per-ring up / wrap A, section 5) |
| 0x08 | H_SENSOR | RW | 865 | s16, 2 mm units (1.73 m) |
| 0x0C | Z_TOL | RW | 150 | u16, 2 mm (0.30 m): ground seed tolerance |
| 0x10 | Z_MAX_GND | RW | 600 | s16, 2 mm (1.20 m): highest ground point |
| 0x14 | TAN_ALPHA_Q10 | RW | 218 | u12, tan(12 deg) * 1024: ground chain slope |
| 0x18 / 0x1C | A_LEFT / B_LEFT | RW | 3257 / 2889 | u16 Q2.14, link constants between rings (psi = 40/31 deg, theta = 10 deg) |
| 0x20 / 0x24 | A_UP / B_UP | RW | 2989 / 2889 | u16 Q2.14, between azimuth columns and across the wrap (psi = 360/1024 deg); A_UP used only when CTRL.UP_RING = 0 |
| 0x28 | N_MIN | RW | 8 | u20, minimum point count of an emitted object |
| 0x2C | FRAME_COUNT | RO | 0 | footers sent |
| 0x30 / 0x34 / 0x38 | LAST_NOBJ / LAST_NALLOC / LAST_STALL | RO | 0 | of the last frame |
| 0x3C | STATUS | W1C | 0 | bit 0 overflow, bit 1 SOF error, bit 2 EOL error (sticky) |
| 0x40 | KERB_H | RW | 75 | u16, 2 mm (0.15 m): largest \|d_z\| of a kerb step (v2.1, section 4) |
| 0x44 | KERB_DRHO | RW | 400 | u16, 2 mm (0.8 m): largest d_rho of a kerb step; 0 switches the kerb rule off |
| 0x48 | KERB_DRHO_MIN | RW | 75 | u16, 2 mm (0.15 m): smallest d_rho of a kerb step |

Address bits [1:0] are ignored; unmapped reads return 0; writes to RO or unmapped addresses are ignored;
BRESP / RRESP are always OKAY; WSTRB is honoured per byte. AW and W may arrive in either order.

## 2. LiDAR simulator (`golden/lidar_sim.py`)

Fixed seeds, numpy only, no downloads. Sensor: 32 rings evenly spaced from -25 to +15 deg, 1024 azimuth steps,
mounted at 1.73 m, range noise sigma 2 cm, 3 % dropout, maximum range 100 m, range quantised to 2 mm.
Scene: sloped ground (|slope| <= 1.5 %) with a kerb (raised sidewalk on one side), cars (oriented boxes),
pedestrians (small boxes), poles and trees (cylinders; a tree = trunk + crown with one id), walls.
Per-pixel ground truth: `gt_ground` (ray hit ground or kerb) and `gt_obj` (object id). Dropped pixels keep their
ground truth but have range 0.

## 3. Input stream and geometry (`rtl/v2/rimg_fe.sv`)

### 3.1 Transposed AXI4-Stream video
One stream row = one azimuth column of `RINGS` beats (ring 0 first, TLAST on ring RINGS-1), `COLS` rows per frame,
TUSER = SOF on column 0 / ring 0. `TDATA = {intensity[7:0], range[15:0]}`, range in 2 mm units, 0 = no return.
Intensity is carried but unused.

### 3.2 Geometry ROMs and coordinates
Per ring: Q1.15 (cos, sin) of the elevation (combinational case ROM). Per azimuth column: 1024 x Q1.15 (cos, sin)
(registered EBR ROM). With r the range in 2 mm units:
```
rho = (r * cos_el) >> 15            z = ((r * sin_el) >>> 15) + H_SENSOR        (2 mm units)
rho_cm = (rho * 6554) >> 15         z_cm = (z * 6554) >> 15                      (6554 = 0.2 in Q0.15)
x_cm = (rho_cm * cos_az) >>> 15     y_cm = (rho_cm * sin_az) >>> 15              (s16)
```

### 3.3 Framing errors
Framing is taken from internal counters. A TUSER or TLAST that disagrees with them sets the sticky STATUS bit
(SOF / EOL error) and is otherwise ignored: no resynchronisation, the data path follows the counters.

## 4. Ground segmentation (per column, sequential along the rings)
Class per pixel: 0 invalid (range 0), 1 ground, 2 obstacle.
* **Seed**: the first valid ring with |z| <= Z_TOL is ground. Valid rings below the seed are obstacles.
* **Chain**: after the seed, a valid pixel is ground iff, relative to the previous ground pixel (rho_g, z_g):
  `rho > rho_g` and `|z - z_g| * 1024 <= rho*TAN_ALPHA_Q10 - rho_g*TAN_ALPHA_Q10` and `z <= Z_MAX_GND`.
  (Equivalent to |d_z|*1024 <= d_rho*TAN_ALPHA_Q10, evaluated without a multiply in the loop.)
  Invalid pixels do not break the chain. Every other valid pixel is an obstacle.
* **Kerb step (v2.1)**: a valid pixel that fails the slope test is still ground when, relative to the previous
  ground pixel, `KERB_DRHO_MIN <= d_rho <= KERB_DRHO`, `d_rho > 0`, `|d_z| <= KERB_H` and `z <= Z_MAX_GND`, **unless the
  previous ground pixel was itself accepted by this kerb rule alone** (so the rule cannot climb a vertical face one ring
  at a time). KERB_DRHO = 0 switches the rule off. Registers in section 1.2; the reset values were chosen on dev seeds
  (`scripts/v2_tune_kerb.py`, `reports/v2/tune_kerb.json`; the rule's two ground floors 0.992 / 0.984 are the v2.0
  test-seed values, and since BUG-25 the rule compares exact ratios, which moved the choice from 75 / 250 / 50 to
  75 / 400 / 75); before / after on the test seeds:
  `reports/v2/kerb_eval.json` and `reports/v2/quality.md`.
* Implementation (exact): with P = z*1024 - rho*TAN_ALPHA_Q10 and Q = z*1024 + rho*TAN_ALPHA_Q10 the slope test is
  `P <= P_g && Q >= Q_g`; P, Q, the seed test and the height cap are computed one stage before the recurrence.
  Since v2.1 (timing, item 1) a further stage (SC) evaluates the slope and kerb tests of each pixel against both
  possible bases, the stored ground pixel and the pixel being decided in the same cycle, so the recurrence itself is
  a 2:1 select on the previous decision; the classification is unchanged (bit-exact model untouched).

## 5. Link criterion (atan-free Bogoslavskyi test)
Neighbours: *left* = previous ring in the same column, *up* = same ring in the previous column, *wrap* = same ring,
column COLS-1 and column 0 (only when WRAP_EN). A link exists only between two obstacle pixels and iff
```
min(r1, r2) * A > max(r1, r2) * B           A = round(2^14 (sin psi + tan theta cos psi)),  B = round(2^14 tan theta)
```
with per-direction A and B (Q2.14 registers). Derivation in README "Link criterion without atan"; the
fixed-vs-float flip count is measured in `reports/v2/quality.md`.

**psi for up / wrap neighbours (v2.1: exact per ring).** The angle between two beams of the same ring in
neighbouring columns is psi = arccos(cos^2(el) cos(d_az) + sin^2(el)) ~= d_az cos(el), up to 9.4 % smaller than the
azimuth step on the -25 deg ring. Since v2.1 the up / wrap test uses a per-ring A from the generated case ROM
`rimg_aup_rom` (32 x Q2.14, theta = 10 deg, written by `golden/rimg_model.py write_roms()` with the ring ROM) when
**CTRL.UP_RING = 1 (reset value)**; B_UP (= tan theta, independent of psi) stays a register. CTRL.UP_RING = 0 restores
the v2.0 behaviour (one A_UP register for every ring, psi = azimuth step), which is also the way to use another theta
for up / wrap. With UP_RING = 1 the A_UP register is not used, and B_UP should stay tan(10 deg) (2889) to match the
ROM. The independent golden (`golden/rimg_bfs.py`) derives its own per-ring constants from the dot product of the two
beam directions. Left neighbours (between rings) use the exact ring spacing 40/31 deg. Before / after numbers:
`reports/v2/quality.md` (fixed-vs-float section) and `reports/v2/psi_check.json`.

## 6. Connected components (`rtl/v2/cca_link_core.sv`)
4-neighbour, link-gated union-find over the stream (row = column y, x = ring):
* `left = (x > 0 && link_left) ? D : 0` (D = label of the previous pixel), `up = (y > 0 && link_up) ? root(LB[x]) : 0`
  (LB = line buffer of provisional labels). Both non-zero and different: union, `MT[hi] = lo`, `FT[lo] = merge`,
  label lo. One non-zero: that label. None: allocate the next label (`MT[L] = L`).
* `root(LB[x])` comes from a one-entry cache; a miss runs a find (first-hop path compression when the path has >= 2
  hops) **before** the pixel is accepted (TREADY low).
* Features per label: count, ring min/max, column min/max, x/y/z min/max, x/y/z sums. Consecutive left-linked
  pixels accumulate into a run record that is flushed into FT[root] with a 3-cycle read-modify-write.
* Every merge is a read-modify-write that stalls the input via TREADY. Cycle costs (exact in the model,
  footer STALL_CYCLES): find = hops + 3, union = 4, flush = 3, end of row = 1.

## 7. End of frame
1. **Azimuth wrap merge** (WRAP_EN): for x = 0..RINGS-1, if the last column's pixel has link_wrap, union
   root(LB0[x]) (column 0 labels, saved) with root(LB[x]) (last column).
2. Parent-table dump on m_axis_dbg (DBG_EN).
3. Scan labels 1..n_alloc: every root with count >= N_MIN is emitted (8 beats); smaller roots are counted as
   filtered (number and points in the footer).
4. Footer (section 1.1); FRAME_COUNT, LAST_* and STATUS.overflow update.

**Overflow (more fragments than MAX_LABELS-1).** When a pixel needs a new label and all MAX_LABELS-1 labels are
in use, the pixel is **dropped**: label 0, no features, no links through it (later pixels cannot join it). The
frame completes normally; already allocated labels keep merging; the footer counts dropped pixels and sets the
overflow bit, STATUS.overflow is set (sticky, W1C). The resulting partition of the labelled pixels is a
*refinement* of the true partition (verified), and the invariant
`object points + filtered points + dropped pixels == obstacle pixels` holds. The next frame is unaffected.

## 8. Implementation targets
Lattice ECP5 LFE5U-85F-6 (yosys + nextpnr-ecp5): >= 75 MHz on 5 seeds without `--timing-allow-fail`; 100 MHz is a
target, reported honestly (`reports/v2/ppa.md`). xc7z020: yosys estimate here; Vivado TCL written but not run.

## 9. Quality metrics (`scripts/v2_quality.py`, RTL output vs simulator ground truth)
Test seeds 500..549; TAN_ALPHA was chosen on separate dev seeds 1000..1009 (`scripts/v2_tune_ground.py`).
* ground precision / recall over valid pixels: predicted class 1 vs gt_ground. Gate: both >= 0.95.
* object recall at IoU >= 0.5: GT objects with >= N_MIN valid returns; IoU of pixel sets; RTL clusters =
  provisional labels resolved by the RTL parent-table dump, kept if the root was emitted.
* cluster precision at IoU >= 0.5; per-class recall.
* over-segmentation: GT objects covered by >= 2 clusters each holding >= max(N_MIN, 10 %) of the object's pixels.
* under-segmentation: clusters holding >= 2 GT objects, each >= max(N_MIN, 10 % of the cluster).
* fixed-vs-float flips: Q2.14 test vs `atan2(d2 sin psi, d1 - d2 cos psi) > theta` over every neighbour pair, and the
  effect of the flips on the object count.

## 10. Verification gates
| Gate | Where |
|---|---|
| per-pixel class + link bits == independent golden, >= 20 scenes, random TVALID/TREADY | `scripts/v2_regress.py` |
| partition from the RTL parent-table dump == golden BFS (no shared code, no union-find); records sorted by (col min, ring min) == golden | `scripts/v2_regress.py` |
| stress: spiral, nested U/W, comb, checkerboard, full frame, wrap joins, > MAX_LABELS fragments | `tb/v2/stress_patterns.py` |
| invariants: boxes contain their points; point conservation | `scripts/v2_regress.py` |
| every contract-valid small link frame (core) | `scripts/v2_core_exhaustive.py` |
| quality (section 9) | `scripts/v2_quality.py` |
| formal BMC + covers of `cca_link_core` at small parameters (K1-K5) | `formal/v2/` |
| mutation >= 95 % of non-equivalent mutants killed, equivalents argued | `mutation/run_mutants_v2.py`, `mutation/equivalent_v2.md` |
| coverage: line >= 98 %, toggle >= 90 % (toggle reported, not gating); every SVA cover hit | `scripts/v2_coverage.py` |
| ECP5 P&R | `scripts/v2_ppa.sh` |

## 11. Scripts for the Vivado host (尚未執行，需在 Vivado 主機上跑)
* `scripts/vivado_host/semantickitti_compare.py`: SemanticKITTI scan -> 64 x 2048 range image -> Verilator rimg_top ->
  compare with depth_clustering labels. Downloads nothing; the user supplies the data.
* `scripts/vivado/impl_v2_xc7z020.tcl`: Vivado out-of-context implementation for xc7z020 at 100 MHz.

---

## 繁體中文摘要

v2.0 把旋轉式 LiDAR 一圈的距離影像（range image）轉成 3D 物件清單。資料流是「轉置」的 AXI4-Stream 視訊：
一列是一個方位角欄的 32 個 ring（ring 31 帶 TLAST，第 0 欄帶 SOF）。前端算出每個點的 rho、z、x、y，
逐欄做地面分割（種子 → 往上串鏈），再用不需要 atan 的 Bogoslavskyi 角度判準決定相鄰點之間的連結（link）。
新的 `cca_link_core` 沿用 v1.x 已驗證的 union-find 結構，但只沿著 link 合併；每個 label 累積點數、ring／欄範圍、
x/y/z 範圍與總和。畫面結束時先合併跨越方位角 0/360 度接縫的物件，再輸出點數 ≥ N_MIN 的物件（每個 8 個 32-bit beat），
最後一定送出 footer。label 用完（超過 MAX_LABELS−1 個片段）時，新片段的點會被丟棄並計數、設定 overflow 旗標；
已標記點的分割是真實分割的細分（refinement），點數守恆照樣成立，下一張畫面不受影響。
