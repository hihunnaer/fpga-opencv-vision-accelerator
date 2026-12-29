# Bug log

Every entry was a real problem found during development, with the check that caught it.
Functional encoder bugs were rare because the golden model was proven against Pillow
before any RTL was written; most entries are tooling, verification-infrastructure,
timing and performance bugs.

| # | area | caught by |
|---|---|---|
| B1 | RTL / tool compatibility | Verilator 5.020 lint/build |
| B2 | RTL functional (zero-run counter width) | self code review before first simulation |
| B3 | formal harness | SymbiYosys smtbmc counterexample at step 1 |
| B4 | timing | nextpnr 50 MHz gate (no --timing-allow-fail) |
| B5 | performance | throughput figure (stall vs bits/sample) |
| B6 | measurement methodology | sanity check of the throughput figure |
| B7 | resources | synthesis report MULT18X18D count |
| B8 | test infrastructure | negative test (corrupted golden file) |
| B9 | RTL functional: frame after a truncated frame was lost | independent adversarial review (repro script) |
| B10 | RTL protocol: soft reset mid-frame broke the output packet | independent adversarial review |
| B11 | spec gap: WIDTH 2049..4095 silently produced wrong files | independent adversarial review |
| B12 | RTL: held SOF pixel still handshaked (introduced while fixing B9) | new `trunc` protocol scenarios |
| B13 | formal: proof did not check bit values or padding | review: two data mutants passed `abc pdr` |
| B14 | test gap: >1024-wide images repeat every 1024 columns | review: strip-buffer mutant still passed |
| B15 | infra: coverage could measure a stale binary; symbol coverage read any sha_table | review |

## B1 - array reset in a for loop rejected by Verilator
- **Check:** `verilator --lint-only -Wall` (and the Verilator harness build).
- **Repro:** `for (int i = 0; i < 128; i++) qtab[i] <= 8'd1;` inside `always_ff` in `jpeg_enc_top.sv`.
- **Root cause:** Verilator 5.020 does not support delayed assignments to an unpacked array inside loops (BLKLOOPINIT).
- **Fix:** the 2 x 64 x 8 table became a flat 1024-bit vector of registers written by a `generate` loop, read with `[8*addr +: 8]`.

## B2 - zero-run counter too narrow
- **Check:** self review of `symbol_gen.sv` before the first simulation (would have been caught by any case with > 31 zeros followed by a nonzero, e.g. the crafted `z33`/`z50`/`z63` tables).
- **Root cause:** the run counter was 5 bits; a run before a ZRL can reach 62.
- **Fix:** 6-bit counter; ZRL emitted while run >= 16. Covered now by `basis_*_z33/z50/z63` cases and `test_symbols` (196 ZRLs compared).

## B3 - formal harness: hierarchical references silently unconnected
- **Check:** `smtbmc z3` produced a counterexample at step 1; `abc pdr` returned FAIL without a trace.
- **Root cause 1:** shadow "previous value" registers had no initial value, so step 1 compared against arbitrary data. Fixed with a `past_ok` register.
- **Root cause 2:** `u_p.n`, `u_p.emit` (hierarchical references into the packer) are not supported by Yosys 0.33 `read_verilog`; they became free wires, so the bit-conservation property was checked against unconstrained values.
- **Fix:** `bit_packer` exposes `dbg_n`, `dbg_emit`, `dbg_pad` ports inside `` `ifdef FORMAL ``. After the fix `abc pdr` proves all properties; two mutants (no 0xFF stuffing; packer loses 8 bits) are caught (`reports/formal.md`), so the proof is not vacuous.

## B4 - symbol generator critical path (timing)
- **Check:** nextpnr-ecp5 gate at 50 MHz without `--timing-allow-fail`: seeds 2 and 3 failed (49.70 / 49.53 MHz).
- **Root cause:** one cycle contained idx -> 128x12 LUTRAM async read -> DC difference -> absolute value -> leading-one detector -> magnitude mask -> output register (~7 ns logic + 13 ns routing).
- **Fix attempt 1:** a 2-stage fetch. Fmax got *worse* (45.2–46.2 MHz): Yosys merged the new register into the LUTRAM read port, so the arithmetic stayed in one stage behind a slower memory output.
- **Fix:** 3 stages: read, DC difference, size + magnitude; the run/ZRL/EOB state machine sees registered values. Gate passes on all three seeds (52.7–54.0 MHz). DC predictors are updated as the DC item leaves stage 1, which is safe because the next DC of the same component is at least 64 cycles later.

## B5 - output FIFO in the wrong place (performance)
- **Check:** `docs/img/stall_scatter.png` showed input stalls at 4–6 bit/sample, below the 8 b/sample knee.
- **Root cause:** the only elastic buffer (2 KB) sat after the byte stuffer. The packer itself emits at most 1 byte/clk, the same rate the output drains, so the FIFO never filled and a dense block stalled the whole pipeline.
- **Fix:** a 512 x 33-bit code FIFO (1 DP16KD) between the Huffman encoder and the packer.
- **Before -> after** (cycles/sample, TREADY 100%, no TVALID gaps): coffee 512x512 q100 1.038 -> 1.016; astronaut 1920x1080 q95 1.022 -> 1.008; china 640x427 q95 1.048 -> 1.031; page 512x512 q90 1.024 -> 1.016. Noise at q100 (12.6 b/sample) is unchanged at 1.596, as the analytic bound (1.58) predicts.

## B6 - throughput plot measured the testbench, not the design
- **Check:** the first `cycles_per_sample.png` showed 1.27 cycles/sample for flat images, which cannot be output-limited.
- **Root cause:** it used the regression runs, which insert 20% random TVALID gaps on the input.
- **Fix:** `scripts/figures.py` runs a dedicated campaign (TREADY 100%, `--tvalid-gap 0`) into `reports/tp_sha_table.csv` and plots only that.

## B7 - 39 multipliers instead of 24+7+1
- **Check:** `reports/ppa.json` (MULT18X18D count, review by the PPA sub-agent).
- **Root cause:** `dct1d` stage-1 registers were 32-bit; `(tmp12 + tmp13) * FIX_0_541196100` and some others kept 19+ bit operands and mapped to 2 MULT18X18D each.
- **Fix:** 18-bit stage-1 registers and a precomputed `t1213 = tmp12 + tmp13` register: 12 multipliers per 1-D unit, 33 in the core.

## B8 - regression runner crashed instead of failing on a bad reference
- **Check:** negative test: a corrupted byte inside `data/golden/<case>.jpg`.
- **Root cause:** the marker parser raised an exception on the corrupted file; the multiprocessing pool re-raised it and the summary was never written.
- **Fix:** comparison wraps parsing; the run is reported as a mismatch with the first differing byte ("first diff byte 330") and the runner exits 1.

## B9 - the frame after a truncated frame was silently lost
- **Check:** adversarial review sub-agent, repro: a 17x23 frame with only 10 lines followed by two good frames gave 2 files instead of 3.
- **Root cause:** `frame_guard` consumed the SOF pixel that revealed the mid-frame-SOF error, then discarded the rest of that (good) frame during the fill and in drop mode. The protocol tests only set TUSER on a pixel *inside* a bad frame, so this real-world case (frame cut short, next SOF arrives) was never exercised.
- **Fix:** the SOF pixel is held (TREADY = 0), the aborted frame is filled and terminated, then that SOF starts the next frame. New harness error kind `trunc` and four `midsof_trunc_*` scenarios (gray/colour, 9x1 last pixel, 10 of 23 lines at 10% TREADY).

## B10 - soft reset during a frame broke AXI4-Stream
- **Check:** review repro: CTRL=0x3 a few cycles into a frame. At 10% TREADY the harness reported "m_axis_tvalid dropped while stalled"; at 100% the aborted header bytes (no TLAST) were glued to the next file (407 B instead of 401 B).
- **Root cause:** soft reset cleared `out_mux` and the FIFOs with a beat pending.
- **Fix:** soft reset is deferred until no frame is in flight (guard idle, last TLAST accepted) and holds off new frames while pending; it now also clears the sticky STATUS bits (documented in spec §2). Scenarios `softreset_midframe_gray_64x64` (10% TREADY) and `softreset_midframe_c444_40x24` (bursty): both files match Pillow.

## B11 - WIDTH out of range produced wrong files with no error
- **Check:** review: noise at WIDTH 2049, 2100, 4095 differed from Pillow at byte 329 with STATUS = 0; WIDTH = 4096 read back as 0.
- **Root cause:** a 12-bit WIDTH register and no range check; the strip buffer address wraps at 2048.
- **Fix:** 16-bit WIDTH; at SOF the frame is refused unless 1 <= WIDTH <= 2048 and HEIGHT >= 1; new sticky bit12; scenario `badcfg_width2049_gray_17x23`.

## B12 - held SOF pixel was still handshaked
- **Check:** the new `midsof_trunc_*` scenarios (all four failed: one file instead of two, FRAMES +1 instead of +2).
- **Root cause:** first version of the B9 fix wrote `s_tready = px_ready || (any_err && !e_mid)`: with a mid-frame SOF and a ready pipeline, TREADY was still 1, so the pixel was consumed although not forwarded.
- **Fix:** `s_tready = any_err ? !e_mid : px_ready`. 16/16 protocol scenarios pass.

## B13 - formal proof did not check bit values or the 1-padding
- **Check:** review: mutants "pad with 0-bits" and "XOR 0x01 on every full byte" both passed `abc pdr`; P1 only counted bits and P4 compared the stuffer to the packer's own output.
- **Fix:** property P6: an `anyconst` bit position K is tracked from the input code to the output byte that covers it, and positions inside the padding must be 1 (streams bounded to < 3900 bits so the 12-bit position counters never wrap). The first version of P6 failed at step 4 because the tracker did not realign the input position to the byte boundary after the padded byte (a harness bug, not an RTL bug). Both data mutants are now part of `make formal` and must FAIL.

## B14 - wide test images repeated every 1024 columns
- **Check:** review: a strip buffer mutant limited to 1024 columns still matched Pillow on every >1024-wide case, because `_fit` mirror-tiles 512-wide sources.
- **Fix:** noise cases at 2048x16 (gray and 4:4:4) and 2047x9 in the Pillow campaign.

## B15 - coverage measured a stale binary; symbol coverage read any table
- **Check:** review (timestamps of `build/verilator_cov` vs RTL; `symbol_coverage.md` reporting "Cases used: 2").
- **Fix:** `coverage.py` rebuilds the coverage harness first; `symbol_coverage.py` refuses to run unless `reports/sim_summary.json` is an unfiltered full campaign.

## B16 - dynamic part-select write became a carry-chain comparator
- **Check:** nextpnr critical path (after the v8 timing step): `dct2d.cnt` -> 60+ CCU2C/LUT levels -> `col_vec`.
- **Root cause:** `col_vec[{(launch_r ? 3'd0 : cnt[2:0]), 4'd0} +: 16] <= shifted;` was lowered by Yosys 0.33 into a shift/compare structure using the carry chain for every bit; the level shift `sample - 128` added a subtractor in front of it.
- **Fix:** an explicit one-hot `generate` write per 16-bit lane, and the level shift as an MSB inversion (`{{9{~s[7]}}, s[6:0]}`), which is exactly `s - 128` for 8-bit samples. Fmax went from 72.1–76.4 to 72.7–75.9 MHz on the same seeds; the remaining path moved to frame_guard.

## B17 - soft-reset corner cases
- **Check:** second independent review (fuzz of ~11,000 frames: every good frame matched Pillow; three register-path repros failed).
- **Repro 1:** frame in flight, CTRL=0x3, WIDTH=2049, next frame queued -> STATUS 0x400 (missing-SOF) instead of 0x1000. `rst_c` is registered, so in the cycle it is high `soft_pend` is already 0 and the guard (held in reset) consumed the waiting SOF without recording the error.
- **Repro 2:** SOF waiting with enable=0, then one write CTRL=0x3: `cfg_enable` rose one cycle before `soft_pend`, the frame started, and the deferred reset then wiped its counters (FRAMES=0, BYTES_OUT=0 after a 6811-byte file).
- **Repro 3:** a STATUS write in the same cycle as the reset kept a sticky bit (4/8 seeds) because the register-write branch overrode the soft clear.
- **Fix:** the guard's enable is `cfg_enable && !soft_reset && !soft_pend && !rst_c`; the soft clear of the sticky bits has priority over a same-cycle STATUS write. All three repros now give the expected values (0x1000; FRAMES=1/BYTES_OUT=6811; 0x400 on 8/8 seeds, the remaining bit10 being the documented "tail pixels after a reset count as missing-SOF").

## B18 - HEIGHT above libjpeg's limit
- **Check:** second review: 1x65535 produced a file Pillow cannot decode; Pillow refuses to encode heights above 65500.
- **Fix:** HEIGHT must be 1..65500 (JPEG_MAX_DIMENSION) or the frame is refused with bit12. The spec now also states the hard-reset length (>= 4 cycles).

## B19 - Makefile `data` step broken in a clean checkout
- **Check:** clean-room run (unzip into a new directory, `./run_all.sh`). In the dev tree the data already existed, so the bug was invisible.
- **Root cause:** the inline Python in `$(call RUN,<cmd>,data)` contained commas, which `$(call)` treats as argument separators.
- **Fix:** `scripts/make_data.py`; every `RUN` call now has exactly one comma.

## B20 - the Fmax claim depended on the checkout path
- **Check:** clean-room run: identical RTL (same md5) gave 75.9 / 76.5 / **71.58** MHz versus 74.75 / 75.05 / 76.42 MHz in the dev tree; Yosys net names (which embed source paths) change nextpnr's placement.
- **Root cause (design):** the remaining slack was thin; seed 3's path was header ROM (EBR) -> zig-zag map -> qtab mux in out_mux.
- **Fix:** a third header-prefetch stage (v11), and the README Fmax sentence is now generated from `reports/ppa.json` of the run that produced the zip, so the document cannot claim more than the run measured.

## B21 - 4:2:0 golden model: chroma bottom padding (stretch)
- **Check:** `scripts/golden420_gate.py`: 72/80 cases matched; all failures were small sizes. A small baseline Huffman decoder pulled the quantized blocks out of Pillow's file: every Y block (including dummy blocks) matched, the Cb/Cr blocks did not.
- **Root cause:** I replicated the full-resolution chroma rows to the iMCU height before the 2x2 average. libjpeg (`jcprepct.c`) pads full-resolution rows only to the row-group height (2) and then replicates the *downsampled* rows to the iMCU height.
- **Fix:** pad after downsampling; 110/110 (80 fixed + 30 random sizes, quality and random tables) now match Pillow's default 4:2:0 save. Only the golden model exists; the 4:2:0 RTL is future work.

## B22 - 4:2:0 strip reader broke timing
- **Check:** nextpnr gate after adding 4:2:0: 50.0 (FAIL) / 51.0 / 51.8 MHz, down from ~75 MHz.
- **Root cause:** doubling the strip buffer to 16 lines made it a 32-deep DP16KD cascade; its output mux fed the new 4:2:0 accumulator and the FIFO write in the same cycle, and the read address went through mode decode, chroma-row clamp (`(nrows-1)>>1` subtract + compare) and a 12-bit x clamp straight into 96 EBRs.
- **Fix:** three steps, each re-verified byte-exact: register the EBR output before the byte select / accumulation (53.2–55.3 MHz); store `rows-1` per bank at strip completion instead of subtracting at read time (63.3–69.9 MHz); register the read address and deepen the reader FIFO from 4 to 8 entries so the 3-cycle read pipeline still sustains 1 read/clk (79.5–80.4 MHz). Measured throughput unchanged (gray 1.016, 4:4:4 3.008, 4:2:0 2.282 clk/px).

## B23 - fuzz model race (not an RTL bug)
- **Check:** third review: 2 of 300 seeds of a 4:2:0-heavy fuzz variant reported FRAMES one too high; all files were correct.
- **Root cause:** the `srst_mid` segment requested a soft reset after only 3–12 register reads; with 50 % TVALID gaps the queued frame's SOF could still be waiting, so the reset was (correctly) applied before the frame and the model's counter expectation was wrong.
- **Fix:** 40–60 reads before the reset request.

## B24 - decoder YCbCr->RGB saturated G/B to 255 (v3.0)
- **Check:** the decoder harness campaign: grey was pixel-exact, but most colour cases had G and B = 255 at pixels where the chroma term is negative (e.g. `pil_444_coffee_7x5_q5`, x=0 y=0: G RTL 255 vs ref 30). The YCbCr output (CTRL.OUTFMT=1) was correct, so the bug was in the colour stage.
- **Root cause:** `32'(p2y) + (pr >>> 16)`: the size cast made the sum unsigned, so `>>>` became a logical shift and the clamp saw a huge positive value.
- **Fix:** separate signed operands (`xcb`, `xcr`, `y32` declared `logic signed [31:0]`) before shifting and clamping.

## B25 - second file in a session decoded as flat grey (v3.0)
- **Check:** harness script with two good files back to back, no soft reset: the second frame was all 128, ERRCODE=5 (truncated), SYMBOLS=0. With a soft reset between the files it matched. All 73 failing grey corruption seeds were this case.
- **Root cause:** `dec_huff.done` is a level that is cleared on `start`, and `start` is the parser's registered `scan_start`. In the first S_SCAN cycle the parser still saw the previous file's `done=1`, jumped to S_POST and fed the entropy decoder `scan_end` with no bytes.
- **Fix:** S_SCAN ignores `huff_done` in the cycle in which `scan_start` is high.

## B26 - `int'()` casts broke Yosys (v3.0)
- **Check:** `synth_ecp5` of `jpeg_dec_top`: `dec_idct.sv:101: syntax error, unexpected TOK_INT`. Verilator accepted the code.
- **Root cause:** Yosys 0.33 parses size casts (`32'(x)`) but not type casts (`int'(x)`).
- **Fix:** `32'(...)`. The decoder lint step now also runs the Yosys parser, so a cast like this fails the lint target.

## B27 - 1-component frames with H/V other than 1x1 (golden + RTL, v3.0)
- **Check:** corruption seed 282: a bit flip turned the gray SOF sampling byte 0x11 into 0x19. The RTL reported no error, the golden model decoded "ok", and the two disagreed (475/561 px). Pillow rejects the file.
- **Root cause:** two separate mistakes. (1) The golden model used the component's H/V as an interleaved MCU size, but a single-component scan is non-interleaved (one block per MCU, `jdinput.c per_scan_setup`). (2) Neither model checked the libjpeg rule 1 <= H, V <= 4 (`JERR_BAD_SAMPLING`).
- **Fix:** the golden model forces 1x1 for 1-component frames and raises Corrupt outside 1..4. The parser reports a syntax error (code 3) for any factor outside 1..4. New cases `pil_gray_samp{22,14,41,33,44}_*` (legal factors) pass in golden (569/569 == Pillow) and RTL.

## B28 - decoder IDCT block needed 112k LUT4 (v3.0)
- **Check:** first `synth_ecp5 -top jpeg_dec_top`: 96,822 LUT4, more than the whole LFE5U-85F (83,640). Per-module synthesis put 112,270 LUT4 in `dec_idct` (before cross-module optimisation) and under 3k in each other block.
- **Root cause:** variable part-selects with computed offsets (`cbr[16*(8*r + ccol) +: 16]`, `ws1[18*(8*r + col) +: 18] <= ...`, `wsr_v[144*rrow +: 144]`). Yosys 0.33 lowers each to a full-width `$shiftx`/`$shift` with a 32-bit amount, i.e. a 1-1.2 kbit barrel shifter per row instead of an 8:1 mux. Verilator simulation could not show this.
- **Fix:** constant-index loops compared against the 3-bit selector (`if (ccol == c) ... x[16*(8*r + c) +: 16]`) for the column read, workspace write, row read and output serializer: `dec_idct` 6,087 LUT4. Pixels unchanged (7183/7183 runs).

## B29 - decoder Fmax 17 MHz: single-cycle Huffman symbol loop (v3.0)
- **Check:** first decoder P&R: 17.0 / 17.0 / 17.6 MHz on the three gate seeds (gate 50 MHz). The critical path was entirely inside `dec_huff`: k -> table select -> distributed-RAM table reads -> 16 comparators -> length priority -> `code - mincode[len]` (a second table read indexed by the result) -> `+ valptr` -> 1024-entry HUFFVAL read -> size -> magnitude -> 64-bit window shift by `len + size` -> refill insert at `56 - (n - used)`. That is about 58 ns.
- **Root cause (design):** I chose "1 symbol per clock" before checking how deep the dependent chain is in the ECP5 fabric.
- **Fix:** two-phase symbol decode. Phase A registers the table select, runs the 16 comparators with `vidx = code_L + voff[L]` computed per length in parallel (`voff = valptr - mincode`, precomputed by the table builder), and registers len / vidx. Phase B runs the HUFFVAL read in parallel with `(win | refill) << len`, then applies `<< size`. The refill position depends on `n` only, not on this cycle's consumption. The DC predictor add moved to a record stage, since the next DC of the same component is at least 4 clocks later. The IDCT last stage (five serial 40-bit adds) is split into two stages. Peak rate is 0.5 symbols/clk. The measured cost is small: TREADY-100 throughput is bounded by 1 sample/clk at the IDCT serializer, and dense scans are bounded by the 8-bit/clk input.

## B30 - Huffman tables that libjpeg rejects were accepted (golden + RTL, v3.0)
- **Check:** while shortening the Huffman value-index path I needed vidx < 256 to be guaranteed. Crafted DHT tests against Pillow: a DC table with an over-full code space (e.g. 4 codes of length 2) and a DC table containing symbol 16 both make Pillow fail ("broken data stream"). The golden model decoded both, and the RTL would have decoded them too.
- **Root cause:** libjpeg-turbo `jdhuff.c jpeg_make_d_derived_tbl` raises JERR_BAD_HUFF_TABLE when, after the codes of length L, the next code is >= 2^L, or when a DC table holds a symbol > 15. It does this at the start of a scan that uses the table. Neither model had these checks.
- **Fix:** the golden model checks the tables a scan uses. The parser tracks the canonical code while reading BITS (and DC symbols while reading HUFFVAL), keeps a per-table bad flag, and reports error 4 before the scan when a used table is bad. Consequence used by the timing fix: for every accepted table, `valptr + code - mincode < 256`, so the value index is 8 bits and needs no range check.
- **Also aligned (documented, docs/dec_spec.md section 4):** the golden model now applies the RTL's 16-bit dequantised coefficient / 18-bit workspace and the RTL's T.81 error rules (AC size > 10, ZRL past 63), where libjpeg only warns. 569/569 files still equal Pillow.

## B31 - decoder timing closure after B29 (v3.0)
- **Check:** each P&R run of the decoder (3 seeds, 50 MHz, no --timing-allow-fail) and its post-route critical path. The full history is in docs/design-decisions.md §10.
- **Root causes, in the order they became critical:** (1) the chroma strip EBR output went through the 4:4:4/upsampler select straight into the MULT18X18D colour products; (2) HUFFVAL in a DP16KD costs ~9 ns (clock-to-out plus routing) before any logic, and the coefficient-range checks after it gated `take`, which drives the 64-bit window mux; (3) `for (L = 16; L >= 1; L--) if (hit[L]) ...` became a 16-deep serial mux chain; (4) the parser's SOF/SOS/table validation fed the S_WAIT decision combinationally.
- **Fix:** a register before the colour multipliers; coefficient-range errors handled one clock late (`coef_pend`: the symbol is consumed, nothing is recorded, then the block is closed exactly as before); a one-hot first-hit with AND-OR reduction; `knew == 63`, `knew > 63` and the ZRL checks from phase-A helpers (`63 - k`, `k == 48`, `k > 48`); a new S_CHK parser state that registers the header checks. Each step passed the full pixel, corruption and directed regressions before the next P&R.

## B32 - decoder review: height hang, soft reset, registers (v3.0)
- **Check:** independent review of the decoder.
- **Root causes:**
  - **HEIGHT 65529..65535:** gave 8192 MCU rows, which does not fit the 13-bit field, so it became 0. The output stage then never accepted a sample, a soft reset waited forever for "not busy", and the next file was never taken.
  - **Soft reset:** was applied one clock after the parser had already taken the next file's FF/D8.
  - **CYCLES:** restarted on the drained bytes of a header-error file.
  - **WIDTH/HEIGHT:** documented as "last parsed SOF0" but latched at scan start.
- **Fix:**
  - HEIGHT > 65500 is unsupported (2), libjpeg's own JPEG_MAX_DIMENSION, so the MCU-row count always fits.
  - While a soft reset is requested or pending, the parser may finish the file it is in but not take the first byte of the next one. My first version held input unconditionally, which deadlocked a reset requested mid-file; the directed test `soft_reset_queued` caught it.
  - CYCLES starts on the SOI beat.
  - The spec now says WIDTH/HEIGHT are latched at scan start.
  - New directed tests: `height_65501`, `height_65535`, `soft_reset_queued` at TREADY 100/bursty/10.

## B33 - "errors" that libjpeg decodes silently (golden + RTL, v3.0)
- **Check:** review finding. libjpeg-turbo 3.2 decodes, with 0 warnings: a run past coefficient 63, DC size 12..15, AC size 11..15, and a ZRL past 63. I had made these error 6 and zero-filled the frame, justified by "libjpeg warns".
- **Root cause:** I took the T.81 limits as libjpeg's behaviour without checking. jdhuff.c decodes any size up to 15, `jpeg_natural_order` has 16 extra entries of 63, and the AC loop just ends.
- **Fix:** RTL and golden model follow jdhuff.c, and error code 6 is gone (removing it also removed the `coef_pend` timing path). Crafted cases `craft_run_past63`, `craft_ac_size11`, `craft_ac_size15`, `craft_dc_size12` and `craft_zrl_past63` in the pixel matrix equal Pillow.

## B34 - the IDCT was libjpeg's C path, Pillow runs the AVX2 path (golden + RTL, v3.0)
- **Check:** review finding: a valid 8x8 block (Q=5, DC=1000, no libjpeg warning) decoded to 0, while Pillow gave 255. The C range-limit table wraps modulo 1024; the AVX2 code saturates.
- **Root cause:** I treated jidctint.c as "the" islow IDCT. For out-of-range inputs the AVX2 code differs in several places, none of them documented, so I found them by fuzzing (crafted gray blocks, coefficients up to 15 bits, random Q) against Pillow:

  | model | blocks matching Pillow |
  |---|---|
  | C model | 240/600 |
  | 16-bit dequantisation (vpmullw), 16-bit wrapping pre-sums, 16-bit saturated workspace | 347/400 |
  | + per-column DC shortcut | 355/400 |
  | + **whole-block** DC shortcut (in0 << 2 in 16-bit lanes) | **400/400**, then 1500/1500 and 800/800 on new seeds |

  A last case (an AC coefficient whose dequantised value is 0 mod 65536) showed that the shortcut tests the coefficients, not the dequantised values.
- **Fix:** `idct1d.sv`, `dec_idct.sv` and the golden model implement exactly this arithmetic, and the spec (§4.2) explains it. For every block an encoder of 8-bit samples can produce, C and AVX2 agree. 40 random extreme-coefficient files plus `craft_dc_only_wrap` and `craft_ac_deq_zero` are now in the case matrix.

## B35 - RGB colour space files decoded as YCbCr (golden + RTL, v3.0)
- **Check:** review finding: Pillow's own `keep_rgb=True` files (Adobe APP14, transform 0) and JFIF-less files with component IDs 'R','G','B' decoded with max error 255, and no error was reported.
- **Root cause:** libjpeg chooses the colour space in jdapimin.c `default_decompress_parms`; neither the golden model nor the RTL read APP0/APP14.
- **Fix:** the parser recognises "JFIF\0" in APP0 (>= 14 bytes) and "Adobe" plus the transform byte in APP14 (>= 12 bytes), then applies the same decision. The output stage passes components through for RGB, and the golden model does the same. New cases: `craft_keep_rgb_444`, `craft_rgb_ids_420`, `craft_rgb_ids_444`, `craft_jfif_rgb_ids_444` (JFIF wins: YCbCr).

## B36 - DHT-less (Motion-JPEG) files rejected (golden + RTL, v3.0)
- **Check:** review finding: Pillow decodes files without DHT exactly; the decoder reported error 3.
- **Root cause:** libjpeg-turbo `jinit_huff_decoder` calls `std_huff_tables`, which installs the Annex K tables in undefined slots 0/1.
- **Fix:** when a scan uses an undefined slot, the parser (new state S_STD) writes the Annex K BITS/HUFFVAL from a generated ROM (`rtl/gen/std_huff.svh`, `scripts/gen_std_huff.py`) through the normal table ports and waits for the builder, then validates again. The golden model does the same. New cases: `craft_nodht_444`, `craft_nodht_420`.

## B37 - second decoder review: bad codes, header markers, Th 2/3, DRI 0, status after soft reset (golden + RTL, v3.0)
- **Check:** a second independent review attacked the B32–B36 fixes. 816 crafted files held up: colour space, Annex K tables across files, AVX2 IDCT in colour with 15-bit coefficients, soft-reset timing sweeps. It found four more problems:
  1. **Bad Huffman code:** a code matching nothing is *not* always a libjpeg warning. libjpeg-turbo's `decode_mcu_fast`, used while at least 512 bytes per MCU block are buffered, i.e. most of a file, decodes it as symbol 0 after 17 bits, silently. My "error 4 + zero fill" changed 16,091 of 16,384 pixels of a file Pillow decodes cleanly.
  2. **RST0..7 or DNL between header segments:** libjpeg traces or skips them; the decoder raised a syntax error.
  3. **DRI with interval 0 and an unused DHT with Th=2:** libjpeg accepts both; the decoder said "unsupported".
  4. **Soft reset:** after it, STATUS and ERRCODE still showed an earlier file's error.
- **Fix:**
  1. Phase B substitutes symbol 0 with len 17 when no length matched, and STATUS bit13 is set as a warning. ERRCODE 4 is retired.
  2. The parser skips RSTn between segments and skips DNL.
  3. DHT tables with Th 2/3 are parsed without being stored; a scan that uses one is unsupported. DRI is accepted when its interval is 0.
  4. A soft reset clears the sticky bits and ERRCODE. The clear is an override at the end of the register process, so an AXI write in the same clock is not lost.

  The golden model got the same rules. New cases: `craft_bad_code` (the review's 128x128 scenario), `craft_hdr_rst_dnl_dri0_444`, and the directed test `soft_reset_clears_status`. All 368 + 448 files from both review passes that are inside the claim now decode exactly in RTL.

## B38 - Huffman formal: harness counter wrap, then an intractable one-piece BMC (formal, v3.0 stretch 3)
- **Check:** `make dec_formal`, the SymbiYosys proof that the table builder + parallel lookup (`dec_huff_lut`) equals a per-symbol Annex C decoder.
- **Symptom 1:** the first BMC run gave a counterexample. The cause was in the harness, not the RTL: its running symbol count `cum` was 9 bits, so 16 lengths x 255 symbols wrapped and the contract "at most 256 symbols" let an over-full table through. Fixed by making `cum` 13 bits; the RTL never sees such a table, because the parser rejects it (B30).
- **Symptom 2:** with the harness fixed, the one-piece BMC (16 BITS writes, 16-cycle build, then 16 comparators vs NS per-symbol matchers) ran for over 40 minutes at NS = 12 without an answer (`abc bmc3`; `smtbmc z3` ran out of memory at 15 GB).
- **Fix:** the combinational lookup moved into its own module `dec_huff_cmp` (no logic change; regression 8693/8693 after the split), and the proof was split at that boundary:
  - **A** (`formal/fv_huff_build.sv`): after the build, the tables `dec_huff_lut` hands to `dec_huff_cmp` equal the Annex C formulas (`formal/fv_huff_spec.svh`); the tables reach the harness through `` `ifdef FORMAL `` ports (Yosys has no hierarchical references, B3).
  - **B** (`formal/fv_huff_cmp.sv`): `dec_huff_cmp` on the formula tables equals the Annex C decoder written per length (codes of length L are the consecutive range first(L) .. first(L)+BITS[L]-1).

  Both close in minutes at the full contract (256 symbols, 8-bit BITS), and all five mutants FAIL (`reports/dec_formal.md`). The one-piece harness stays as a Verilator cross-check (`-DSIM`).

## B39 - huff_opt: K.2 adjustment lost an increment when j + 1 == i - 1 (RTL, v4.0)
- **Check:** G2 (RTL) smoke run, `scripts/run_opt_tgen.py`: a generation run never finished (harness timeout).
- **Cause:** the adjust step `bits[i] -= 2; bits[i-1]++; bits[j+1] += 2; bits[j]--` was written as four non-blocking updates in one clock. With j = i - 2 (the common case) `bits[i-1]` and `bits[j+1]` are the same entry, so only the last update (+2) survived instead of +3. The histogram went wrong, and the loop over bits[i] > 0 never ended.
- **Fix:** first merged the two updates (+3); the final version does the four updates in four clocks in C's order (B40), which also covers the overlap. Overflow (length > 32) and an impossible j = 0 now end the table with the error flag instead of looping. G2: 12 000 distributions == the C function, 0 mismatches.

## B40 - huff_opt: 9 k LUT4 for three 32-entry arrays (synthesis, v4.0)
- **Check:** `scripts/ppa.py synth`: core LUT4 15 803, outside the expected range (6 000 .. 15 000); `huff_opt` alone 9 010 LUT4.
- **Cause:** the per-length arrays (BITS histogram, real-symbol histogram, HUFFVAL offsets; 32 x 9 bits each) were register arrays indexed from up to 12 places per clock (the four K.2 updates, the histogram read-modify-write, the offset prefix sum, BITS output, code generation), each a 32:1 mux of 9 bits plus per-entry write decoders.
- **Fix:** one read/write index per array per clock (small LUT RAMs); the K.2 updates take four clocks (rare: only tables with codes longer than 16), the prefix sum uses an accumulator. `huff_opt` 2 432 LUT4, core 9 325. G2 rerun: 0 mismatches.

## B41 - out_mux DHT port connections commented out (integration, v4.0)
- **Check:** new directed OPTIMIZE scenarios (`run_opt_cases.py directed()`): every optimized file had all-zero DHT BITS / HUFFVAL bytes; the scan was right.
- **Cause:** a comment added to the `.opt(...)` connection of `out_mux` was placed before `.hv_raddr(...), .hv_rdata(...)` on the same line, so both ports were left unconnected (the RAM address stayed 0). `make lint` (Verilator -Wall, warnings fatal) reports it (PINMISSING + UNDRIVEN, checked by re-introducing the bug); it was introduced after the last lint run.
- **Fix:** comment on its own line; directed scenarios (two files back to back, OPTIMIZE then off, size change between passes, copies differ -> STATUS bit13 then recovery, soft reset between passes) are part of `make opt_sim` and of the coverage campaign.

## B42 - encoder Fmax 80 -> 48 MHz after adding huff_opt (timing, v4.0)
- **Check:** `make pnr`: the 50 MHz gate failed on seed 1 (48.1 MHz; seeds 2, 3: 53.2 / 51.5).
- **Cause 1:** node RAM (EBR, ~5.6 ns clock-to-out) -> code-length index mux -> LUT RAM read -> +1 -> write, all in one clock (the length histogram and HUFFVAL offset updates).
- **Fix 1:** the node and frequency RAM outputs are registered once more; scan, histogram and HUFFVAL pipelines take one more clock, chain-walk steps 3 clocks. 54.4 / 57.3 / 54.8 MHz.
- **Cause 2:** the next critical path was `nvals[9*t +: 9]` (and `nvals[9*dt +: 9]` in out_mux): Yosys maps `9*t` to a MULT18X18D, then muxes and a 9-bit compare behind it.
- **Fix 2:** explicit 4:1 selects: 60.7 .. 62.7 MHz.
- **Then, path by path (each step re-verified with G2 12 000 tables and G3 150 frames + 5 scenarios):**
  out_mux DHT length registered (62.8 .. 63.7); K.2 step indices registered (62.7 .. 64.5); the
  counter RAM output registered, with 2-deep write forwarding in the counting pipeline (65.8 .. 69.8);
  one registered BITS-table pointer instead of a 7-way index mux (70.1 .. 71.8); huff_enc split into
  three stages so the Annex K ROM / code RAM output is registered before the magnitude shift
  (**76.64 / 81.09 / 78.04 MHz**, 74.25 MHz met on all 3 seeds again, as in v3.1).

## B43 - encoder Fmax 52 MHz after adding the progressive path (timing, v4.1)
- **Check:** `make pnr` after the progressive engine went in: 52.16 / 55.45 / 55.43 MHz (gate passed, far below v4.0).
- **Path by path** (each step re-verified with the 120-frame progressive campaign, directed and stress frames):
  1. DC field: buffer output -> DC >>> Al -> difference -> size -> field -> counter-RAM address in one clock. Registered (t, difference, size: two more clocks per DC block) and the counter port registered (generation waits for it): 58.5 / 59.7 / 61.8 MHz.
  2. Coefficient buffer read: ~29 EBR banks muxed straight off the EBR outputs. Banked explicitly (4096 x 12), every bank output registered next to its EBR, then the registered bank mux (read latency 2 -> 3): 64.3 / 63.4 / 63.3.
  3. Per-coefficient decision: local RAM -> |c| (negation) -> >> Al -> compares. The local RAM now holds {sign, |c| >> Al}, computed during the load: 65.8 / 72.8 / 71.3.
  4. EOBRUN size (priority encoder, -1) registered (EOBRUN is stable for at least one clock before it is sent): **74.8 / 70.75 / 74.88 MHz**.
- **Remaining:** the critical paths are now in pre-v4 blocks (strip_reader / symbol_gen EBR reads), stretched because 198 of the 208 DP16KD are used (the coefficient buffer takes ~88). 74.25 MHz is met on 2 of 3 seeds; the 50 MHz gate on 3/3.

## B44 - v4.2 timing: restart logic on the OPTIMIZE miss path; placement noise dominates (timing, v4.2)
- **Check:** `make pnr` after the restart-interval RTL (DRI/RSTn): 75.68 / 71.15 / 74.43 MHz. Seed 2's critical path: huff_opt code RAM (EBR output) -> huff_enc code mux -> `miss` compare, which v4.2 had lengthened with the restart-token term (`!tok1`).
- **Fix kept:** `miss` (only a one-clock pulse into sticky STATUS bit13) is decided one stage later from the registered code `code2` and the stage-2 token flag. Result: 72.91 / 73.34 / 76.83 MHz. The optimize directed tests still see the miss (opt_sim directed, PASS).
- **Tried and reverted** (each verified functionally, none improved P&R):
  1. symbol_gen: the DC predictor selected and zeroed at fetch time (`f1_pred`, removing the tag and restart muxes before the DC subtract), plus out_mux: the huff_opt DHT byte registered (`hv_q`, 3 clocks per DHT byte): 66.31 / 73.95 / 72.02.
  2. Also out_mux `m_tdata` split into scan / non-scan registers with a 2:1 output mux: 67.76 / 71.05 / 75.52. The worst path moved to config -> header logic with 11.7 ns routing and 3.1 ns logic.
  Across these four builds the worst seed moved between 66 and 73 MHz with no trend: with 198/208 DP16KD used, placement noise is larger than any of these path cuts, so the simplest variant was kept.
- **Not done:** packing prog_store 3 coefficients per 36-bit word. Its 4096 x 12 banks already fill all 16 kbit of their 3 EBRs. The 36-bit mode would save only 9-12 of the 198 EBR and needs a 75+:1 x 36-bit bank mux, which costs more timing than it frees.
- **Status:** the 50 MHz gate passes on 3/3 seeds. 74.25 MHz is met on 1-2 of 3 seeds depending on the build (and on the checkout path, see README). The delivered v4.2 clean room (with the B45 fix) measured 75.23 / 67.46 / 61.45 MHz: the worst path is again out_fifo EBR -> m_tdata mux (7.0 ns logic, 9.2 ns routing), i.e. the same placement noise, at its low end.

## B45 - OPTIMIZE pass 2 accepted a changed RESTART interval (RTL, v4.2)
- **Found by:** the independent review of the v4.2 diff (reading the RTL against libjpeg; confirmed on the Verilator harness). The 120-frame campaign and the first 4 directed tests could not see it: they never change RESTART between the two passes.
- **Symptom:** OPTIMIZE, pass 1 with RESTART = 0, host writes RESTART = 2 (between the passes, when STATUS.busy reads 0, or even during pass 1), pass 2: the scan uses interval 2 with tables counted for interval 0. Result: a 572-byte file that equals no Pillow output, STATUS bit13 set (a DC difference without a code; not decodable). The other direction (2 -> 0) gave a decodable file with silently non-Pillow tables (STATUS 0).
- **Cause:** `p2_start` in `jpeg_enc_top` compared MODE / WIDTH / HEIGHT with pass 1 but not the interval, while `sh_ri` and out_mux's DRI are reloaded from `cfg_ri` at every frame start. The interval changes the statistics (DC predictor resets).
- **Fix:** pass 1's interval is latched (`p1_ri`) and must match for pass 2; otherwise the frame is a new pass 1, like a MODE / size change. Spec §7 and §9 updated (also: a soft reset keeps RESTART).
- **Regression (B45):** `make dri_sim` directed `optimize_restart_changed_after_pass1` (pass 1 at 0, RESTART = 2, two frames -> exactly one file == Pillow optimize, restart_marker_blocks = 2, STATUS bit13 clear).

## B46 - README gate table one run behind in `make all` (flow, v4.2)
- **Check:** the v4.2 clean room (`cleanroom/20261222_125041`) reported P&R 75.23 / 67.46 / 61.45 MHz in `reports/summary.md`, but its README gate table showed 72.91 / 73.34 / 76.83 MHz, an earlier run's numbers.
- **Cause:** in `make all` the `docs` step (scripts/make_docs.py, which fills the README gate table from `reports/summary.json`) runs before `summary`, which writes that file. In a fresh clone it therefore read the committed `summary.json` of the previous run. The other generated blocks (P&R, Fmax text) read `ppa.json` directly and were current.
- **Fix:** `make all` runs make_docs.py once more after `summary` (keeping summary's exit code). The delivered README was regenerated from the clean room's reports.
