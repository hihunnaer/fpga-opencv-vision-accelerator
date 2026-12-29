# PPA report (product build: MAX_W=1024, MAX_LABELS=4096)

## Lattice ECP5 LFE5U-85F-6 CABGA381 (yosys 0.33 synth_ecp5 + nextpnr-ecp5 0.6)
| Resource | Used | Gate |
|---|---|---|
| LUT4 | 2853 | < 6,000 |
| TRELLIS_FF | 1238 | |
| DP16KD (EBR) | 34 | 35 +- 5 |
| MULT18X18D | 0 | |
| Latches | 0 | 0 |
Resource gate: PASS

### Timing (5 seeds)
Gate run at 75 MHz **without** --timing-allow-fail (nextpnr exits 1 on failure); target run at 100 MHz with
--timing-allow-fail; Fmax = last 'Max frequency for clock' line of each log.

| seed | gate exit code (75 MHz) | Fmax in gate run (MHz) | Fmax in 100 MHz run (MHz) |
|---|---|---|---|
| 1 | 0 | 85.54 | 85.54 |
| 2 | 0 | 79.74 | 79.74 |
| 3 | 0 | 83.91 | 83.91 |
| 4 | 0 | 79.67 | 79.67 |
| 5 | 0 | 79.93 | 79.93 |
Timing gate (all seeds pass 75 MHz): PASS.
Bitstream: reports/pnr/ccl_blob_ecp5.bit (ecppack, seed 1).

Post-P&R utilisation (seed 1):
```
     promoting clock net clk$TRELLIS_IO_IN to global network
 	          TRELLIS_IO:   147/  365    40%
 	              DP16KD:    34/  208    16%
 	          MULT18X18D:     0/  156     0%
 	          TRELLIS_FF:  1238/83640     1%
 	        TRELLIS_COMB:  3971/83640     4%
```

## Xilinx xc7z020 estimate (yowasp-yosys synth_xilinx, synthesis only, no P&R)
LUT: 1879, FF: 1241, RAMB36E1: 14, RAMB18E1: 4

Cells: CARRY4=167 FDRE=1219 FDSE=22 LUT2=462 LUT3=134 LUT4=357 LUT5=499 LUT6=427 MUXF7=2 MUXF8=1 RAM32M=6 RAM64M=32 RAMB18E1=4 RAMB36E1=14 

Vivado out-of-context implementation at 150 MHz: scripts/vivado/impl_xc7z020.tcl — **NOT RUN (needs a Vivado host)**.
