# Formal verification results (stretch 3)

> Archived verification record. See [current checks](../PUBLIC_STATUS.md) for tests completed after the signed-clamp correction.

Compiled from `build/formal/run/results.tsv` of `make formal` (`formal/run_formal.sh`, `J=3`
tasks in parallel on 4 vCPU). What each proof means, configurations and limitations:
[docs/formal.md](../docs/formal.md).

* Run: full run (wall time 3031 s = 51 min, `-j 3`; other exploratory solver processes were
  running on the same machine, so times are pessimistic). The `peak reach_*` and `peak mut_*` rows
  come from a re-run of just those tasks (`ONLY='^peak_(reach|mut)_' formal/run_formal.sh`, 54 s)
  after a fix of the script's witness check (it compared against the wrong source line) and a
  comment-only edit of `fv_peak.sv` that shifted the line numbers; their sby outcomes were the same
  in the full run. Every other row is from the full run.
* **PASS** with `abc pdr` = unbounded proof (holds for all reachable states). **PASS** with
  `abc bmc3` = no counterexample up to the stated depth. **FAIL** on a `mut_*` row = the injected
  bug was caught (counterexample trace in `build/formal/run/<job>_<task>/engine_0/`).
  **REACH** = witness trace found for a cover point.
* Overall: **all 40 tasks as expected** — every proof PASS, every mutant FAIL, every witness found.



## v2.3: full run on the v2.3 RTL — main proofs + variant proofs (F4_320, F4_pcb, nano)

`formal/run_formal.sh` (all tasks, no `--quick`) on the v2.3 RTL (registered frame-size limits in
`sd_conv3x3` / `sd_conv1x1` / `sd_maxpool2` / `sd_peak`). The run was interrupted once (machine restart) and
continued with `ONLY=<tasks without a result>`; heavy tasks ran while the variant mutation and P&R jobs shared the
4 vCPU, so times are pessimistic. The nano jobs have a 5400 s solver limit (`timeout 5400` in their .sby, 6000 s
outer), every other job 2400 s (+ 3000 s outer). A TIMEOUT row is a task that produced **no result** within its
limit; it is listed as such and not counted as proven. What the proofs mean: docs/formal.md "v2.3".

**Main configuration (45 tasks): all 45 as expected** on the v2.3 RTL, including the slow ones (`fifo prove_d16`,
`pool_chain cover`, `peak bmc_e44 / bmc_f22 / bmc_w22 / bmc_w22c1`).

**Variant proofs (65 tasks): 58 as expected** — 15 proofs PASS (3 of them unbounded: `pool_chain prove_m6w6h2/h4`,
`in_stage lanes`), 13 witnesses REACHed, 30/30 mutants FAIL (caught) — and **7 slow tasks without a result** within
the limit: `peak_npow2 bmc_m3f32`, `in_stage bmc_p16_w3h3` (40 min), `nano_peak bmc_v2f22`, `nano_conv bmc_a22e /
bmc_a22f / bmc_a32e / bmc_b42e` (90 min). Not reached in any form: `sd_fifo` DEPTH 32 (pdr and bmc to depth 70, 40 min
each; not in the suite). Two task settings were changed after a first run and are reported here with the change:
`nano_peak mut_no_bp` (2x2 with free timing gave no result in 90 min, and on a 2x2 grid the mutant cannot be
observed at all — one detection per frame, the end-of-frame state still waits — so it now runs on 3x2 with
s_valid = 1 and free m_ready; new PASS task `bmc_v2b22` in the same setting), `nano_conv mut_overwrite` (no
result on config a in 90 min; runs on config b). `nano_conv mut_no_bottom_pad` needs ~75 min on config a (slow).

### Variant tasks

| job | task | expected | result | time | first failing assertion | what |
|---|---|---|---|---|---|---|
| pool_chain | `prove_m6w6h2` | PASS | **PASS** | 230 s (3.8 min) | - | [v2.3 F4_320] A2 pool->fifo MAX_W 6 (3-entry line buffer) W6 H2 unbounded (pdr) |
| pool_chain | `prove_m6w6h4` | PASS | **PASS** | 1371 s (22.9 min) | - | [v2.3 F4_320] A2 pool->fifo MAX_W 6 W6 H4 unbounded (pdr) |
| pool_chain | `mut_pool_lbd` | FAIL | **FAIL** | 61 s | `fv_pool_chain.sv:167` | [v2.3 F4_320] mutant: pool line buffer one entry short (MAX_W 6, W 6) |
| peak_npow2 | `bmc_m3e32` | PASS | **PASS** | 55 s | - | [v2.3 F4_320] B320 peak MAX_WG 3 grid 3x2 eager narrow v2, bmc depth 55 |
| peak_npow2 | `bmc_m3e33` | PASS | **PASS** | 151 s (2.5 min) | - | [v2.3 F4_320] B320 peak MAX_WG 3 grid 3x3 eager narrow v2, bmc depth 75 |
| peak_npow2 | `bmc_m5e52` | PASS | **PASS** | 243 s (4.0 min) | - | [v2.3 F4_320] B320 peak MAX_WG 5 grid 5x2 eager narrow v2, bmc depth 90 |
| peak_npow2 | `bmc_m6e62` | PASS | **PASS** | 410 s (6.8 min) | - | [v2.3 F4_320] B320 peak MAX_WG 6 grid 6x2 eager narrow v2, bmc depth 105 |
| peak_npow2 | `bmc_m3f32` | PASS | **TIMEOUT** | 2402 s (40.0 min) | - | [v2.3 F4_320] B320 peak MAX_WG 3 grid 3x2 free valid/ready 3 classes, bmc depth 60 (v2.3: no result within 40 min) |
| peak_npow2 | `mut_md2x` | FAIL | **FAIL** | 32 s | `fv_peak.sv:356` | [v2.3 F4_320] mutant: cell memory depth 2*MAX_WG (bug S5-1), MAX_WG 3 |
| in_stage | `lanes` | PASS | **PASS** | 62 s | - | [v2.3 F4_pcb] P2 in_stage PXW16 == two PXW8 lanes, all inputs free, unbounded (pdr) |
| in_stage | `bmc_p16` | PASS | **PASS** | 617 s (10.3 min) | - | [v2.3 F4_pcb] P1 in_stage PXW16 vs contract 4.2 reference, free source, bmc depth 30 |
| in_stage | `bmc_p8` | PASS | **PASS** | 493 s (8.2 min) | - | [v2.3 all tops] P1 in_stage PXW8 vs contract 4.2 reference, free source, bmc depth 30 |
| in_stage | `bmc_p16_w3h3` | PASS | **TIMEOUT** | 2402 s (40.0 min) | - | [v2.3 F4_pcb] P1 in_stage PXW16, 3x3 frames, bmc depth 36 (v2.3: no result within 40 min) |
| in_stage | `reach_0` | REACH | **REACH** | 1 s | `(witness)` | [v2.3 F4_pcb] P1 witness: a dropped 3x2 frame closes |
| in_stage | `reach_1` | REACH | **REACH** | 1 s | `(witness)` | [v2.3 F4_pcb] P1 witness: a second clean frame closes |
| in_stage | `reach_2` | REACH | **REACH** | 1 s | `(witness)` | [v2.3 F4_pcb] P1 witness: SOF inside an open frame |
| in_stage | `reach_3` | REACH | **REACH** | 1 s | `(witness)` | [v2.3 F4_pcb] P1 witness: counters compared after 3 errors |
| in_stage | `mut_pxw_last` | FAIL | **FAIL** | 1 s | - | [v2.3 F4_pcb] mutant: TLAST from bit 8 of the slice (8-bit layout), P1 |
| in_stage | `mut_pxw_last_lanes` | FAIL | **FAIL** | 2 s | - | [v2.3 F4_pcb] mutant: TLAST from bit 8 of the slice (8-bit layout), P2 |
| in_stage | `mut_missing_eol` | FAIL | **FAIL** | 1 s | - | [v2.3 F4_pcb] mutant: missing EOL not detected (M5) |
| in_stage | `mut_fill_value` | FAIL | **FAIL** | 2 s | - | [v2.3 F4_pcb] mutant: zero fill writes 1 (M7) |
| in_stage | `mut_midsof_drop` | FAIL | **FAIL** | 1 s | - | [v2.3 F4_pcb] mutant: mid-frame SOF beat discarded (M9) |
| in_stage | `mut_junk_count` | FAIL | **FAIL** | 2 s | - | [v2.3 F4_pcb] mutant: junk after an error counted (M8) |
| in_stage | `mut_skid_overrun` | FAIL | **FAIL** | 2 s | - | [v2.3 F4_pcb] mutant: TREADY ignores a full skid register (M18) |
| in_stage | `mut_tready_reset` | FAIL | **FAIL** | 1 s | - | [v2.3 F4_pcb] mutant: TREADY high during reset (M23) |
| nano_peak | `bmc_v2e22` | PASS | **PASS** | 762 s (12.7 min) | - | [v2.3 nano] N1 nano peak NCH14 WH511 2x2 eager narrow, bmc depth 115 |
| nano_peak | `bmc_v2e32` | PASS | **PASS** | 3043 s (50.7 min) | - | [v2.3 nano] N1 nano peak NCH14 WH511 3x2 eager narrow, bmc depth 165 |
| nano_peak | `bmc_v1e22` | PASS | **PASS** | 801 s (13.3 min) | - | [v2.3 nano] N1 nano peak NCH12 WH1023 (v1 defaults) 2x2 eager narrow, bmc depth 115 |
| nano_peak | `bmc_v2f22` | PASS | **TIMEOUT** | 5401 s (90.0 min) | - | [v2.3 nano] N1 nano peak 2x2 free valid/ready 3 classes, bmc depth 110 (v2.3: no result within 90 min) |
| nano_peak | `reach_e22` | REACH | **REACH** | 36 s | `fv_peak.sv:401` | [v2.3 nano] N1 witness: eager 2x2 frame decided (end-of-frame clock) |
| nano_peak | `reach_1` | REACH | **REACH** | 35 s | `fv_peak.sv:401` | [v2.3 nano] N1 witness: detection on a plateau (2x2, free timing) |
| nano_peak | `reach_2` | REACH | **REACH** | 30 s | `fv_peak.sv:401` | [v2.3 nano] N1 witness: detection with a class tie (2x2, free timing) |
| nano_peak | `reach_3` | REACH | **REACH** | 34 s | `fv_peak.sv:401` | [v2.3 nano] N1 witness: cell above THRESH suppressed (2x2, free timing) |
| nano_peak | `reach_4` | REACH | **REACH** | 16 s | `fv_peak.sv:401` | [v2.3 nano] N1 witness: cell decided after its frame was received (2x2, free timing) |
| nano_peak | `reach_5` | REACH | **REACH** | 35 s | `fv_peak.sv:401` | [v2.3 nano] N1 witness: next frame accepted while the output is stalled (2x2, free timing) |
| nano_peak | `mut_wh1023` | FAIL | **FAIL** | 50 s | `fv_peak.sv:358` | [v2.3 nano] mutant: w/h clamp at 1023 instead of 511 (simulation survivor peak_wh511) |
| nano_peak | `mut_tie_earlier` | FAIL | **FAIL** | 124 s (2.1 min) | `fv_peak.sv:356` | [v2.3 nano] mutant: earlier neighbour < becomes <= |
| nano_peak | `mut_tie_later` | FAIL | **FAIL** | 428 s (7.1 min) | `fv_peak.sv:364` | [v2.3 nano] mutant: later neighbour <= becomes < |
| nano_peak | `mut_thresh_ge` | FAIL | **FAIL** | 59 s | `fv_peak.sv:356` | [v2.3 nano] mutant: score > THRESH becomes >= |
| nano_peak | `mut_argmax_tie` | FAIL | **FAIL** | 65 s | `fv_peak.sv:358` | [v2.3 nano] mutant: argmax ties -> larger class index |
| nano_peak | `mut_ofs_swap` | FAIL | **FAIL** | 54 s | `fv_peak.sv:359` | [v2.3 nano] mutant: dx taken from the dy field |
| nano_peak | `mut_ofs_clamp` | FAIL | **FAIL** | 57 s | `fv_peak.sv:359` | [v2.3 nano] mutant: offset clamp at +4 instead of +3 |
| nano_peak | `mut_no_row_end` | FAIL | **FAIL** | 261 s (4.3 min) | `fv_peak.sv:364` | [v2.3 nano] mutant: last column of a row never decided |
| nano_peak | `mut_no_bottom_nb` | FAIL | **FAIL** | 53 s | `fv_peak.sv:356` | [v2.3 nano] mutant: next-row neighbours ignored |
| nano_peak | `mut_no_bp` | FAIL | **FAIL** | 591 s (9.8 min) | `fv_peak.sv:374` | [v2.3 nano] mutant: detection overwrites a record not yet taken (3x2, valid = 1, ready free) |
| nano_peak | `bmc_v2b22` | PASS | **PASS** | 1283 s (21.4 min) | - | [v2.3 nano] N1 nano peak 2x2 valid = 1, ready free (back-pressure) 3 classes, bmc depth 110 |
| nano_conv | `bmc_a22e` | PASS | **TIMEOUT** | 5402 s (90.0 min) | - | [v2.3 nano] N2 nano conv 3x3 CIN1 COUT2 2x2 eager narrow, bmc depth 125 (v2.3: no result within 90 min) |
| nano_conv | `bmc_a22f` | PASS | **TIMEOUT** | 5402 s (90.0 min) | - | [v2.3 nano] N2 nano conv 3x3 CIN1 COUT2 2x2 free valid/ready narrow, bmc depth 160 (v2.3: no result within 90 min) |
| nano_conv | `bmc_a32e` | PASS | **TIMEOUT** | 5401 s (90.0 min) | - | [v2.3 nano] N2 nano conv 3x3 CIN1 COUT2 3x2 eager narrow, bmc depth 230 (v2.3: no result within 90 min) |
| nano_conv | `bmc_b22e` | PASS | **PASS** | 1408 s (23.5 min) | - | [v2.3 nano] N2 nano conv 3x3 + fused 2x2 pool 2x2 eager narrow, bmc depth 110 |
| nano_conv | `bmc_b42e` | PASS | **TIMEOUT** | 5402 s (90.0 min) | - | [v2.3 nano] N2 nano conv 3x3 + fused 2x2 pool 4x2 eager narrow, bmc depth 200 (v2.3: no result within 90 min) |
| nano_conv | `bmc_c22e` | PASS | **PASS** | 35 s | - | [v2.3 nano] N2 nano conv 1x1 CIN2 COUT2 2x2 eager narrow, bmc depth 65 |
| nano_conv | `reach_a22e` | REACH | **REACH** | 4 s | `fv_nano_conv.sv:250` | [v2.3 nano] N2 witness: tagged frame fully delivered (cfg a, eager) |
| nano_conv | `reach_b22e` | REACH | **REACH** | 3 s | `fv_nano_conv.sv:250` | [v2.3 nano] N2 witness: tagged frame fully delivered (cfg b, eager) |
| nano_conv | `reach_c22e` | REACH | **REACH** | 1 s | `fv_nano_conv.sv:250` | [v2.3 nano] N2 witness: tagged frame fully delivered (cfg c, eager) |
| nano_conv | `mut_no_left_pad` | FAIL | **FAIL** | 25 s | `fv_nano_conv.sv:237` | [v2.3 nano] mutant: no zero padding in the left column |
| nano_conv | `mut_no_bottom_pad` | FAIL | **FAIL** | 4492 s (74.9 min) | `fv_nano_conv.sv:237` | [v2.3 nano] mutant: no zero padding in the bottom row (~75 min) |
| nano_conv | `mut_row_select` | FAIL | **FAIL** | 25 s | `fv_nano_conv.sv:237` | [v2.3 nano] mutant: tap row ky reads the wrong line slot |
| nano_conv | `mut_dep_early` | FAIL | **FAIL** | 25 s | `fv_nano_conv.sv:237` | [v2.3 nano] mutant: pixel (r,c) starts before input (r+1,c+1) (free timing) |
| nano_conv | `mut_overwrite` | FAIL | **FAIL** | 36 s | `fv_nano_conv.sv:237` | [v2.3 nano] mutant: line memory row overwritten while still read (cfg b) |
| nano_conv | `mut_pool_stale` | FAIL | **FAIL** | 65 s | `fv_nano_conv.sv:237` | [v2.3 nano] mutant: fused pool maximum not restarted per block |
| nano_conv | `mut_pool_rows` | FAIL | **FAIL** | 30 s | `fv_nano_conv.sv:237` | [v2.3 nano] mutant: fused pool block = P columns only |
| nano_conv | `mut_no_bias` | FAIL | **FAIL** | 25 s | `fv_nano_conv.sv:237` | [v2.3 nano] mutant: bias not added |
| nano_conv | `mut_eol` | FAIL | **FAIL** | 555 s (9.2 min) | `fv_nano_conv.sv:234` | [v2.3 nano] mutant: output eol stuck at 0 |
| nano_conv | `mut_k1_chan` | FAIL | **FAIL** | 21 s | `fv_nano_conv.sv:237` | [v2.3 nano] mutant: 1x1 path reads input byte 0 for every channel (CIN 2) |

58 tasks as expected, 7 unexpected, 0 skipped (slow, quick mode).

### Main tasks (v2.3 RTL)

| job | task | expected | result | time | first failing assertion | what |
|---|---|---|---|---|---|---|
| fifo | `prove_d2` | PASS | **PASS** | 2 s | - | A1 sd_fifo W8 D2 unbounded (pdr) |
| fifo | `prove_d3` | PASS | **PASS** | 2 s | - | A1 sd_fifo W8 D3 unbounded (pdr) |
| fifo | `prove_d4` | PASS | **PASS** | 2 s | - | A1 sd_fifo W8 D4 unbounded (pdr) |
| fifo | `prove_d5` | PASS | **PASS** | 3 s | - | A1 sd_fifo W8 D5 unbounded (pdr) |
| fifo | `prove_d8` | PASS | **PASS** | 21 s | - | A1 sd_fifo W8 D8 unbounded (pdr) |
| fifo | `prove_d16` | PASS | **PASS** | 799 s (13.3 min) | - | A1 sd_fifo W8 D16 unbounded (pdr) |
| fifo | `cover_d3` | PASS | **PASS** | 1 s | - | A1 covers: full, tagged item through full FIFO, push+pop near full |
| fifo | `mut_noready` | FAIL | **FAIL** | 1 s | `fv_fifo.sv:95` | mutant: s_ready stuck at 1 (overflow) |
| fifo | `mut_bypass` | FAIL | **FAIL** | 1 s | `fv_fifo.sv:94` | mutant: bypass ignores a stalled output stage (overwrite) |
| fifo | `mut_rptr` | FAIL | **FAIL** | 2 s | `fv_fifo.sv:101` | mutant: read pointer does not wrap at DEPTH-1 (D4) |
| pool_chain | `prove_w2h2` | PASS | **PASS** | 17 s | - | A2 pool->fifo W2 H2 unbounded (pdr) |
| pool_chain | `prove_w2h4` | PASS | **PASS** | 42 s | - | A2 pool->fifo W2 H4 unbounded (pdr) |
| pool_chain | `prove_w2h6` | PASS | **PASS** | 84 s | - | A2 pool->fifo W2 H6 unbounded (pdr) |
| pool_chain | `prove_w2h8` | PASS | **PASS** | 126 s (2.1 min) | - | A2 pool->fifo W2 H8 unbounded (pdr) |
| pool_chain | `prove_w4h2` | PASS | **PASS** | 66 s | - | A2 pool->fifo W4 H2 unbounded (pdr) |
| pool_chain | `prove_w4h4` | PASS | **PASS** | 291 s (4.8 min) | - | A2 pool->fifo W4 H4 unbounded (pdr) |
| pool_chain | `prove_w4h6` | PASS | **PASS** | 723 s (12.1 min) | - | A2 pool->fifo W4 H6 unbounded (pdr) |
| pool_chain | `prove_w4h8` | PASS | **PASS** | 1630 s (27.2 min) | - | A2 pool->fifo W4 H8 unbounded (pdr) |
| pool_chain | `prove_db2` | PASS | **PASS** | 37 s | - | A2 pool->fifo size free, 2 data bits, unbounded (pdr) |
| pool_chain | `cover` | PASS | **PASS** | 64 s | - | A2 covers: tagged output delivered, 3 owed outputs, back-to-back frames |
| pool_chain | `mut_pool_noready` | FAIL | **FAIL** | 212 s (3.5 min) | `fv_pool_chain.sv:177` | mutant: pool s_ready ignores a stalled output (loss) |
| pool_chain | `mut_pool_nolb` | FAIL | **FAIL** | 6 s | `fv_pool_chain.sv:167` | mutant: pool output ignores the line buffer (wrong max) |
| peak | `bmc_e22` | PASS | **PASS** | 30 s | - | B peak 2x2 eager narrow, bmc depth 45 |
| peak | `bmc_e32` | PASS | **PASS** | 58 s | - | B peak 3x2 eager narrow, bmc depth 55 |
| peak | `bmc_e33` | PASS | **PASS** | 210 s (3.5 min) | - | B peak 3x3 eager narrow, bmc depth 75 |
| peak | `bmc_e44` | PASS | **PASS** | 1089 s (18.1 min) | - | B peak 4x4 eager narrow, bmc depth 120 |
| peak | `bmc_f22` | PASS | **PASS** | 986 s (16.4 min) | - | B peak 2x2 free valid/ready narrow 3 classes, bmc depth 40 |
| peak | `bmc_w22` | PASS | **PASS** | 1244 s (20.7 min) | - | B peak 2x2 eager all 192 bits free, bmc depth 24 (grid row 0 records) |
| peak | `bmc_w22c1` | PASS | **PASS** | 1430 s (23.8 min) | - | B peak 2x2 eager 1 class full 16-bit score/w/h, bmc depth 36 |
| peak | `reach_0` | REACH | **REACH** | 13 s | `fv_peak.sv:401` | B witness: >= 2 detections in one frame (3x2, free timing, 3 classes) |
| peak | `reach_1` | REACH | **REACH** | 14 s | `fv_peak.sv:401` | B witness: detection on a plateau (equal later neighbour) (3x2, free timing, 3 classes) |
| peak | `reach_2` | REACH | **REACH** | 13 s | `fv_peak.sv:401` | B witness: detection with a class tie in the argmax (3x2, free timing, 3 classes) |
| peak | `reach_3` | REACH | **REACH** | 13 s | `fv_peak.sv:401` | B witness: cell above THRESH suppressed by a neighbour (3x2, free timing, 3 classes) |
| peak | `reach_4` | REACH | **REACH** | 10 s | `fv_peak.sv:401` | B witness: cell decided after its frame was fully received (3x2, free timing, 3 classes) |
| peak | `reach_5` | REACH | **REACH** | 29 s | `fv_peak.sv:401` | B witness: next frame accepted while the output is stalled (3x2, free timing, 3 classes) |
| peak | `mut_tie_earlier` | FAIL | **FAIL** | 27 s | `fv_peak.sv:356` | mutant: earlier neighbour < becomes <= |
| peak | `mut_tie_later` | FAIL | **FAIL** | 51 s | `fv_peak.sv:364` | mutant: later neighbour <= becomes < |
| peak | `mut_thresh_ge` | FAIL | **FAIL** | 21 s | `fv_peak.sv:356` | mutant: score > THRESH becomes >= |
| peak | `mut_argmax_tie` | FAIL | **FAIL** | 21 s | `fv_peak.sv:358` | mutant: argmax ties -> larger class index |
| peak | `mut_no_bp` | FAIL | **FAIL** | 84 s | `fv_peak.sv:371` | mutant: detection overwrites a record not yet taken (3x2, free timing) |
| peak | `bmc_v2e22` | PASS | **PASS** | 57 s | - | B v2.2 peak NCH=14 WH_MAX=511 2x2 eager narrow (+ offset codes), bmc depth 45 |
| peak | `bmc_v2e32` | PASS | **PASS** | 108 s | - | B v2.2 peak NCH=14 WH_MAX=511 3x2 eager narrow (+ offset codes), bmc depth 55 |
| peak | `mut_ofs_swap` | FAIL | **FAIL** | 24 s | `fv_peak.sv:359` | mutant (v2.2): dx and dy swapped in the cell memory |
| peak | `mut_ofs_clamp` | FAIL | **FAIL** | 22 s | `fv_peak.sv:359` | mutant (v2.2): offset clamp at +4 instead of +3 |
| peak | `mut_wh1023` | FAIL | **FAIL** | 22 s | `fv_peak.sv:358` | mutant (v2.2): w clamp left at 1023 in the packet-v2 configuration |

45 tasks as expected, 0 unexpected, 0 skipped (slow, quick mode).

## v2.2 part A: `make formal-quick` re-run (sub-cell offset, packet v2)

`J=2 formal/run_formal.sh --quick` after the v2.2 RTL changes (`sd_peak` NCH / WH_MAX parameters and offset path). Every solver run now has a time limit (sby option `timeout 2400` in every .sby, plus an outer `timeout` of 3000 s in `run_formal.sh`). The harness `fv_peak.sv` gained `FV_V2` (sd_peak #(NCH=14, WH_MAX=511): the packet-v2 configuration, offset codes and the 511 clamp checked against the reference) and, without it, asserts the cell-centre codes dx = dy = 4. Result: **39 tasks run, all as expected**; 6 slow tasks skipped (quick mode; their last full-run results are in the tables below, from v2.0, on the pre-v2.2 sd_peak).

| job | task | expected | result | time [s] | first failing assertion | what |
|---|---|---|---|---|---|---|
| fifo | `prove_d2` | PASS | **PASS** | 3 | - | A1 sd_fifo W8 D2 unbounded (pdr) |
| fifo | `prove_d3` | PASS | **PASS** | 3 | - | A1 sd_fifo W8 D3 unbounded (pdr) |
| fifo | `prove_d4` | PASS | **PASS** | 1 | - | A1 sd_fifo W8 D4 unbounded (pdr) |
| fifo | `prove_d5` | PASS | **PASS** | 2 | - | A1 sd_fifo W8 D5 unbounded (pdr) |
| fifo | `prove_d8` | PASS | **PASS** | 14 | - | A1 sd_fifo W8 D8 unbounded (pdr) |
| fifo | `cover_d3` | PASS | **PASS** | 2 | - | A1 covers: full, tagged item through full FIFO, push+pop near full |
| fifo | `mut_noready` | FAIL | **FAIL** | 0 | fv_fifo.sv:95 | mutant: s_ready stuck at 1 (overflow) |
| fifo | `mut_bypass` | FAIL | **FAIL** | 2 | fv_fifo.sv:94 | mutant: bypass ignores a stalled output stage (overwrite) |
| fifo | `mut_rptr` | FAIL | **FAIL** | 1 | fv_fifo.sv:101 | mutant: read pointer does not wrap at DEPTH-1 (D4) |
| pool_chain | `prove_w2h2` | PASS | **PASS** | 9 | - | A2 pool->fifo W2 H2 unbounded (pdr) |
| pool_chain | `prove_w2h4` | PASS | **PASS** | 27 | - | A2 pool->fifo W2 H4 unbounded (pdr) |
| pool_chain | `prove_w2h6` | PASS | **PASS** | 55 | - | A2 pool->fifo W2 H6 unbounded (pdr) |
| pool_chain | `prove_w2h8` | PASS | **PASS** | 96 | - | A2 pool->fifo W2 H8 unbounded (pdr) |
| pool_chain | `prove_w4h2` | PASS | **PASS** | 52 | - | A2 pool->fifo W4 H2 unbounded (pdr) |
| pool_chain | `prove_w4h4` | PASS | **PASS** | 191 | - | A2 pool->fifo W4 H4 unbounded (pdr) |
| pool_chain | `prove_w4h6` | PASS | **PASS** | 477 | - | A2 pool->fifo W4 H6 unbounded (pdr) |
| pool_chain | `prove_w4h8` | PASS | **PASS** | 1061 | - | A2 pool->fifo W4 H8 unbounded (pdr) |
| pool_chain | `prove_db2` | PASS | **PASS** | 33 | - | A2 pool->fifo size free, 2 data bits, unbounded (pdr) |
| pool_chain | `mut_pool_noready` | FAIL | **FAIL** | 201 | fv_pool_chain.sv:176 | mutant: pool s_ready ignores a stalled output (loss) |
| pool_chain | `mut_pool_nolb` | FAIL | **FAIL** | 4 | fv_pool_chain.sv:166 | mutant: pool output ignores the line buffer (wrong max) |
| peak | `bmc_e22` | PASS | **PASS** | 25 | - | B peak 2x2 eager narrow, bmc depth 45 |
| peak | `bmc_e32` | PASS | **PASS** | 41 | - | B peak 3x2 eager narrow, bmc depth 55 |
| peak | `bmc_e33` | PASS | **PASS** | 107 | - | B peak 3x3 eager narrow, bmc depth 75 |
| peak | `reach_0` | REACH | **REACH** | 7 | fv_peak.sv:386 | B witness: >= 2 detections in one frame (3x2, free timing, 3 classes) |
| peak | `reach_1` | REACH | **REACH** | 7 | fv_peak.sv:386 | B witness: detection on a plateau (equal later neighbour) (3x2, free timing, 3 classes) |
| peak | `reach_2` | REACH | **REACH** | 6 | fv_peak.sv:386 | B witness: detection with a class tie in the argmax (3x2, free timing, 3 classes) |
| peak | `reach_3` | REACH | **REACH** | 7 | fv_peak.sv:386 | B witness: cell above THRESH suppressed by a neighbour (3x2, free timing, 3 classes) |
| peak | `reach_4` | REACH | **REACH** | 4 | fv_peak.sv:386 | B witness: cell decided after its frame was fully received (3x2, free timing, 3 classes) |
| peak | `reach_5` | REACH | **REACH** | 18 | fv_peak.sv:386 | B witness: next frame accepted while the output is stalled (3x2, free timing, 3 classes) |
| peak | `mut_tie_earlier` | FAIL | **FAIL** | 10 | fv_peak.sv:341 | mutant: earlier neighbour < becomes <= |
| peak | `mut_tie_later` | FAIL | **FAIL** | 19 | fv_peak.sv:349 | mutant: later neighbour <= becomes < |
| peak | `mut_thresh_ge` | FAIL | **FAIL** | 9 | fv_peak.sv:341 | mutant: score > THRESH becomes >= |
| peak | `mut_argmax_tie` | FAIL | **FAIL** | 9 | fv_peak.sv:343 | mutant: argmax ties -> larger class index |
| peak | `mut_no_bp` | FAIL | **FAIL** | 36 | fv_peak.sv:356 | mutant: detection overwrites a record not yet taken (3x2, free timing) |
| peak | `bmc_v2e22` | PASS | **PASS** | 27 | - | B v2.2 peak NCH=14 WH_MAX=511 2x2 eager narrow (+ offset codes), bmc depth 45 |
| peak | `bmc_v2e32` | PASS | **PASS** | 41 | - | B v2.2 peak NCH=14 WH_MAX=511 3x2 eager narrow (+ offset codes), bmc depth 55 |
| peak | `mut_ofs_swap` | FAIL | **FAIL** | 10 | fv_peak.sv:344 | mutant (v2.2): dx and dy swapped in the cell memory |
| peak | `mut_ofs_clamp` | FAIL | **FAIL** | 12 | fv_peak.sv:344 | mutant (v2.2): offset clamp at +4 instead of +3 |
| peak | `mut_wh1023` | FAIL | **FAIL** | 10 | fv_peak.sv:343 | mutant (v2.2): w clamp left at 1023 in the packet-v2 configuration |

Skipped (slow): `fifo prove_d16`, `pool_chain cover`, `peak bmc_e44`, `peak bmc_f22`, `peak bmc_w22`, `peak bmc_w22c1`.

Tables below: the v2.0 full run (pre-v2.2 RTL).


## A1 — `sd_fifo` no loss / no duplication / in order (unbounded, `abc pdr`, WIDTH 8)

| job | task | what | expected | result | time | first failing assertion |
|---|---|---|---|---|---|---|
| fifo | `prove_d2` | A1 sd_fifo W8 D2 unbounded (pdr) | PASS | **PASS** | 0 s | - |
| fifo | `prove_d3` | A1 sd_fifo W8 D3 unbounded (pdr) | PASS | **PASS** | 1 s | - |
| fifo | `prove_d4` | A1 sd_fifo W8 D4 unbounded (pdr) | PASS | **PASS** | 1 s | - |
| fifo | `prove_d5` | A1 sd_fifo W8 D5 unbounded (pdr) | PASS | **PASS** | 3 s | - |
| fifo | `prove_d8` | A1 sd_fifo W8 D8 unbounded (pdr) | PASS | **PASS** | 20 s | - |
| fifo | `prove_d16` | A1 sd_fifo W8 D16 unbounded (pdr) | PASS | **PASS** | 672 s (11.2 min) | - |
| fifo | `cover_d3` | A1 covers: full, tagged item through full FIFO, push+pop near full | PASS | **PASS** | 1 s | - |

## A2 — `sd_maxpool2` (C=1, MAX_W=4) → `sd_fifo` (DEPTH 2) chain (unbounded, `abc pdr`)

| job | task | what | expected | result | time | first failing assertion |
|---|---|---|---|---|---|---|
| pool_chain | `prove_w2h2` | A2 pool->fifo W2 H2 unbounded (pdr) | PASS | **PASS** | 12 s | - |
| pool_chain | `prove_w2h4` | A2 pool->fifo W2 H4 unbounded (pdr) | PASS | **PASS** | 39 s | - |
| pool_chain | `prove_w2h6` | A2 pool->fifo W2 H6 unbounded (pdr) | PASS | **PASS** | 75 s | - |
| pool_chain | `prove_w2h8` | A2 pool->fifo W2 H8 unbounded (pdr) | PASS | **PASS** | 125 s (2.1 min) | - |
| pool_chain | `prove_w4h2` | A2 pool->fifo W4 H2 unbounded (pdr) | PASS | **PASS** | 70 s | - |
| pool_chain | `prove_w4h4` | A2 pool->fifo W4 H4 unbounded (pdr) | PASS | **PASS** | 245 s (4.1 min) | - |
| pool_chain | `prove_w4h6` | A2 pool->fifo W4 H6 unbounded (pdr) | PASS | **PASS** | 588 s (9.8 min) | - |
| pool_chain | `prove_w4h8` | A2 pool->fifo W4 H8 unbounded (pdr) | PASS | **PASS** | 1245 s (20.8 min) | - |
| pool_chain | `prove_db2` | A2 pool->fifo size free, 2 data bits, unbounded (pdr) | PASS | **PASS** | 40 s | - |
| pool_chain | `cover` | A2 covers: tagged output delivered, 3 owed outputs, back-to-back frames | PASS | **PASS** | 56 s | - |

## B — `sd_peak` (MAX_WG=4) equals the naive contract-§3 reference (bounded, `abc bmc3`)

| job | task | what | expected | result | time | first failing assertion |
|---|---|---|---|---|---|---|
| peak | `bmc_e22` | B peak 2x2 eager narrow, bmc depth 45 | PASS | **PASS** | 30 s | - |
| peak | `bmc_e32` | B peak 3x2 eager narrow, bmc depth 55 | PASS | **PASS** | 51 s | - |
| peak | `bmc_e33` | B peak 3x3 eager narrow, bmc depth 75 | PASS | **PASS** | 127 s (2.1 min) | - |
| peak | `bmc_e44` | B peak 4x4 eager narrow, bmc depth 120 | PASS | **PASS** | 524 s (8.7 min) | - |
| peak | `bmc_f22` | B peak 2x2 free valid/ready narrow 3 classes, bmc depth 40 | PASS | **PASS** | 556 s (9.3 min) | - |
| peak | `bmc_w22` | B peak 2x2 eager all 192 bits free, bmc depth 24 (grid row 0 records) | PASS | **PASS** | 323 s (5.4 min) | - |
| peak | `bmc_w22c1` | B peak 2x2 eager 1 class full 16-bit score/w/h, bmc depth 36 | PASS | **PASS** | 1457 s (24.3 min) | - |

## B — reachability witnesses (`abc bmc3`, FV_REACH)

| job | task | what | expected | result | time | first failing assertion |
|---|---|---|---|---|---|---|
| peak | `reach_0` | B witness: >= 2 detections in one frame (3x2, free timing, 3 classes) | REACH | **REACH** | 5 s | `fv_peak.sv:339` |
| peak | `reach_1` | B witness: detection on a plateau (equal later neighbour) (3x2, free timing, 3 classes) | REACH | **REACH** | 5 s | `fv_peak.sv:339` |
| peak | `reach_2` | B witness: detection with a class tie in the argmax (3x2, free timing, 3 classes) | REACH | **REACH** | 5 s | `fv_peak.sv:339` |
| peak | `reach_3` | B witness: cell above THRESH suppressed by a neighbour (3x2, free timing, 3 classes) | REACH | **REACH** | 5 s | `fv_peak.sv:339` |
| peak | `reach_4` | B witness: cell decided after its frame was fully received (3x2, free timing, 3 classes) | REACH | **REACH** | 4 s | `fv_peak.sv:339` |
| peak | `reach_5` | B witness: next frame accepted while the output is stalled (3x2, free timing, 3 classes) | REACH | **REACH** | 13 s | `fv_peak.sv:339` |

## Mutants — each must be caught (FAIL)

| job | task | what | expected | result | time | first failing assertion |
|---|---|---|---|---|---|---|
| fifo | `mut_noready` | mutant: s_ready stuck at 1 (overflow) | FAIL | **FAIL** | 0 s | `fv_fifo.sv:95` |
| fifo | `mut_bypass` | mutant: bypass ignores a stalled output stage (overwrite) | FAIL | **FAIL** | 1 s | `fv_fifo.sv:94` |
| fifo | `mut_rptr` | mutant: read pointer does not wrap at DEPTH-1 (D4) | FAIL | **FAIL** | 1 s | `fv_fifo.sv:101` |
| pool_chain | `mut_pool_noready` | mutant: pool s_ready ignores a stalled output (loss) | FAIL | **FAIL** | 249 s (4.2 min) | `fv_pool_chain.sv:176` |
| pool_chain | `mut_pool_nolb` | mutant: pool output ignores the line buffer (wrong max) | FAIL | **FAIL** | 6 s | `fv_pool_chain.sv:166` |
| peak | `mut_tie_earlier` | mutant: earlier neighbour < becomes <= | FAIL | **FAIL** | 9 s | `fv_peak.sv:295` |
| peak | `mut_tie_later` | mutant: later neighbour <= becomes < | FAIL | **FAIL** | 16 s | `fv_peak.sv:302` |
| peak | `mut_thresh_ge` | mutant: score > THRESH becomes >= | FAIL | **FAIL** | 7 s | `fv_peak.sv:295` |
| peak | `mut_argmax_tie` | mutant: argmax ties -> larger class index | FAIL | **FAIL** | 8 s | `fv_peak.sv:297` |
| peak | `mut_no_bp` | mutant: detection overwrites a record not yet taken (3x2, free timing) | FAIL | **FAIL** | 29 s | `fv_peak.sv:309` |

## Not reached / skipped

* A2 with the frame size free **and** 8 data bits in a single PDR run: no invariant within 40 min
  (replaced by the 8 fixed-size runs + `prove_db2` above, which cover the same space).
* A2 by k-induction (smtbmc, depth 48): induction step fails (harness cannot constrain the
  pool's internal counters / FIFO contents without hierarchical references).
* B unbounded (PDR / k-induction): not reached; B is bounded only.
* B cover mode with `smtbmc z3` (depth 55, free timing): killed for lack of memory after 23 min —
  replaced by the `reach_*` witness searches with `abc bmc3`.

Details: [docs/formal.md](../docs/formal.md) §6.

