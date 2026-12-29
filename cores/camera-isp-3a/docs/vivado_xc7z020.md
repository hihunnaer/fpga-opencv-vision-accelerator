# Zynq-7020 (xc7z020) build — Vivado TCL, **NOT RUN**

`scripts/vivado/xc7z020_csi2.tcl` + `xc7z020_csi2.xdc` implement the CSI-2 receiver + ISP
(`rtl/pnr_csi2.sv`, the same LFSR-stimulus wrapper as the ECP5 gate `csi2_pnr`) out of context on
xc7z020clg484-1 (the ZC702 part):

```
vivado -mode batch -source scripts/vivado/xc7z020_csi2.tcl -tclargs <repo root>
```

**Status: written, never executed.** Vivado is not available in this environment, so the scripts have
not been run and there are **no Vivado numbers** in this repository. All timing and utilization
results here come from Yosys + nextpnr-ecp5. The run is left for a Vivado host.
Things to check on the first run:
* the generics `-generic SYNC=0 -generic PHY=0`;
* the RAM inference of the ISP line buffers (they are written for ECP5 DP16KD, generic RTL);
* the CDC report.

## Constraints
* `byte_clk` 10.000 ns (1:8 gearing = 800 Mb/s per lane) and `clk` 13.468 ns (74.25 MHz), as in the ECP5 gate.
* The two clocks only meet in the gray-pointer FIFO, the gray counters, two toggle handshakes and static
  configuration. The XDC uses `set_max_delay -datapath_only` in both directions (one destination
  period), not `set_clock_groups -asynchronous`, which would also drop the skew bound a gray-coded
  bus needs.

## D-PHY on Zynq-7000: what the TCL does not include
* **No native MIPI I/O.** AMD PG232 (MIPI CSI-2 RX Subsystem) and PG202 (MIPI D-PHY) state that 7-series
  devices have no native MIPI IOB, and the D-PHY must be built on HR or HP bank I/O. The xc7z020's
  programmable-logic banks are HR only.
* **External resistor network.** D-PHY mixes 1.2 V single-ended LP signalling with ~200 mV differential HS
  signalling on the same pair. A 7-series input cannot receive both, so Xilinx **XAPP894 "D-PHY
  Solutions"** (rev 1.0.1, 2021-02-01) adds an external passive resistor network. It splits each pair
  into an HS path to a differential input and LP paths to single-ended inputs, and handles the HS
  termination. Take the resistor values and the I/O standards from XAPP894 itself; they are
  deliberately not copied here, because they could not be read from this environment.
* **Precedent.** PG202's hardware-validation section lists a Sony IMX274 on a ZC702 (xc7z020clg484-1) at
  576 Mb/s per lane, 4 lanes, 1080p60, using that kind of front end.
* **The deserializer** would be ISERDESE2 1:8 per lane, plus a BUFIO / BUFR clock from the clock lane (or the
  AMD D-PHY IP). Its output, one byte per lane per byte clock plus an HS-active flag from the LP
  receivers, is exactly the `lane_data` / `lane_hs` interface `csi2_rx` takes. The ECP5 equivalent is
  `rtl/board/dphy_rx_ecp5.sv`.

Sources (read 2026-12-05):
* [XAPP894 D-PHY Solutions](https://docs.amd.com/v/u/en-US/xapp894-d-phy-solutions)
* [PG232 MIPI D-PHY section](https://docs.amd.com/r/en-US/pg232-mipi-csi2-rx/MIPI-D-PHY)
* [PG202 hardware validation](https://docs.amd.com/r/en-US/pg202-mipi-dphy/Hardware-Validation)
