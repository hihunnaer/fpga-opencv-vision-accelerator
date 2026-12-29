# Top-level / integration notes (isp_top, AXI-Lite, guard, 3A datapath stages)

## Architecture as built

```
s_axis -> frame_guard -> blc -> win5#1 -> dpc -> wb -> win5#2 -> demosaic -> ccm -> gamma -> csc -> skid_buffer -> m_axis
                                                  \-> awb_stats (post-DPC, pre-WB)
```

* `ce` = `skid_buffer.in_ready | dp_rst`, implemented as its own flop
  (`ce_r <= rst | flush_next | in_ready_next`, asserted equal in simulation) so
  that the high-fanout enable stays a register output; `in_ready` is a flop:
  `in_ready <= (count_next <= 1)`. With `m_axis_tready` = 1 the buffer never
  holds 2 entries, so `ce` stays 1. During the datapath reset `ce` is forced
  to 1 (flush) and pushes into the skid buffer are blocked.
* `s_axis_tready = ce & state` (ACTIVE: ce; IDLE/DROP: `ce & enable & pipe_empty`;
  FILL/HOLD: 0). It does not depend combinationally on `tuser`/`tdata`.
* `pipe_empty` = exact in-flight pixel counter (incremented when the guard emits a
  pixel, decremented when a pixel leaves the csc stage, so it works whatever the
  internal latencies of dpc/demosaic) `& !win5#1.busy & !win5#2.busy`.
* Shadow set: `rtl/shadow_regs.sv` (303 bits: bypass, W, H, RAW_BITS, phase,
  DPC_T, BL0..3, gains, demosaic mode, CCM, CSC mode, AWB thresholds), latched by
  the guard's `start` strobe. The guard keeps its own W-1/H-1 latched at the same
  strobe.
* Drop flag: win5 sideband bit; ccm/gamma/csc carry `{eof, eol, sof, drop}`.
  Drop beats are not pushed into the skid buffer. dbg taps are drop-gated too.
  `FRAMES_OUT` counts m_axis handshakes of a beat that carries eof.
* Datapath reset = `rst | CTRL.soft_reset`, stretched to 32 cycles (ce is 1
  during it), so every pipeline register is flushed, including the ones without
  a reset. Sticky error bits, counters, STATUS, the register file **and the
  output skid buffer** are only reset by `rst` (review round 1, F1: a soft
  reset used to clear the skid buffer and withdraw an offered m_axis beat);
  the AWB visible bank is cleared by a soft reset.
* Soft abort (review F2): `fr_open` is set by the guard's `start` and cleared
  when the frame's eof pixel is pushed into the skid buffer or the guard
  aborts the frame. A soft-reset pulse while `fr_open` (or together with a
  `start`) raises `ev_soft_abort`: FRAMES_DROPPED++ and sticky STATUS[5].
* AXI-Lite: AW/W accepted independently, one outstanding write, byte strobes
  honoured (GAMMA_DATA needs `wstrb[0]`), reads have a fixed 2-cycle internal
  latency (gamma port B is a synchronous RAM read). Unmapped reads return 0,
  responses are always OKAY.
* AWB handshake (review F11, F5): `awb_stats.done` (last pixel of a non-aborted
  frame, combinational) and `axil_regs.stats_accept = !stats_ready | ack_now`
  meet in the same cycle. Accepted: the visible bank is updated and
  `stats_ready` set (wins over the ack). Not accepted: the visible bank stays
  frozen, `stats_overrun` is set. The bank therefore never changes while
  `stats_ready` = 1.

### Latencies (ce cycles)

| stage | latency |
|---|---|
| frame_guard output register | 1 |
| blc | 1 |
| win5 (each) | window k is out 2 ce-cycles after the step that consumes input k+2W+2 |
| dpc | 2 |
| awb_stats | 2 (`done` and the bank update in the cycle of the eof pixel's accumulate) |
| wb | 3 |
| demosaic | 3 |
| ccm | 4 |
| gamma | 2 (output register added after P&R: RAM clk-to-out + CSC multiplier was the critical path, see reports/ppa.md) |
| csc | 4 |
| skid buffer | 1 |

Input pixel k reaches m_axis about 2*(2W+2) + 24 ce-cycles after it is accepted.
Measured frame period with back-to-back frames, TVALID=TREADY=1:
W*H + 4W + 40 cycles (64x48: 3368, 91.2 %; 640x480: 309800, 99.2 %;
1920x1080: 2081320, 99.63 %). See `reports/throughput.csv`.

### Small deviations / interpretations (please review)

* In DROP the guard discards beats only once the pipeline is empty (tready is
  `ce & enable & pipe_empty`, the same as IDLE). This keeps tready independent of
  tuser. The set of accepted beats, and so all outcomes, are unchanged; only the
  timing differs from "tready high".
* A held mid-frame SOF beat (HOLD state) also waits for `CTRL.enable=1`
  (directed test `dir_hold_enable`).
* When enable=0, non-SOF beats in IDLE/DROP are not consumed either.

## Real bugs caught by the checks

| # | bug | caught by |
|---|---|---|
| 1 | **CSC luma overflow**: `pg1 = G*9617` was 21 bits, but 255*9617 = 2 452 335 needs 22, so Y/Cb/Cr were wrong for bright greens. | Verilator bit-exact harness (first smoke run): m_axis mismatched while the `dbg_gam` tap matched, which pointed at csc. |
| 2 | **`rtl/isp_regs.svh` include guard**: the header defines *module-scoped* localparams behind a global `` `ifndef ISP_REGS_SVH``, so the second module that includes it (isp_top after axil_regs) got no definitions. | Verilator lint (elaboration errors). Workaround: `` `undef ISP_REGS_SVH`` before each include. **Suggestion for regmap.py owner:** emit the header without the include guard. |
| 3 | **Icarus 12 `$onehot0({a,b,...})` bug**: on a concatenation it returns 0 even when all bits are 0, so the frame_guard simulation assertion fired on every cycle under Icarus (Verilator was fine). Replaced with `(v & (v-1)) == 0`. | Icarus unit test `tb/unit/run_unit_top.sh`. A test-infrastructure bug surfaced at the same time: the runner first reported PASS despite the assertion `ERROR:` lines. It now fails on any `ERROR`. |
| 4 | **Extra DSP in WB** (and a potential one in BLC): the variable part-select `gains[col*12 +: 12]` inferred a `$mul`, which mapped to a second MULT18X18D (WB is specified with one multiplier). Replaced with explicit muxes. | Per-module `synth_ecp5` resource check (not a gate). |
| 5 | **Formal harness bug in shadow_regs**: `f_pv` had no initial value, so it was unconstrained at step 0 and gave a spurious counterexample. | SymbiYosys (smtbmc z3 BMC and abc pdr) on the hooks. |
| 6 | **Dead code** (no functional effect): the skid buffer's push&pop-at-count==2 arm (unreachable: push needs count <= 1) and CSC's lower clip (`s < 0` is impossible: min (R-Y)*11682 = -2091078 > -2105344). Removed. Both are covered by assertions, and for the skid by the formal proof. The guard's unreachable `default` is marked coverage_off. | Line coverage (`tb/verilator/coverage.py`). |

Mutation checks (not bugs, evidence that the tests bite): forcing the shadow
latch on every cycle fails 10/15 runs of the quick subset; dropping the
in-flight counter from `pipe_empty` fails 15/15. A corrupted expected beat or
register value is reported by the harness, and an off-by-one in the guard's
x counter makes the abc-pdr proof fail.

No bugs were found in `win5.sv`, `dpc.sv` or `demosaic.sv`. They pass every
bit-exact run, including the 2x2, 2xN, Nx2 and 2048-wide frames.

## Formal hooks (for the formal developer)

* `skid_buffer.sv` (`ifdef FORMAL`): `anyconst` beat index N is the N-th output
  with the same data; occupancy = accepted − delivered; out_valid held and
  out_data stable while stalled. abc pdr: PASS (W=4).
* `frame_guard.sv` (use `chparam -set MAX_W 8 -set MAX_H 8`): counters in range;
  the guard's position equals a model of the open frame; every frame handed to
  the datapath has exactly W*H pixels; starts happen only when the pipeline is
  empty; fill only after an abort; tready is low in FILL/HOLD; err is one-hot;
  sticky = (old & ~clr) | err. abc pdr: PASS in about 1 s. smtbmc z3 BMC is very
  slow and memory-hungry on this module (more than 7 GB at depth 16); prefer pdr.
* `shadow_regs.sv`: after reset shadow == RST; after a latch shadow == the
  previous `live`; otherwise unchanged. abc pdr and z3 BMC: PASS.
* Every hook has `f_init` (initial 1) with `assume(rst)` in the first cycle
  (frame_guard: `rst && sticky_rst`).

## Resource snapshot (yosys 0.33 `synth_ecp5 -top pnr_wrapper`, not a gate)

DP16KD 28 (gamma 12 = 4 per table, win5 2 x 8), MULT18X18D 15 (ccm 9, wb 1,
csc 5), LUT4 3499, TRELLIS_FF 4323, CCU2C 821.
