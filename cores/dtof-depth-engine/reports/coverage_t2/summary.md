# Coverage: dtof_top built with BPC_P = 1, TOP2_P = 1, COATES_P = 1 (Verilator line + toggle)

Build: `verilator --coverage-line --coverage-toggle` (no SIM_ASSERT). Runs: 81 (all directed cases with seeds 0 and 1, the smallest case of each data set with seed 2 = heavy random stalls). Line coverage = Verilator line + branch points. Annotated sources: `reports/coverage/annotated/`, lcov: `reports/coverage/coverage.info`.

**rtl/ line coverage: 100.00% (390/390), toggle coverage: 95.22% (8244/8658)**

| file | line+branch | toggle |
|---|---:|---:|
| rtl/axil_regs.sv | 100.00% (83/83) | 85.86% (820/955) |
| rtl/coates_ln_rom.sv | 100.00% (21/21) | 100.00% (59/59) |
| rtl/coates_unit.sv | 100.00% (79/79) | 93.99% (829/882) |
| rtl/dtof_fifo.sv | 100.00% (10/10) | 89.01% (81/91) |
| rtl/dtof_top.sv | 100.00% (13/13) | 93.20% (1014/1088) |
| rtl/frac_divp.sv | 100.00% (4/4) | 76.00% (114/150) |
| rtl/hist_unit.sv | 100.00% (44/44) | 100.00% (891/891) |
| rtl/peak_unit4.sv | 100.00% (117/117) | 97.36% (3906/4012) |
| rtl/scan_gb14.sv | 100.00% (19/19) | 100.00% (530/530) |

Toggle coverage counts every bit of every signal (0->1 and 1->0); upper bits of 32-bit counters, wide configuration registers and products cannot all toggle in a bounded run.

