# Bug log

Real bugs found during development, with the check that caught them.

## RTL / driver

| # | Bug | Symptom | Caught by | Fix |
|---|---|---|---|---|
| 1 | **Queue/producer deadlock.** The first producer pushed a window when its normalisation rectangle was complete (pixel row y+22), but the window also needs integral row y+24. A scale row can hold more candidate windows (149 at 320 px) than the queue (63 entries), so the queue filled with windows waiting for a row that the producer could not write because the queue was full. | 128x96 and larger frames never finished; 64x48 passed. | First end-to-end Verilator run with a cycle limit and a `DEBUG_HANG` state dump of the queue pointers. | Emit a window only after the token that writes its **last** integral entry (row y+24, column x+24): box sums from the column sums *before* the current row's update and the box ending at column dx-1. Every queued window is now immediately dispatchable (asserted in `haar_wq`). |
| 2 | **Scale index taken from the live FSM register.** The window sideband used `sidx` at the variance stage instead of a value carried with the token. When the last grid row of a scale produced a passing window, the FSM had already advanced to the next scale, so the record was labelled with the wrong scale. | With the full 25-stage cascade this almost never happens (the 84-frame quick regression passed); with a stage limit of 3, 1 of 16,183 windows came out as scale 18 instead of 17. | Coverage regression (`scripts/coverage_run.py`), which includes stage-limit frames compared with the golden model. | Carry the scale index through the token pipeline (`tsc[]`). Lesson: every field used after the issue stage must travel with the token. |
| 3 | **CSR coefficient window overlapped the second table bank for COEF_AW=14.** The coefficient region was 0x10000-0x1FFFF with an 8192-entry bank stride, but a 640x480 table needs ~11k entries, so bank 1 overwrote bank 0. | First 640x480 RTL frame did not match the golden model. | 640x480 Verilator run against the golden model. | Coefficient region moved to 0x20000-0x3FFFF with a 64 KB bank stride (16384 entries per bank). |
| 4 | **Simulation assertions were compiled out.** `sim/build.sh` passed `--noassert`, so the immediate assertions in `haar_wq`/`haar_producer` never ran. | No failure, but the checks were not checking anything (a false pass). | Self review while adding the dispatch-readiness assertion. | Removed `--noassert`; every regression now runs with assertions. |
| 5 | **Timing: 19.8 -> 50+ MHz.** First P&R estimate 19.8 MHz (4 engines) / 32.8 MHz (1 engine). Critical paths, in the order they were fixed: band EBR output mux -> two subtractors -> x3 in a DSP -> accumulator; float compare via two's-complement negation -> leaf shifter; dispatch pointer -> descriptor mux -> engine start -> engine resets; issue -> slot*321 in a DSP -> band address; stage-exit histogram read-modify-write; coefficient RAM output -> FB address; FB output mux -> interpolation multiply; abs(v) -> multiply. | nextpnr `--timing-allow-fail` reports. | nextpnr critical-path reports. | Register RAM outputs before arithmetic; sign/magnitude float compare; registered dispatch (with squash of a pending start whose window is cancelled); registered band addresses with a one-cycle-ahead write signal (`bw_en_next`); coefficient prefetch one cycle before issue; statistics updated one cycle after retire. Every change was re-run through the bit-exact regression. |

| 6 | **Reconfiguration not atomic.** Each register was latched at the next SOF on its own, so an SOF between two driver writes ran a frame with new W/H and old scale count or bank. The double-buffered tables had no "commit pending"/"active bank" readback, so two configuration changes before an SOF could overwrite the bank in use. | Wrong output with no error flag (review experiment: 6 records instead of 1). | Independent adversarial review. | `CTRL[3]` commit: the whole register set and the bank are loaded together at the next SOF; `CTRL[3]` reads 1 while pending, `STATUS[3]` gives the active bank; the driver protocol is documented in the README. |
| 7 | **SOF inside a frame kept the old configuration**, and a W=1 frame with a mid-frame SOF restarted with column counter 1, so it never finished. | Hang after a partial frame followed by a reprogrammed, smaller frame. | Adversarial review findings 3–4. | One "begin frame" path for every SOF beat: it applies a pending commit and sets the counters from the effective W/H. Covered by `restart_scenario` in the coverage regression. |
| 8 | **Overstated claims.** The headline fps came from a configuration that does not route, and the G4 worst case came from natural frames only (the many-faces stress frame is about 45 % slower). | Documentation / reporting. | Adversarial review findings 6–7. | README results are for the G7 gate configuration; perf includes stress frames; 4x2 is labelled simulation-only. |

## Packaging

- **Stale simulator image shipped.** `tests/cocotb/sim_build/sim.vvp`, an Icarus build of an
  older rsqrt that still had an `en` port, was committed by accident. In the clean room, cocotb
  reused it and the undriven `en` stalled the pipeline, so the test timed out. **Caught by G8**
  (clean-room `make all` from the zip); the same test passes from source. Fix: untrack
  build products and add `sim_build/`, `results.xml` and `*.vvp` to `.gitignore`.

## Test harness

- `tests/g2_rtl.py` used `ProcessPoolExecutor` with the default `fork` start method after the
  parent had used cv2 (which owns a thread pool): the forked workers deadlocked inside cv2.
  Caught because the quick regression made no progress (0% CPU). Fixed with the `spawn` context.
- `tests/g1_e2e.py` (G1, 2026-12-09) loaded the g1_raw raw-window caches for both sizes into
  one dict keyed by image name. Names such as `photo_astronaut` exist at both 320x240 and
  640x480, so 320x240 images got the 640x480 raw lists, which gave 248 false e2e mismatches.
  The cache is now keyed by `<w>x<h>/<name>`.

## Golden model

No golden-model bugs were found: every G1 oracle comparison against OpenCV 4.14.0.94 is
0-mismatch (`build/reports/g1_summary.md`).
