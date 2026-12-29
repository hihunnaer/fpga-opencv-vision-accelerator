# Coverage: dtof_top (Verilator line + toggle)

Build: `verilator --coverage-line --coverage-toggle` (no SIM_ASSERT). Runs: 82 (all directed cases with seeds 0 and 1, the smallest case of each data set with seed 2 = heavy random stalls). Line coverage = Verilator line + branch points. Annotated sources: `reports/coverage/annotated/`, lcov: `reports/coverage/coverage.info`.

**rtl/ line coverage: 100.00% (336/336), toggle coverage: 93.74% (5478/5844)**

| file | line+branch | toggle |
|---|---:|---:|
| rtl/axil_regs.sv | 100.00% (76/76) | 85.97% (821/955) |
| rtl/coates_ln_rom.sv | 100.00% (21/21) | 100.00% (59/59) |
| rtl/coates_unit.sv | 100.00% (79/79) | 93.99% (829/882) |
| rtl/dtof_fifo.sv | 100.00% (20/20) | 90.36% (150/166) |
| rtl/dtof_top.sv | 100.00% (13/13) | 92.73% (1007/1086) |
| rtl/frac_div.sv | 100.00% (14/14) | 87.82% (137/156) |
| rtl/hist_unit.sv | 100.00% (44/44) | 100.00% (888/888) |
| rtl/peak_unit.sv | 100.00% (69/69) | 96.07% (1587/1652) |

Toggle coverage counts every bit of every signal (0->1 and 1->0); upper bits of 32-bit counters, wide configuration registers and products cannot all toggle in a bounded run.

