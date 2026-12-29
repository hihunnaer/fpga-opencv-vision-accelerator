# Formal verification of cca_core / eof_scanner (SymbiYosys)

Formal build: `MAX_W = 6`, `MAX_LABELS = 16` (plus `MAX_LABELS = 8` / `4` variants where label overflow is
reachable). Tools: Yosys 0.33, SymbiYosys (`tools/sby`), engines **`abc pdr`** and **`smtbmc z3`** only.
One command runs everything and writes `reports/formal.json`, `reports/formal.md` and `reports/formal/`
(VCD traces + ASCII decodes):

    formal/run_formal.sh            # all default tasks, 4 in parallel, ~35-40 min wall on 4 free CPUs
    formal/run_formal.sh c1a_cover  # selected tasks only (only those are reported)

## Files

| File | Purpose |
|---|---|
| `ccl_formal.sv` | harness: instantiates `cca_core` (which contains `eof_scanner`), drives a legal pixel stream, parses the record stream, holds all properties (selected by defines) |
| `*.sby` | one task per property group / variant (see the table in `reports/formal.md`) |
| `run_formal.sh` | runs the tasks with per-task wall-clock budgets, then `collect.py` |
| `collect.py` | parses sby logs into `reports/formal.{json,md}`; reports only tasks run in this invocation and hashes each task's own `src/` copy |
| `decode_trace.py` | VCD -> ASCII frame(s) + per-cycle event log (FSM state, MT writes, finds, unions, record beats) |
| `frame_depth.py` | worst-case frame length from the golden model's cycle model -> required BMC depth |

## RTL edits (formal-only, `ifdef FORMAL`)

Yosys 0.33 has no hierarchical references, so internal state is observed through **formal-only output ports**.
Only `ifdef FORMAL` code was added; functional logic is unchanged (`python tb/core/run_core.py 300 1 256` after
`rm -rf build/core_*`: `mismatches=0 stall_mismatches=0`).

* `rtl/cca_core.sv`: ports `f_st[4:0]`, `f_A..f_D`, `f_next_label`, MT write/read port (`f_mt_we/wa/wd/re/ra/q`),
  FT write/read enables+addresses (`f_ft_we/wa/re/ra`), LB enables+addresses (`f_lb_we/wa/re/ra`), find unit
  (`f_f_cur/f_orig/f_q/f_dep`), `f_u_lo/u_hi/fl_root`, `f_started/pixdone/overflow/aborted`,
  `f_do_union/ovf_now/acc/acca`, and the scanner's ports forwarded (`f_sc_*`, `f_sc_start`).
* `rtl/eof_scanner.sv`: ports `f_st`, `f_emit`, `f_l`, `f_n`, `f_disc`.

## Environment (harness)

* Reset is asserted in cycle 0 only (`init_done` register); RAMs are **not** initialised (arbitrary initial content).
* Frame geometry `cfg_w x cfg_h` is chosen freely (1..`WMAX` x 1..`HMAX`) while no frame is open and is held
  until the frame ends; `i_eol` = (x == W-1), `i_eof` = last pixel, generated from the harness' own counters.
* `i_valid`, `i_bit`, `i_abort` (abort beats at any time), `r_ready`, `cfg_min_area` are free unless a define
  restricts them (`VALID_ONE`, `NO_ABORT`, `R_READY_ONE`, `MIN_AREA_ZERO`, `FRAME_ANYCONST`, `FRAME_PAT`).
* A new frame may start in the `frame_done` cycle (the core is ready again in that cycle). (A first version of the
  harness missed this; P4 found it immediately: it was a harness bug, not an RTL bug.)
* `FRAME_PAT` (+ `FRAME_PAT2` for the second and later frames) drives a fixed image: used for directed covers and for
  the complete-frame-depth BMC runs where the symbolic search is too slow for z3.

## Properties (mirror of `tb/sva/ccl_sva.sv`)

Clocked immediate assertions in `always @(posedge clk)`. Note: Yosys registers the enable of clocked checks, so a
violation/cover sampled in cycle k is reported by sby at step k+1.

* **P1** (`CHECK_P1`): every MT write in the pixel phase has `wd <= wa` and `wd != 0`; scanner MT writes only clear;
  for a tracked label `trk` (`(* anyconst *)`, shadow `sh_mt` of `MT[trk]` built from the MT write port): allocated =>
  `1 <= MT[trk] <= trk`; `1 <= next_label <= MAX_LABELS`.
* **P2** (`CHECK_P2`): FT writes in the pixel phase go to roots (`ft_wa == trk` => `MT[trk] == trk`, a same-cycle MT
  write wins) and to allocated labels; window registers A..D are allocated and, if equal to `trk`, roots, while the
  core waits for a pixel; a union writes `MT[hi] = lo` with both roots.
* **AUX** (with P1+P2 in `p12_*`): find unit `0 < f_cur <= f_orig < next_label`, `f_q <= f_cur`, `f_q == MT[f_cur]`,
  RAM output consistency of the speculative chase, union registers `0 < lo < hi < next_label`, legal FSM encoding.
* **P3** (`CHECK_P3`): with MIN_AREA = 0, at the marker's last beat: sum of record beat 3 (area) == number of
  foreground pixels accepted in the frame, for frames without overflow/abort; the M1 abort flag equals the harness'
  own abort knowledge.
* **P4** (`CHECK_P4`): (a) `r_valid && !r_ready` => next cycle `r_valid`, same `r_data`, same `r_last`;
  (b) exactly one marker per frame: a marker only for an open frame after its eof/abort was accepted, no new frame
  before the previous marker, `frame_done` exactly 2 cycles after the marker, drain bounded (<120 free cycles);
  (c) M0 tag 0xEF and `blob_count` == records seen, beat alignment 5k+2, no records when overflow/abort;
  (d) no record twice: emitted labels strictly increase within a frame, tracked root emitted at most once,
  scanner label in 1..n, discard => no emit, start only when idle; (e) `i_ready = 0` while scanning and from the
  eof/abort accept until `frame_done`; (f) harness and DUT agree on accepts; (g) `sdp_ram` is `(* no_rw_check *)`:
  no RAM is read and written at the same address in one cycle (MT, FT, LB); (h) M1 overflow flag == an allocation
  was refused in the frame, and then `labels_used == MAX_LABELS-1`.
* **C1** covers: C1a = a find of depth >= 2 that ends in the first-hop compression write (MT chain l -> p -> root,
  three labels: the shortest chain that exercises compression, which is what the spec's ">= 2 hops" rule is about);
  C1b = a find of depth >= 3 (MT chain l -> p -> q -> root).
* Overflow covers (`COVER_OVF`): a refused allocation, and a marker with the overflow flag; `COVER_TWO`: second marker.

## Why these engines / settings

* z3 4.8.12 (apt) does not return even on a 1-step query of this design with smtbmc's default
  uninterpreted-function encoding; `smtbmc --unroll z3` fixes that. `flatten; memory_map` (RAMs as flip-flops)
  is ~3x faster than SMT arrays, and `--nopresat` saves the separate assumption checks.
* Even so, BMC with fully free inputs costs ~5-45 s per step beyond step ~15 on this machine (several seconds per
  step even for 4x4 frames), so complete-frame depth (93) is reached only with a directed frame. The unbounded
  attempts use `abc pdr` (bit-level, much faster per frame); a PDR run that hits its budget is reported as
  inconclusive with the frame it reached (no counterexample of that length exists).
* k-induction with `smtbmc` cannot close P1/P2: the properties need "MT[l] <= l for **all** l" (find chases read
  arbitrary labels), and without hierarchical references the harness cannot tie its shadow to the RAM contents.
  PDR sees the mapped RAM bits directly.
* `MIN_AREA_ZERO` in P1/P2: `min_area` only decides which already-scanned roots are emitted (scan timing); it does not
  influence any pixel-phase MT/FT write, and fixing it removes FT contents from the cone of influence.

## Required BMC depth (one complete 4x4 frame with stalls and its scan)

`frame_depth.py` (golden-model cycle model: union 4, flush 3, find depth+3, row prep 4 + finds; scanner 2 cycles per
label + 5 per blob + 2 marker beats) over all 2^16 4x4 frames: worst case

    #..#
    ..#.
    ##..      stall_cycles = 47, 4 labels, 3 blobs
    .#.#      first pixel at step 1, marker accepted at step 92, frame_done at step 94

=> **depth >= 93** (94 with the registered check), plus one step per back-pressure cycle. `c4_worst` confirms the
formula on the RTL (marker cover reported at step 93 = cycle 92 + 1). Other sizes: 3x3: 66, 4x3: 69, 3x4: 85.

## C1: decoded cover trace (C1a)

Directed 6x4 frame (depth >= 2 finds need W = 6 and >= 4 rows; none exist in any frame up to 4x4 or 3x6 —
exhaustive over the golden model; and no depth >= 3 find appeared in >600k random 6x6 frames):

    .....#
    ...#.#
    .#####
    .#####

Trace (`reports/formal/c1a_cover_trace0.vcd`, full decode in `reports/formal/c1a_cover_trace0.txt`):

    step  6: accept px(5,0)=1 MT[1]<=1                 label 1
    step 17: accept px(3,1)=1 MT[2]<=2                 label 2
    step 34: accept px(1,2)=1 MT[3]<=3                 label 3 (LB[1] of row 2 := 3)
    step 38: accept px(2,2)=1 -> UN1: MT[3]<=2         union 3 -> 2   (chain 3 -> 2)
    step 47: accept px(4,2)=1 -> UN1: MT[2]<=1         union 2 -> 1   (chain 3 -> 2 -> 1)
    step 56..59: row prep of row 3 (rawB = LB[0] = 0, rawC = LB[1] = 3)
    step 60: FRD  read MT[3]
    step 62: FCHK cur=3 q=2 dep=0                      hop 3 -> 2
    step 63: FCHK cur=2 q=1 dep=1                      hop 2 -> 1
    step 64: FCHK cur=1 q=1 dep=2  MT[3]<=1            root found, first-hop compression
    (cover reported at step 65)

C1b (depth >= 3) is searched symbolically by `c1b_pdr` (see `reports/formal.md` for its result).

## Overflow and two consecutive frames

With `MAX_LABELS = 16`, at most 9 labels can ever be allocated in a <=6x6 frame (allocating pixels are never
8-adjacent: one per 2x2 block), so `lab_full` / `ovf_now` / the overflow discard are unreachable in the formal
build and P3's "no overflow" precondition is vacuous there. The `ML=8` and `ML=4` variants make overflow reachable:

* `ovf8_cover` / `ovf8_bmc` (MAX_LABELS = 8, capacity 7), frame `#.#.#. / ...... / #.#.#. / ...... / #.#.#.`:
  labels 1..7 allocated, px(2,4) and px(4,4) refused (`ovf_now`, cover at step 83), no records, marker
  M0 = `0xef000000` (blob_count 0), M1 = `0x00070001` (labels_used 7, overflow 1) at step 101/102 (cover 103).
  P1-P4 asserted over the whole frame + scan (depth 108): PASS.
* `two4_cover` / `two4_bmc` (MAX_LABELS = 4): frame 1 `#.#. / .... / #.#.` overflows (M1 = `0x00030001`);
  the scanner clears MT/FT, frame 2 `#.#. / .#.. / ...#` starts in the `frame_done` cycle (step 46), has a union
  (MT[2] <= 1, step 68) and emits exactly two records
  `{0,0} {h2,w3} area3 sx3 sy1` and `{y2,x3} {1,1} area1 sx3 sy2`, then M0 = `0xef010002` (frame_id 1,
  blob_count 2), M1 = `0x00030000`; second marker cover at step 110. P1-P4 (P3 checked on frame 2) to depth 116: PASS.

## Result summary (see `reports/formal.md` for the generated table)

* No assertion failed anywhere; no RTL bug found. (One harness bug was found and fixed: frames may start in the
  `frame_done` cycle.)
* Unbounded proofs: **not obtained**. `abc pdr` on P1, P1+P2(+aux), P1+P2(+aux, ML=4), P4 and C1b did not converge in the
  15/10-minute budgets; each is reported as inconclusive with the bound it established (no counterexample within
  22-33 steps from reset with a fully free environment).
* Complete-frame depth: P3+P4 on the worst-case 4x4 frame with every back-pressure pattern to depth 94 (needs 93):
  PASS; overflow frame (ML=8) and two consecutive frames (ML=4) with P1-P4: PASS.
* C1a (depth-2 find + compression) covered; C1b (depth >= 3) not reached (PDR bound 16, and no random 6x6 frame
  produced one in the golden model: likely unreachable at MAX_W = 6, not proven).
* `c4_worst` reaches the worst-case marker at step 93 = 92 + 1, validating `frame_depth.py` (MIN_AREA = 0; with
  MIN_AREA free the solver skips the records and reaches the marker at step 78 = 77 + 1, also as the formula predicts).
