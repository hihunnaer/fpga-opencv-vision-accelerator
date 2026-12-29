# Formal verification notes (SymbiYosys)

`make formal` runs every task below plus the RTL mutants and writes
`reports/gates/formal.json`. It takes about 2 minutes on the shared 4-vCPU
machine, with at most 2 solvers at a time (`FORMAL_JOBS`). Use
`make -f mk/formal.mk formal-<target>` to run one target without writing the gate.

Toolchain: Yosys 0.33 (apt), SymbiYosys built from the `yosys-0.33` tag
(`tools/sby/bin/sby`), z3 4.8.12, yosys-abc. Only two engines are used:
`smtbmc z3` and `abc pdr`. When abc pdr finds a counterexample, z3 replays
it (`aigsmt z3`), because yices is not installed.

| File | Content |
|---|---|
| `formal/{skid_buffer,frame_guard,shadow_regs}.sby` | tasks |
| `formal/*_props.sv` | formal-only top modules that instantiate the DUT (no `bind` in Yosys 0.33) |
| `formal/mutants.py` | RTL mutants for the non-vacuity check |
| `formal/run_formal.py` | driver: runs the tasks and mutants, reads each `status` file, writes the gate |
| `mk/formal.mk` | `formal`, `formal-<target>`, `formal-clean` |

Work directories: `build/formal/<target>_<task>/` (counterexample and cover
traces are in `engine_0/*.vcd`).

## Method

* The properties are clocked immediate assertions in the wrapper. They use the
  DUT ports only, so they treat it as a black box. Cycle 0 assumes reset
  (`f_past_valid`).
* The RTL is read with `read_verilog -sv -nosynthesis`. Its
  `` `ifndef SYNTHESIS `` sanity asserts are therefore checked as well. Its
  `` `ifdef FORMAL `` block is checked only in the `emb_*` tasks (`read -formal`).
* **White-box helpers** (tag `wb`). Yosys 0.33 has neither `bind` nor
  hierarchical references. The wrapper therefore declares undriven `w_*`
  wires, and the .sby script connects them after `flatten` with
  `connect -set w_x dut.x`. They are used only for extra invariants about the
  internal state (state, x, y, wm1/hm1, hold_after, hold_data, count, s1).
  These invariants make the property set k-inductive. They also keep the
  frame_guard BMC linear in depth: without them, each BMC step took about
  twice as long as the step before, and depth 24 was out of reach. The
  `*_bb` / `prove` tasks without `wb` show that the port-level properties hold
  on their own.
* **z3 4.8.12 workaround (frame_guard).** With the word-level model, z3 needs
  more than 30 s and several GB just to *parse* the `define-fun` transition
  function of frame_guard, so even BMC step 0 never finishes. The cost grows
  roughly exponentially with the number of state registers that are
  conjoined. The .sby therefore bit-blasts the model after prep
  (`flatten; techmap; opt -fast; aigmap; opt_clean`). After that, z3 parses
  the model instantly. `smtbmc --unroll` also works, but BMC is about 10x slower.

## Results (last run)

| target | task | mode | engine | depth | result | s |
|---|---|---|---|---|---|---|
| skid_buffer | bmc | bmc | smtbmc z3 | 24 | PASS | 2 |
| skid_buffer | prove | prove | abc pdr | unbounded | **PASS (proven)** | 1 |
| skid_buffer | kind (wb) | prove | smtbmc z3 | k = 8 | **PASS (k-induction converges)** | 1 |
| skid_buffer | cover | cover | smtbmc z3 | 16 | 6/6 reached | 1 |
| skid_buffer | emb_bmc | bmc | smtbmc z3 | 20 | PASS (incl. RTL's own props) | 37 |
| frame_guard | bmc (wb) | bmc | smtbmc z3 | 24 | PASS | 60 |
| frame_guard | prove (wb) | prove | abc pdr | unbounded | **PASS (proven)** | 8 |
| frame_guard | prove_bb | prove | abc pdr | unbounded | **PASS (proven, ports only)** | 9 |
| frame_guard | kind (wb) | prove | smtbmc z3 | k = 6 | **PASS (k-induction converges)** | 3 |
| frame_guard | cover | cover | smtbmc z3 | 40 | 13/13 reached | 12 |
| frame_guard | emb_bmc (wb) | bmc | smtbmc z3 | 20 | PASS (incl. RTL's own props) | 51 |
| frame_guard | emb_prove (wb) | prove | abc pdr | unbounded | **PASS (RTL's own props proven)** | 9 |
| frame_guard | rst_quiet | bmc | smtbmc z3 | 12 | FAIL, **expected** (finding F1) | 1 |
| frame_guard | drop_ready | bmc | smtbmc z3 | 16 | FAIL, **expected** (finding F2) | 1 |
| frame_guard | cfg_oob | prove | abc pdr | - | FAIL, **expected** (finding F3) | 1 |
| frame_guard | cfg_big | prove | abc pdr | - | FAIL, **expected** (finding F3) | 4 |
| shadow_regs | bmc | bmc | smtbmc z3 | 24 | PASS | <1 |
| shadow_regs | prove | prove | abc pdr | unbounded | **PASS (proven)** | <1 |
| shadow_regs | kind | prove | smtbmc z3 | k = 4 | **PASS** | <1 |
| shadow_regs | cover | cover | smtbmc z3 | 8 | 3/3 reached | <1 |
| shadow_regs | emb_bmc | bmc | smtbmc z3 | 20 | PASS (incl. RTL's own props) | <1 |

The gate passes when every proof and cover task passes, every expected-FAIL
task fails, and every applied mutant is killed.

Not in the gate: the skid buffer's embedded `ifdef FORMAL` block (an 8-bit
anyconst-index scoreboard) passes BMC at depth 20, but neither abc pdr nor
k-induction converges on it within 10 minutes. The 8-bit beat counters are
the likely reason. The wrapper's tagged-token scoreboard checks the same
property and is proven unbounded.

## What is proven

### skid_buffer (W = 27, as instantiated in isp_top)

* **Occupancy model:** `occ` = accepted − emitted. Proven: `occ <= 2`,
  `out_valid == (occ != 0)` and `in_ready == (occ <= 1)`. So in_ready is the
  registered "a push this cycle is always accepted" promise, and the buffer
  never overflows or underflows.
* **No loss, duplication, reordering or corruption.** The solver tags an
  arbitrary push (anyseq) and records its data and the number of beats queued
  in front of it. That beat must be at the head with the same data exactly
  when all beats in front of it have left. Because the tag is arbitrary,
  every beat of every trace is covered, and the occupancy model rules out
  extra beats.
* **AXI-Stream master rules:** if `m_tvalid && !m_tready`, then in the next
  cycle `m_tvalid` is still high and `m_tdata` is unchanged.
* **Full throughput:** if `in_ready && out_ready` in a cycle, then `in_ready`
  is high in the next cycle.

### frame_guard (MAX_W = MAX_H = 8, WIDTH/HEIGHT any value in 2..8, may change at any time)

The wrapper contains two independent models:

* **(M) Beat-level reference model of `golden/isp_ref.py::guard_stream`**,
  driven by the accepted beats (`s_valid & s_ready`). For every accepted beat
  the guard raises exactly the event the model predicts: frame start,
  missing_sof (IDLE only), mid_sof, early_eol, late_eol, pixel, or a silent
  discard in DROP. With no accepted beat, `err == 0`. `err` is one-hot0, so
  ERRORS increments by exactly 1 per error event. The ERRORS, FRAMES_IN
  (counting a pending held SOF) and FRAMES_DROPPED counters built from the
  guard's outputs, the same way axil_regs builds them, are equal to the
  model's counters. While a mid_sof beat is held, `s_ready` is low, and the
  held beat (with its data) starts the next frame.
* **(O) Output-frame monitor** driven by `start`, `abort`, `emit` and `o_*`:
  * `start` happens only when the previous frame is complete and
    `pipe_empty && enable && ce` hold. Pixels are emitted only inside an open
    frame, so pixel 0 is the only SOF position. Every frame has exactly W×H
    pixels, where W and H are latched at its start, and positions are in
    raster order.
  * Every beat forwarded as a pixel has `tuser == (pixel 0)` and
    `tlast == (x == W-1)`.
  * There is at most one abort per frame. Fill (drop) pixels occur only after
    an abort and form the suffix of that frame. While the aborted frame is
    open, `s_ready` is low and every `ce` emits one fill pixel. A fill never
    exceeds W×H pixels.
  * `o_data` is the input data for a real pixel, the held SOF data for a
    hold start, and 0 for a fill pixel. `o_drop`, `o_xodd` and `o_yodd` match
    the position. `o_valid` follows `emit` on `ce` and holds otherwise.
    `emit` implies `ce`.
  * `in_frame == frame open || held SOF pending`. The internal counters
    (`wb`) stay in range and equal the monitor's x/y/W−1/H−1.
* **Sticky bits:** `err_sticky(t+1) == (err_sticky & ~err_clr) | err`, and
  0 after `sticky_rst`. So every error event sets its bit, and only W1C or a
  hard reset clears it.

### shadow_regs (W = 13, RST = 0x0A5C)

The shadow copy equals RST after reset. After a latch strobe it equals the
live value of that cycle, and otherwise it holds. Equivalently, it changes
only on the strobe or on reset.

## Non-vacuity

* **Covers:** every cover statement is reached. Covered cases include:
  buffer full, backpressure, pass-through, the tag leaving after a stall,
  sustained traffic, good frames (two in a row), a fill completing an aborted
  frame, each of the 4 errors, a held-SOF restart, an aborted frame followed
  by a good one, a silent DROP discard, a sticky bit cleared by W1C, a
  max-width frame, and a strobe changing the shadow.
* **Mutation:** `formal/mutants.py` holds 19 single-edit RTL mutants (6 skid,
  10 guard, 3 shadow). Each is applied to a scratch copy, never to `rtl/`,
  and checked with the port-level (black-box) pdr task. **19/19 are killed**,
  and the gate records the killing assertions. All skid and shadow mutants
  are caught by wrapper assertions. The overflow and valid-drop mutants also
  trip the RTL's own sim asserts.
  If the RTL text changes so that a mutant no longer applies, the run reports
  it as `stale`, and **a stale mutant fails the gate** (review round 1, F9):
  the gate requires every mutant to apply (`applied == total`), every applied
  mutant to be killed, and at least one kill per target. An RTL edit that
  invalidates a mutant pattern therefore has to update `formal/mutants.py` in
  the same change.

## What is and is not formally proven about the shadow registers (review round 1, F15)

The requirement is "every pixel of a frame is processed with the register
values latched at its SOF". It is covered by three pieces, and only the first
two are formal:

| Piece | Evidence | Kind |
|---|---|---|
| (a) `frame_guard` raises `start` only when the previous frame is complete and `pipe_empty && enable && ce` hold; between two starts exactly W×H pixels are emitted | `frame_guard` `prove_bb` (abc pdr, unbounded, MAX_W = MAX_H = 8, port-level). `pipe_empty` is a **free input** there: the proof says the guard respects it, not that it is correct | formal |
| (b) `shadow_regs` changes only on its `latch` strobe (or reset) and then equals the live value | `shadow_regs` `prove` / `kind` | formal |
| (c) isp_top integration: `latch` is wired to the guard's `start`; every datapath consumer reads the `s_*` (shadow) copies and never the `l_*` (live) ones; `pipe_empty` (exact in-flight counter between the guard output and the CSC output, plus `win5#1/#2.busy`) is really empty when it says so; guard and shadow latch apply the same WIDTH/HEIGHT clamp | code inspection; `isp_top` simulation assertions (`inflight` never underflows, `inflight == 0` at every `start`); the bit-exact regression (every run with a configuration change between frames, `dir_shadow_input`: WB gains + CCM + all other RW registers written while frame k's **input** is still streaming, frame k and k+1 bit-exact with their own configuration); mutants (latch forced every cycle fails 10/15 quick runs; `inflight` removed from `pipe_empty` fails 15/15) | **simulation only** |

So "start only when the pipeline is empty" is proven for the guard, but the
statement "no datapath valid bit is set when `start` fires" is **not** proven
at the isp_top level; an isp_top-level (reduced MAX_W) proof of it was not
attempted in this round (the datapath, with two line-buffer windows, is far
beyond what the frame_guard proof needed even after bit-blasting). Also not
formally covered: the gamma tables (not shadowed by design, see spec §3.8),
the AWB statistics hand-shake (STATUS.stats_ready/overrun priority) and the
soft-reset accounting (STATUS.soft_abort); those are covered by directed
simulation tests (`dir_stats_race`, `dir_softreset_*`, `dir_gamma_midframe`)
with simulation mutants.

## Findings (RTL vs. spec), for the integrator

These are kept as **expected-FAIL** tasks: they pass the gate *because* they
fail. Once the RTL or spec is fixed, the task flips to an unexpected PASS,
and its `expect fail` should then be removed. The RTL was **not** edited.

**F1 — frame_guard accepts beats and raises events while `rst` (= isp_top
`dp_rst`) is high.** `s_ready` (frame_guard.sv:74), `start`, `err` and
`abort` are decoded combinationally from `state` and are not gated by `rst`.
In isp_top, `dp_rst` is stretched to 32 cycles after `CTRL.soft_reset`
(isp_top.sv:80). After the first of those cycles the guard is in IDLE, and
`ce` = 1 (the skid buffer resets `in_ready` to 1). `pipe_empty` = 1 as well,
because `inflight` and the window generators are reset. So
`s_axis_tready == CTRL.enable` for about 31 cycles while the datapath is held
in reset. Every beat accepted in that window is lost. Its event still fires:
* a non-SOF beat raises missing_sof. The sticky bit is set, because
  `err_sticky` is reset only by the hard reset, and ERRORS increments
  (axil_regs.sv:258 counts `|g_err` with the hard reset only).
* an SOF beat pulses `start`. FRAMES_IN increments (axil_regs.sv:255) and the
  shadow registers latch (isp_top.sv:144). But the frame never starts,
  because the FSM stays in IDLE, and the rest of that frame then raises
  missing_sof. The result is that FRAMES_IN ≠ FRAMES_OUT + FRAMES_DROPPED.

The counterexample (`build/formal/frame_guard_rst_quiet`) is: step 1,
`rst=1`, state IDLE, `ce=enable=pipe_empty=1`, `s_valid=1`, no SOF, gives
`s_ready=1` and `err=missing_sof`. Suggested fix: qualify `s_ready` and
`ev_start_hold` with `!rst` in frame_guard, or `s_axis_tready` with
`!dp_rst` in isp_top.

**F2 — DROP does not discard with tready high (spec §3.1).** The spec says
"DROP: discard beats (tready high) until an SOF beat". The RTL uses
`s_ready = ce & enable & pipe_empty` in DROP (frame_guard.sv:74), so after
an EOL-error abort the input stalls until the pipeline has drained, which
takes 2·W+2 cycles plus the pipeline depth. With `CTRL.enable=0` it stalls
indefinitely instead of discarding. No data is corrupted. Throughput and
the documented behaviour differ. AXI-S does not allow TREADY to depend on
TUSER, so the RTL cannot discard non-SOF beats while holding back an SOF.
The likely fix is in the spec: "tready follows `enable & pipe_empty`". The
alternative is an RTL change that accepts and drops non-SOF beats while
holding the SOF in a skid register. The counterexample is in
`build/formal/frame_guard_drop_ready`.

**F3 — WIDTH/HEIGHT outside 2..MAX are not rejected, and the guard can lock
up.** axil_regs.sv:202-203 store any 12-bit value. regmap.md documents
2..2048, but no RTL enforces it. frame_guard compares the XW/YW-bit counters
with `wm1`/`hm1` (frame_guard.sv:65-66, 131-132):
* **WIDTH > MAX_W or HEIGHT > MAX_H, or a value of 0 (wm1 = 0xFFF):**
  `x_last` or `y_last` can never be true, because the counter wraps first. A
  correct frame never completes. Once any error aborts the frame, FILL never
  ends, and `s_axis_tready` stays low until a reset: **a pipeline hang
  caused by a firmware misconfiguration.** The `cfg_big` counterexample is
  HEIGHT = 9 with MAX_H = 8: fill pixels continue past W×H (19 > 18 and
  counting) while y wraps from 7 to 0.
* **WIDTH = 1 or HEIGHT = 1:** start sets x = 1 ("W >= 2"), so a frame or
  fill runs 2^XW positions per line, and the frame size is not W×H. This is
  the `cfg_oob` counterexample: W = H = 1, and the fill of an aborted frame
  emits 2+ pixels.

Suggested fix: clamp or reject in axil_regs (WIDTH/HEIGHT := clamp(2, MAX)).
Alternatively, have frame_guard refuse to start (raise an error and stay
IDLE) when the latched size is out of range. The spec should state which.

Other observations (not failures): the HOLD restart also requires
`CTRL.enable` (frame_guard.sv:98). The spec mentions only the empty
pipeline. This is harmless, but it is not documented.

## Limitations

* frame_guard is checked at MAX_W = MAX_H = 8. The models use 4-bit positions
  and support MAX ≤ 15. The logic is parameter-generic (XW/YW from
  `$clog2`), but the 2048 instance itself is not checked. F3 is a
  consequence of that parameterisation and applies equally at 2048.
* `pipe_empty`, `enable`, `ce` and the cfg inputs are free inputs. That
  over-approximates isp_top (for example, `pipe_empty` can rise right after
  a start). The real `pipe_empty` and `inflight` accounting in isp_top is
  not verified here.
* Only the three leaf modules are covered. Nothing here checks isp_top
  composition, the AXI4-Lite block, or the datapath stages.
* The frame_guard properties that check events (M), forwarded pixels and
  `o_*` contents are evaluated only when `rst` is low. F1 covers behaviour
  during reset. The state invariants and counter relations are checked in
  every cycle.
* The frame_guard BMC and k-induction tasks rely on the white-box invariants.
  They are sound, because they are asserted (proven) and not assumed. The
  pdr task `prove_bb` shows that the port-level properties alone are proven.
  The `connect -set` lines depend on the internal names `dut.state`, `dut.x`
  and so on. If one is renamed, the script errors out; it cannot pass
  silently.
* shadow_regs is checked at W = 13, not at the 303-bit isp_top instance.
  The logic is bit-parallel and identical per bit.
