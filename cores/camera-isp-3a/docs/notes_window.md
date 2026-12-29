# Window path design notes (win5, dpc, demosaic)

Files: `rtl/win5.sv`, `rtl/dpc.sv`, `rtl/demosaic.sv`; tests in `tb/unit/`
(`run_unit_window.sh` -> `reports/gates/unit_window.json`).

## win5: border handling

The generator runs over steps `(xs, ys)` with `ys = 0 .. H+2`. Steps with
`ys < H` consume an input pixel. Steps with `ys >= H` are drain steps that run
by themselves, one per `ce` cycle. Step `(xs, ys)`:

1. reads the 4 cascaded line buffers at column `xs` (rows `ys-1 .. ys-4`),
2. builds the vertical 5-pixel column for centre row `ys-2` and pushes it into
   a 5-deep column shift register,
3. if its raster index is `>= 2W+2`, emits the window whose centre is the next
   output coordinate. Output `k` therefore comes from step `k+2W+2`.

Both reflect-101 directions use the same rule. With centre `c` and frame size
`N`, tap `d` is taken from source position `c + 2 - reflect(c + d, N)`, where
position 0 is the newest row or column. That position is always in 0..4, so
the reflection is a small mux on registered flags and needs no extra
buffering:

| tap | normal | c=0 | c=1 | c=N-2 | c=N-1 |
|---|---|---|---|---|---|
| -2 | 4 | 0 (N=2: 2) | 2 | | |
| -1 | 3 | 1 | | | |
| +1 | 1 | | | | 3 |
| +2 | 0 | | | 2 | 4 (N=2: 2) |

Each tap needs a 3:1 or 2:1 mux. Vertical muxes sit between the line-buffer
read and the column register. Horizontal muxes sit between the column shift
register and the `out_win` register. The flags are compares done one stage
earlier. Columns pushed outside the frame are never selected, so they are
harmless. These are the first 2 pushes of a row (the previous row's right
border) and the 2 virtual pushes at the end of the drain. Stale rows from the
previous frame in the line buffers are never selected either. Reflection
preserves CFA parity; a test checks this on the RTL output.

## Latencies (all in ce-cycles; ce=0 freezes everything)

| module | latency | notes |
|---|---|---|
| win5 | step + 2 | window k: `out_valid` is high after the 2nd ce-edge following the consumption of pixel k+2W+2 (or the matching drain step). Drain is 2W+2 steps, one per ce cycle. |
| dpc | 2 | `in_valid` at ce-edge E0 -> `out_valid` from E2 |
| demosaic | 3 | `in_valid` at E0 -> `out_valid` from E3 |

`busy` = frame in progress OR any internal valid bit (s1, s2, out_valid). When
`busy==0` the module holds nothing, so a new frame may start in that cycle; the
tests do exactly that.

Interface notes for the integrator:
* `dpc` and `demosaic` have an extra `rst` input. The task's port list does not
  include it. It only clears the valid bits.
* Both have a `SBW` parameter (default 1).
* `dpc` uses `dpc_t` and `bypass` in stage 2. `demosaic` uses `cfa_phase` in
  stage 1 and `mode`/`bypass` in stage 3. All of these must be frame-static
  (shadow registers).
* DPC middle-two network: the spec asks for a 5-comparator network. Only
  `m1 + m2` is needed, and that sum does not depend on their order, so the
  final ordering comparator is dropped. It is also not needed for the global
  min/max. That leaves 4 comparators in 2 levels: `max(min(a,b),min(c,d))` and
  `min(max(a,b),max(c,d))`. The `(n,s)` and `(w,e)` pair comparators are shared
  with the max8/min8 tree.
* demosaic is shift-add only (0 MULT18X18D).

## Resources (Yosys 0.33 `synth_ecp5`, standalone)

| module | LUT4 | FF | CCU2C | PFUMX/L6MUX | DP16KD | LUT-RAM |
|---|---|---|---|---|---|---|
| win5 (DW=12, SBW=1, MAXW=2048) | 840 | 883 | 71 | 195 / 11 | **8** (2 per 2048x13 line buffer) | 0 |
| dpc | 261 | 127 | 94 | 36 / 0 | 0 | 0 |
| demosaic | 799 | 379 | 195 | 338 / 192 | 0 | 0 |

nextpnr-ecp5 (LFE5U-45F, out-of-context, seed 1): win5 101 MHz, dpc 109 MHz,
demosaic 123 MHz. All pass the 50 MHz target.

## Tests (`tb/unit/run_unit_window.sh`, ~8 s)

* Lint: Verilator `-Wall` (waivers only for LSBs dropped by rounding shifts and
  for the unused sideband of line buffer 3), Yosys
  `proc; check -assert`, Icarus `-g2012` parse.
* Verilator harness `tb_window.cpp` on `tb_window_top.sv` (win5 -> dpc and win5
  -> demosaic in parallel), built with `--assert`. The Python driver
  `run_window.py` generates the frames and expected streams (np.pad reflect /
  `isp_ref.stage_dpc` / `isp_ref.stage_demosaic`). It compares every output beat
  and writes the gate.
* Sets:
  * tiny: W 2..9 x H 2..7 x 4 phases x 3 contents (576 frames), plus a second
    pass (192 frames).
  * large: 2048x4, 2048x2, 2048x5, 2047x3, 640x8, 1000x5, 37x29, 2x64, 64x2.
  * medium: 60 random sizes up to 96x40.
* Flow control: random ce (always on / random / bursty with stalls up to 300
  cycles, including during the drain) and random `in_valid`. Back-to-back
  frames use either zero gaps (the next frame's first pixel arrives in the
  cycle `busy` drops; W/H change at that moment) or random idle gaps with
  configuration changes. The harness also flags `busy` low while windows are
  pending, hangs, and extra outputs.
* "coord" frames hold unique pixel values. For these, the source pixel of every
  RTL tap is identified and its CFA parity is checked.
* Result: 837 frames, 124,238 windows (3.1 M taps), 124,238 DPC and demosaic
  outputs; 5,586 DPC fires and 118,652 no-fires; 0 mismatches.
* Mutation check (19 hand-injected RTL bugs, run with `--quick`): all 18
  non-equivalent mutants were caught. These include reflect-mux errors for N=2,
  missing ce gating of the line-buffer write, `busy` not covering the pipeline,
  a drain one step short, a wrong EOF, sideband from the wrong row, DPC
  `>`/`>=` and signedness, rounding, the clamp bound, a CFA phase-bit swap,
  Gr/Gb swap and the kd coefficient. The one survivor (line-buffer read enable
  `ce` instead of `step`) is functionally equivalent.

## Bugs found (for docs/bug_log.md)

No functional RTL bug in the delivered window path was caught by these tests.
The design passed the first full run. The mutation run above is the evidence
that the tests can catch bugs.

Issues hit during development:
* Lint, `verilator -Wall`: UNUSEDSIGNAL on LSBs dropped by `>> 1`, `>> 2` and
  `>>> 4`, and on the sideband bits of line buffer 3. Waived with comments.
* Icarus 12: "constant selects in always_* processes are not supported"
  (sorry). Fixed by moving those selects and function calls to continuous
  assigns.
* Test infrastructure: the C++ source path given to `verilator --build` must be
  absolute when `-Mdir` is elsewhere ("No rule to make target").
