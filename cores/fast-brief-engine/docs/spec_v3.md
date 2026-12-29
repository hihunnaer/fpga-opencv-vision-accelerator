# fast-brief-engine v3 contract: brute-force Hamming matcher (cv2.BFMatcher-exact)

v1 (`docs/spec.md`, `fbe_top`, `fbe_match`) and v2 (`docs/spec_v2.md`, `fbe_top_v2`) stay unchanged; all their gates
keep passing. v3 adds a generic matching engine `fbe_bfm` and a top `fbe_top_v3` = `fbe_top_v2` + adapter + `fbe_bfm`.
Coding rules: spec.md section 0 (Yosys 0.33 / Icarus 12 / Verilator 5.020 subset, simple dual-port RAMs only).

## 0. Reference semantics (cv2.BFMatcher(NORM_HAMMING), measured on opencv-python-headless 5.1.0)
Descriptors are 256-bit (32 bytes; byte b = bits [8b+7:8b] of the 256-bit word, i.e. word w = bytes 8w..8w+7
little-endian, as v1/v2 `words_to_bytes`). Query set Q (N descriptors, index i = arrival order), train set T
(M descriptors, index j = arrival order). d(i,j) = popcount(Q_i xor T_j) in 0..256.
* **match:** for every i (M >= 1): j* = argmin_j d(i,j), ties -> smallest j. Output ordered by i.
* **knn2:** for every i: the two smallest (d, j) pairs in lexicographic (d, j) order (stable sort). If M == 1 only one.
* **crossCheck:** f(i) = forward argmin (ties smallest j); b(j) = argmin_i d(i,j) (ties smallest i). Keep i iff
  b(f(i)) == i. Output ordered by i.
* **ratio test (stretch 1):** pass iff a second neighbour exists AND `den*d1 < num*d2` (integer, d1 best, d2 second;
  with M == 1 the test fails, as the usual Python idiom `len(m) == 2 and m[0].distance < r*m[1].distance`). CSR num/den,
  8-bit each. Equivalent to Python `d1 < (num/den)*d2` (double) for all d1, d2 in [0,256] and r in
  {0.5,0.6,0.65,0.7,0.75,0.8,0.85,0.9} (checked exhaustively in the golden self-test).
* M == 0 or N == 0: no match records (cv2 returns empty lists); the footer is still emitted.

Golden: `model/bfm_golden.py` (`ham`, `match`, `knn`, `cross`, `ratio_pass`, `bfm_frame` = expected beats), checked
against cv2.BFMatcher by `model/check_bfm_golden.py` (>= 1000 random cases with heavy ties / duplicates / N or M = 1,
plus real descriptors from the v2 golden pipeline and cv2.ORB on synthetic rotated/scaled pairs).

## 1. Engine `rtl/fbe_bfm.sv`
Parameters: `LANES` P in {1, 4, 16} (power of 2), `MAX_T` (train capacity, default 1024), `MAX_Q` (query capacity for
crossCheck, default 1024).
* **Train store:** M x 256 bit in BRAM, lane-banked (train j in lane j % P). Two banks (ping-pong) so the
  integration top can load the next train set while the current one is queried.
* **Datapath:** per clock P (query, train) pairs: XOR + pipelined popcount adder tree, then a pipelined top-2 reduction
  tree; all comparisons strict `<` on (d) with lower-index preference built into the tree, so ties always resolve to
  the smallest index (= stable-sort semantics).
* **Single-pass crossCheck:** while query i is processed, every pair (i, j) also updates a per-train table
  `bq[j] = (dist, query index)` with strict `<` (queries arrive in increasing i, so ties keep the smallest i).
  Forward results (i, f(i), d, second) are buffered (MAX_Q entries). After the last query, the buffer is replayed and a
  record is emitted iff `bq[f(i)].idx == i`. No second pass over descriptors, no N x M matrix.
  Read-modify-write hazards on `bq` (same j revisited within the pipeline depth when M/P is small) must be handled
  (forwarding or stall), and proven/tested with M < P * pipeline depth.
* **Modes (CSR):** 0 = match, 1 = knn2, 2 = crossCheck; ratio enable + num/den.
* **Interfaces:** AXI4-Stream in (train descriptors, query descriptors; 64-bit, 4 beats per descriptor, tlast ends a set),
  AXI4-Stream out (64-bit records + footer, tlast on the footer), AXI-Lite-style CSR. Overflow beyond MAX_T / MAX_Q is
  not stored and is counted in the footer.
* **Record (exact layout fixed in the RTL header comment and in `bfm_golden.py`):** query_idx, train_idx (best),
  dist (best), optional second (train_idx2, dist2, valid2), ratio-pass flag.
* **Footer:** record count, mode, N, M, overflow flags, cycle count for the set (saturating).

### 1.1 Implementation details fixed by `fbe_bfm` (normative: header comment of `rtl/fbe_bfm.sv`)
* Two AXI4-Stream inputs: `s_t_axis` (train, always written into bank `st_wbank`) and `s_q_axis` (queries,
  always matched against `~st_wbank`). Framing: 4 beats per descriptor; tlast on word 3 ends the set after that
  descriptor, tlast on word 0 is a terminator beat (data ignored; empty set = one terminator beat), tlast on word
  1 or 2 drops the partial descriptor and sets the footer `fmt` flag.
* Bank swap: `swap_req` pulse or train tlast with `cfg_auto_swap`; it executes when no query set is in progress and
  no train set is half loaded, and blocks the start of new train/query sets while pending.
* CSR = plain register ports (`cfg_mode`, `cfg_ratio_en`, `cfg_num`, `cfg_den`, `cfg_auto_swap`, `swap_req`), sampled
  at the first beat of each query set (auto swap: at the train tlast).
* Queries beyond `MAX_Q` are dropped in every mode (not only crossCheck) and flagged `q_ovf`; N = min(n, MAX_Q).
* Record `[63:60]=3 | [59] pass | [58] valid2 | [57:49] d2 | [48:39] j2 | [38:30] d1 | [29:20] j1 | [19:10] 0 | [9:0] i`;
  footer `[63:60]=F | [59:58] mode | [57] ratio_en | [56] t_ovf | [55] q_ovf | [54] fmt | [53:43] count | [42:32] N |
  [31:21] M | [20:0] cycles`. Mode 0 reports valid2 = j2 = d2 = 0 (match); mode 1/2 report the second neighbour.
  `pass` is always the integer ratio test on the true second neighbour; `ratio_en` filters records (in crossCheck
  after the crossCheck filter, which itself uses the full distance matrix). Mode 3 behaves as 2.
* crossCheck RMW hazard: handled by construction (stall): a query occupies at least 4 issue clocks (= the input
  rate of 4 beats per query), the bq read for a row happens 5 clocks after issue and its write at the end of clock 7,
  so a row is never re-read while a write to it is pending (simulation assertion; tested for every M = 1..2*P*D).
* Throughput: max(4, ceil(M/P)) clocks per query, queries back to back; crossCheck adds N + ~6 clocks of replay.

## 2. Top `rtl/fbe_top_v3.sv`
`fbe_top_v2` output -> adapter -> `fbe_bfm`. The adapter keeps only records with `valid = 1`, numbers them in stream
order (that order defines i / j; levels are interleaved as the v2 stream delivers them), and in sequence mode writes
frame k's descriptors as queries against frame k-1's train bank while also loading them into the other bank as the
train set for frame k+1. The output stream carries the v2 keypoint records (so the host knows x, y, level of every
index) followed by the match records and footer of that frame pair, or a separate match stream (implementation
choice, documented).

### 2.1 Implementation fixed by `fbe_top_v3` (normative: header comments of `rtl/fbe_top_v3.sv`, `fbe_v3_adapter.sv`, `fbe_v3_regs.sv`)
* **Build:** `fbe_top_v3 #(NLEV = 2, LANES = 4, MAX_T = MAX_Q = 1024, MQ_DEPTH = 1024)` (LANES = 8 fits, 174 DP16KD, but misses
  75 MHz at -6, so the fallback LANES = 4 is the gated build; see `build/reports/synth_v3.md`); v1/v2 RTL unchanged
  (`fbe_top_v2` is instantiated as is). LANES = 16 does not fit next to v2 (128 DP16KD of train store alone); the
  P = 16 figures of G5 come from the standalone `fbe_bfm` build.
* **Ports:** identical to `fbe_top_v2` (8-bit AXIS video in, 64-bit AXIS out, 8-bit-address AXI-Lite, `irq_frame_done`).
* **Output stream, one TLAST per frame:** (1) the v2 beats of the frame unchanged except TLAST = 0 (records of all
  levels, valid and invalid, then NLEV footers F/E in level order); (2) the matcher records (tag 3, `fbe_bfm`
  format, increasing i); (3) the matcher footer (tag F), TLAST = 1. A parser splits after the NLEV-th v2 footer.
  i = rank of a valid v2 record of this frame in stream order, j = the same rank in the previous frame.
  `irq_frame_done` pulses one clock after the TLAST beat is accepted.
* **Adapter (sequence mode, `cfg_auto_swap` = 1):** every descriptor word of a valid record is presented to both
  `fbe_bfm` inputs and popped only when both accept it in the same clock; the frame end (v2 TLAST) becomes a
  terminator beat (tlast on word position 0). So the first query beat of set k is accepted no later than the train
  tlast of set k. After reset both banks are empty: frame 0 is matched against an empty train set (footer only).
* **Output ordering / buffering:** v2 beats are forwarded (state V2) while the matcher works on them; its records go
  to a 1024 x 65 match FIFO which is drained after the frame's v2 TLAST (state M) until the matcher footer. Records
  per frame <= 1024 + 1 footer <= match FIFO + `fbe_bfm`'s 16-entry FIFO, so the matcher never back-pressures the
  adapter while the v2 frame is being forwarded (no deadlock).
* **CSR** (`fbe_v3_regs`: AXI-Lite splitter, 0x00..0x7F forwarded to the unchanged `fbe_v2_regs`):
  0x80 V3_ID = 0x46424533 "FBE3" (RO); 0x84 MCTRL: [1:0] MODE (0 match, 1 knn2, 2/3 crossCheck), [2] RATIO_EN,
  [3] RESTART (write 1: the next frame is matched against an empty train set; reads 1 while pending), [4] ABORT_FLUSH;
  0x88 RATIO: [7:0] NUM (reset 4), [15:8] DEN (reset 5); 0x8C MINFO = {LANES[31:22], MAX_T[21:11], MAX_Q[10:0]} (RO);
  0x90 / 0x94 MFTR_LO / MFTR_HI = last matcher footer (RO); 0x98 MFRAMES (RO); 0x9C MSTAT = {cfg FIFO count [6:4],
  bfm busy [2], swap pending [1], write bank [0]} (RO); 0xA0..0xFF unmapped (read 0).
  The matcher config is captured into a 4-entry per-frame FIFO when the frame's SOF beat (tuser = 1) is accepted on
  s_axis (every accepted tuser beat becomes exactly one v2 frame), i.e. config written before a frame's SOF applies
  to that frame (as the v2 registers); s_axis_tready is held low while 4 frames are in flight.
* **Errors / abort / reset (policy, golden: `model/fbe_golden_v3.py`):**
  * aborted v2 frame (E footers; its body is a golden prefix per level): its VALID records are the frame's query set
    (matched against the previous frame, records + footer emitted normally) and, by default, the train set of the
    next frame. MCTRL.ABORT_FLUSH = 1: the next frame is matched against an empty set instead (a train-only
    terminator is injected after the aborted frame's set);
  * ERR_CFG frame (E footers, no records): empty query set (footer only); the next frame's train set is empty;
  * `rst_n`: everything is cleared (both banks empty), the next frame is matched against an empty set;
  * MCTRL.RESTART: like a reset of the sequence for the next frame only (train-only terminator before its set).
* **Status registers vs. stream:** the v2 registers (FRAME_CNT, KP_*, per level) update at the v2 frame end, which
  can run ahead of the v3 output by one frame (v2 continues with frame k+1 while frame k's matcher records drain);
  MFTR / MFRAMES update when the matcher footer enters the output.
* **Timing (G5, `build/reports/synth_v3.md`):** standalone `fbe_bfm` LANES=16 meets 75 MHz at -6 and -8 on seeds 1, 2, 3.
  The integrated top (LANES=4) meets 75 MHz at -8 on seeds 1, 2, 3 but NOT at -6 (best 74.37 MHz, worst 52.80 MHz over
  3 seeds; routing-dominated paths in fbe_top_v2's output arbiter, fbe_bfm's issue/credit logic, the adapter FIFO), so
  its -6 runs are gated at a declared 50 MHz (still without `--timing-allow-fail`). Timing changes made for v3:
  fbe_bfm assembly registers load on tvalid, registered-ready skids (`fbe_v3_skid`) in front of the output mux, match
  FIFO `fbe_v3_fifo` (block RAM read every clock).
* **Gates:** `tb/sys_v3/regress_v3.py` -> `build/reports/v3_{e2e,stalls,errors,capacity}.json`; P&R
  `syn/synth_v3.sh` -> `build/reports/synth_v3.{json,md}` (top_v3 and fbe_bfm LANES=16, -6/-8 x seeds 1, 2, 3).

## 3. Gates (v3)
* G1 golden vs cv2.BFMatcher: >= 1000 random cases + real ORB/v2 descriptors; match, knn2, crossCheck: 0 mismatches.
* G2 RTL engine vs golden: Verilator, >= 1000 cases, N, M random up to >= 1024, P in {1, 4, 16}, random back-pressure on
  input and output; bit-exact records and footers.
* G3 formal (sby): on small N, M: single-pass crossCheck == two-pass definition; ties always pick the smallest index.
* G4 end-to-end: synthetic image pairs through `fbe_top_v3`; match list == cv2.BFMatcher on the same descriptors;
  correct-match rate under the known homography reported.
* G5 ECP5-85F P&R at P = 16, >= 3 seeds, no `--timing-allow-fail`, per-seed Fmax / LUT / BRAM; throughput
  (pairs/s and frame pairs/s at 500 x 500).
* G6 all v2.0 gates; G7 clean-room `make all`.
