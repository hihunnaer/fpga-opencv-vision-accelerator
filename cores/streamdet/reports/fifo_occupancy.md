# Inter-layer FIFO occupancy vs analytic depth (gate d)

Maximum `sd_fifo.level` per inter-layer FIFO (Verilator public probes `lvl_*`), maximum
line-buffer write-ahead `D` of each conv3x3 (`dcnt`), frame-info and detection-FIFO levels,
compared with `rtl/generated/F*/params.json` (analytic model, docs/fifo_sizing.md).
Nominal = input exactly 1 px / F clocks, tready = 1 (`stream128`: 128x128; `sizes_periodic`:
16x16 ... 128x128 incl. W=16). Stress runs (always-valid input, random/burst tready, zero
fill) are *expected* to fill FIFOs to their depth (lossless back-pressure).

## F = 16

| FIFO | depth | expected max (W=128) | expected max (W=16) | measured stream128 | measured sizes_periodic | max over all runs |
|---|---|---|---|---|---|---|
| L1->L2 | 3 | 1 | 2 | 1 | 1 | 3 |
| L2->L3 | 3 | 1 | 2 | 1 | 1 | 3 |
| L3->L4 | 4 | 1 | 3 | 1 | 1 | 4 |
| L4->L5 | 2 | 1 | 1 | 1 | 1 | 2 |

| conv line buffer | W'(128) | peak D model (W=128) | cap 2W'-1 | measured max D stream128 | max D all runs (cap 2W') |
|---|---|---|---|---|---|
| L1 | 128 | - | 255 | 129 | 256 |
| L2 | 64 | 114 | 127 | 110 | 128 |
| L3 | 32 | 50 | 63 | 46 | 64 |
| L4 | 16 | 26 | 31 | 22 | 32 |

frame-info FIFO (depth 8): max level stream128 1, sizes_periodic 2, all runs 8.  
detection output FIFO (depth 16): max level stream128 1, all runs 16.

## F = 4

| FIFO | depth | expected max (W=128) | expected max (W=16) | measured stream128 | measured sizes_periodic | max over all runs |
|---|---|---|---|---|---|---|
| L1->L2 | 2 | 1 | 1 | 1 | 1 | 2 |
| L2->L3 | 3 | 1 | 2 | 1 | 1 | 3 |
| L3->L4 | 4 | 1 | 3 | 1 | 1 | 4 |
| L4->L5 | 2 | 1 | 1 | 1 | 1 | 2 |

| conv line buffer | W'(128) | peak D model (W=128) | cap 2W'-1 | measured max D stream128 | max D all runs (cap 2W') |
|---|---|---|---|---|---|
| L1 | 128 | - | 255 | 129 | 256 |
| L2 | 64 | 98 | 127 | 94 | 128 |
| L3 | 32 | 50 | 63 | 46 | 64 |
| L4 | 16 | 26 | 31 | 22 | 32 |

frame-info FIFO (depth 8): max level stream128 1, sizes_periodic 3, all runs 8.  
detection output FIFO (depth 16): max level stream128 1, all runs 16.
