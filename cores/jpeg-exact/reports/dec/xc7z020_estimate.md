# xc7z020 utilisation estimate (Yosys synth_xilinx, not Vivado)

Tool: Yosys 0.72 (git sha1 fef57373c, Release, Clang clang++ 22.1.0) (`yowasp-yosys`, `synth_xilinx -family xc7 -flatten -top jpeg_dec_top`); run time 54 s. Log: `reports/dec/synth_xc7.log`.

This is a pre-placement technology-mapping estimate from Yosys. Vivado typically packs LUTs better (LUT6_2 dual outputs, SRL inference, more aggressive DSP/BRAM inference with retiming) so treat these numbers as an upper-bound sanity check, not a sign-off figure. The real Vivado run is `scripts/vivado/impl_dec_xc7z020.tcl` (NOT RUN in this project).

| Resource | Used | xc7z020 capacity | Utilisation |
|---|---:|---:|---:|
| Slice LUTs (logic + LUT-as-memory) | 9503 | 53200 | 17.9 % |
| &nbsp;&nbsp;LUT as logic (LUT1..LUT6) | 9163 | 53200 | 17.2 % |
| &nbsp;&nbsp;LUT as memory (LUTRAM/SRL, LUT-equivalent) | 340 | 17400 | 2.0 % |
| Flip-flops (FD*) | 8775 | 106400 | 8.2 % |
| Block RAM (RAMB36E1 58 + RAMB18E1 0) as BRAM36 | 58 | 140 | 41.4 % |
| DSP48E1 | 37 | 220 | 16.8 % |
| CARRY4 | 675 | 13300 | 5.1 % |

## All mapped cells

| Cell | Count |
|---|---:|
| $scopeinfo | 9 |
| BUFG | 1 |
| CARRY4 | 675 |
| DSP48E1 | 37 |
| FDRE | 8576 |
| FDSE | 199 |
| IBUF | 70 |
| INV | 256 |
| LUT2 | 2381 |
| LUT3 | 1490 |
| LUT4 | 1949 |
| LUT5 | 2402 |
| LUT6 | 941 |
| OBUF | 69 |
| RAM64M | 79 |
| RAMB36E1 | 58 |
| SRL16E | 24 |
