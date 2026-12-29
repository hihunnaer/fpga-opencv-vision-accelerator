# Coverage: dtof_top built with BPC_P = 4, TOP2_P = 1, COATES_P = 0 (Verilator line + toggle)

Build: `verilator --coverage-line --coverage-toggle` (no SIM_ASSERT). Runs: 81 (all directed cases with seeds 0 and 1, the smallest case of each data set with seed 2 = heavy random stalls). Line coverage = Verilator line + branch points. Annotated sources: `reports/coverage/annotated/`, lcov: `reports/coverage/coverage.info`.

**rtl/ line coverage: 100.00% (256/256), toggle coverage: 94.28% (7074/7503)**

| file | line+branch | toggle |
|---|---:|---:|
| rtl/axil_regs.sv | 100.00% (74/74) | 82.09% (784/955) |
| rtl/dtof_fifo.sv | 100.00% (10/10) | 89.01% (81/91) |
| rtl/dtof_top.sv | 100.00% (10/10) | 92.09% (1059/1150) |
| rtl/frac_divp.sv | 100.00% (4/4) | 76.00% (114/150) |
| rtl/hist_unit4.sv | 100.00% (41/41) | 100.00% (1145/1145) |
| rtl/peak_unit4.sv | 100.00% (117/117) | 96.98% (3891/4012) |

Toggle coverage counts every bit of every signal (0->1 and 1->0); upper bits of 32-bit counters, wide configuration registers and products cannot all toggle in a bounded run.

