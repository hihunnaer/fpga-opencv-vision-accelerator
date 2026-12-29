# xc7z020clg400-1 estimate (yowasp-yosys 0.71 `synth_xilinx -family xc7`, synthesis only, flattened), array Variant {VARIANT}

Not a Vivado result. Vivado implementation is scripted in scripts/vivado/impl_xc7z020.tcl (NOT RUN).

| resource | used | xc7z020 | % |
|---|---|---|---|
| LUT | 14785 | 53200 | 27.8% |
| FF | 10832 | 106400 | 10.2% |
| DSP48E1 | 131 | 220 | 59.5% |
| BRAM36 (RAMB36E1 + RAMB18E1/2) | 68.5 | 140 | 48.9% |
| LUTRAM cells | 36 | | |

All cells:

```
BUFG                 1
CARRY4               1708
DSP48E1              131
FDRE                 10726
FDSE                 106
IBUF                 140
INV                  502
LUT2                 3725
LUT3                 2159
LUT4                 2071
LUT5                 3341
LUT6                 3489
OBUF                 296
RAM32M               20
RAM64X1S             16
RAMB18E1             15
RAMB36E1             61
SRL16E               327
SRLC32E              13
cells                28885
```
