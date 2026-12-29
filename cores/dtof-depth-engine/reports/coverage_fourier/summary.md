# Coverage: dtof_top built with FOURIER_P = 1 (Verilator line + toggle)

Build: `verilator --coverage-line --coverage-toggle` (no SIM_ASSERT). Runs: 80 (all directed cases with seeds 0 and 1, the smallest case of each data set with seed 2 = heavy random stalls). Line coverage = Verilator line + branch points. Annotated sources: `reports/coverage/annotated/`, lcov: `reports/coverage/coverage.info`.

**rtl/ line coverage: 99.33% (446/449), toggle coverage: 94.91% (9062/9548)**

| file | line+branch | toggle |
|---|---:|---:|
| rtl/axil_regs.sv | 100.00% (83/83) | 85.86% (820/955) |
| rtl/coates_ln_rom.sv | 100.00% (21/21) | 100.00% (59/59) |
| rtl/coates_unit.sv | 100.00% (79/79) | 93.99% (829/882) |
| rtl/dtof_fifo.sv | 100.00% (30/30) | 87.75% (222/253) |
| rtl/dtof_top.sv | 100.00% (13/13) | 92.73% (1007/1086) |
| rtl/fourier_drom.sv | 75.00% (3/4) | 100.00% (54/54) |
| rtl/fourier_rom.sv | 75.00% (3/4) | 86.36% (38/44) |
| rtl/fourier_unit.sv | 98.86% (87/88) | 97.22% (3421/3519) |
| rtl/frac_div.sv | 100.00% (14/14) | 87.82% (137/156) |
| rtl/hist_unit.sv | 100.00% (44/44) | 100.00% (888/888) |
| rtl/peak_unit.sv | 100.00% (69/69) | 96.07% (1587/1652) |

## Uncovered line/branch points

- rtl/fourier_drom.sv: 1041 (else)
- rtl/fourier_rom.sv: 1041 (else)
- rtl/fourier_unit.sv: 472 (case)

Toggle coverage counts every bit of every signal (0->1 and 1->0); upper bits of 32-bit counters, wide configuration registers and products cannot all toggle in a bounded run.

