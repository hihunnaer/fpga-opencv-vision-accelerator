# cocotb unit-tap tests (Icarus)

```sh
. .venv/bin/activate
python tb/cocotb/run.py            # all tests, about 15 s
python tb/cocotb/run.py -k ties    # tests whose names match a regex
```

`run.py` builds the real `sgm_top` (D=16, PATHS=4, AW=10, `-DSIM_ASSERT`) with Icarus
Verilog into `build/cocotb/`. It runs `test_taps.py` and writes `reports/cocotb.json`, which
holds the per-test, per-tap counts of compared pixels and values, the mismatches, the cycle
and stall counts, and the WTA ties seen. It exits non-zero in any of these cases:

- a test fails
- a tap compared nothing
- a tap has a mismatch, a missing pixel or a duplicate pixel
- an `overflow` `$error` appears in the simulation log
- a per-test result is missing

## Method

- The testbench drives the DUT only through its AXI4-Stream and AXI4-Lite ports. Each frame
  is configured through the registers: WIDTH, HEIGHT, P1, P2, MEDIAN_EN and INVALIDATE_LEFT
  are written and read back, and VERSION, D, FRAMES and STATUS are checked. The next frame's
  registers are written after the previous frame's SOF is accepted, so frames run back to back.
- Inputs change only right after a rising edge, and every tap is sampled on the falling edge.
  When `ce == 1` there, each stage register is about to be consumed, so each value is recorded
  exactly once with the sideband of its own stage:

  | tap | value | sideband |
  |---|---|---|
  | census | `u_cl.code` / `u_cr.code` | `u_cl.live_out` / `x_out` / `y_out` (u_cr uses its own sideband) |
  | cost | `u_core.cost` | `u_core.lb` / `xb` / `yb` (`vb` must equal "y in frame") |
  | L | `u_core.l_h` / `l_tl` / `l_t` / `l_tr` | `u_core.lc` / `xc` / `yc` |
  | S | `u_core.S` | `u_core.ld` / `xd` / `yd` |
  | WTA | `u_core.disp` | `u_core.live_e` / `x_e` / `y_e` |
  | median | `u_med.med` / `ctr` | `u_med.live_out` / `x_out` / `y_out` |
  | out | `m_axis` data | TUSER / TLAST |

  The golden values come from `golden/sgm_ref.py`:

  | tap | golden |
  |---|---|
  | census | `cl` / `cr` |
  | cost | `C` |
  | L | `L[...]` |
  | S | `S` |
  | WTA | `raw` |
  | median | `median3(raw)` / `raw` |
  | out | `disp` (order, value and framing) |

  Every signal above was reachable by name in Icarus, so no wrapper is needed.
- A tap starts a new frame at the valid pixel (0,0). Rows with y < 0 or y >= H are skipped.
  Every in-frame pixel must appear exactly once.
- Ties: the WTA tap is also checked against the tapped S. When S has more than one minimum,
  `disp` must be the lowest such index. The number of ties is reported, and `test_wta_ties`
  requires at least 50.

## Tests

| test | content |
|---|---|
| `basic_16x8` | minimum width 16, random P1/P2, median off, invalidate on |
| `sizes_random_pq` | 16x8, 24x12, 32x16 and 24x12 back to back, random P1/P2 in the full range, every median/invalidate combination, 85 % TVALID, 80 % TREADY |
| `pq_extremes` | (P1, P2) = (0, 0), (63, 39), (0, 39), (63, 0) |
| `backpressure_32x16` | 60 % TVALID and 35 % TREADY, so the output skid fills and `ce` stalls |
| `wta_ties` | flat frames and a period-5 texture with P1 = 0, which gives many exact S ties with lowest index > 0 |
