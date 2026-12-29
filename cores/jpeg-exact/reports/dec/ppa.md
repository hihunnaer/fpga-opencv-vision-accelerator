# Decoder PPA (ECP5 LFE5U-85F-6 CABGA381, Yosys 0.33 + nextpnr-ecp5)

## Core cells (synth_ecp5 -top jpeg_dec_top)

| cell | count | of device |
|---|---|---|
| LUT4 | 15095 | 18.0 % |
| TRELLIS_FF | 10363 | 12.4 % |
| DP16KD | 116 | 55.8 % |
| MULT18X18D | 39 | 25.0 % |
| TRELLIS_DPR16X4 | 232 | 2.2 % |
| CCU2C | 2303 | - |
| PFUMX | 3574 | - |
| L6MUX21 | 1541 | - |

## P&R of dec_pnr_wrapper: gate 50.0 MHz without --timing-allow-fail

| seed | rc | Fmax MHz | critical path |
|---|---|---|---|
| 1 | 0 | 56.45 | u_dut.u_parse.sos[0]_TRELLIS_FF_Q_7.Q -> u_dut.u_parse.cnt_TRELLIS_FF_Q_7.CE |
| 2 | 0 | 56.14 | u_dut.u_parse.sof[5]_TRELLIS_FF_Q.Q -> u_dut.u_parse.chk_code_TRELLIS_FF_Q.LSR |
| 3 | 0 | 56.38 | u_dut.u_huff.vidx_TRELLIS_FF_Q_4.Q -> u_dut.u_huff.mcu_TRELLIS_FF_Q_9.CE |

## Report runs at 74.25 MHz (--timing-allow-fail, informational)

| seed | Fmax MHz | timing |
|---|---|---|
| 1 | 56.45 | FAIL |
| 2 | 56.14 | FAIL |
| 3 | 56.38 | FAIL |

Gate: **PASS**; Fmax min 56.14 MHz, median 56.38 MHz; 74.25 MHz: not met on every seed.
