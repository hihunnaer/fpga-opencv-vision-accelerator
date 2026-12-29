# xc7z020 utilisation estimate (Yosys synth_xilinx, not Vivado)

Tool: Yosys 0.72 (git sha1 fef57373c, Release, Clang clang++ 22.1.0) (`yowasp-yosys`, `synth_xilinx -family xc7 -flatten -top jpeg_enc_top`); run time 54 s. Log: `reports/synth_xc7.log`.

This is a pre-placement technology-mapping estimate from Yosys. Vivado typically packs LUTs better (LUT6_2 dual outputs, SRL inference, more aggressive DSP/BRAM inference with retiming) so treat these numbers as an upper-bound sanity check, not a sign-off figure. The real Vivado run is `scripts/vivado/impl_xc7z020.tcl` (NOT RUN in this project).

| Resource | Used | xc7z020 capacity | Utilisation |
|---|---:|---:|---:|
| Slice LUTs (logic + LUT-as-memory) | 8514 | 53200 | 16.0 % |
| &nbsp;&nbsp;LUT as logic (LUT1..LUT6) | 7552 | 53200 | 14.2 % |
| &nbsp;&nbsp;LUT as memory (LUTRAM/SRL, LUT-equivalent) | 962 | 17400 | 5.5 % |
| Flip-flops (FD*) | 5251 | 106400 | 4.9 % |
| Block RAM (RAMB36E1 50 + RAMB18E1 94) as BRAM36 | 97 | 140 | 69.3 % |
| DSP48E1 | 34 | 220 | 15.5 % |
| CARRY4 | 699 | 13300 | 5.3 % |

## All mapped cells

| Cell | Count |
|---|---:|
| $scopeinfo | 24 |
| BUFG | 1 |
| CARRY4 | 699 |
| DSP48E1 | 34 |
| FDRE | 5061 |
| FDSE | 190 |
| IBUF | 87 |
| INV | 344 |
| LUT2 | 1949 |
| LUT3 | 1211 |
| LUT4 | 773 |
| LUT5 | 1979 |
| LUT6 | 1640 |
| MUXF7 | 18 |
| MUXF8 | 1 |
| OBUF | 52 |
| RAM32M | 194 |
| RAM64M | 31 |
| RAM64X1S | 27 |
| RAMB18E1 | 94 |
| RAMB36E1 | 50 |
| SRL16E | 35 |
