# Board bring-up · 上板流程

Two independent experiments use the original open-source flows. The VGA bitstream targets **iCEBreaker, iCE40UP5K-SG48, 12 MHz** with the indicated Pmod layout. The separate ECP5 route uses automatically assigned pins for engineering estimates. Never load the ECP5 experiment on a board.

## Reproduce

Use the [root Python environment](../README.md#run-the-example) on Ubuntu 24.04. Install the IceStorm and nextpnr packages including chip databases, or source a compatible OSS CAD Suite environment that provides all of the commands below.

```sh
sudo apt-get install yosys nextpnr-ice40 nextpnr-ecp5 fpga-icestorm fpga-icestorm-chipdb
make board-sim
make icebreaker
make ecp5
python benchmarks/hardware.py
```

If the Ubuntu mirror splits the nextpnr databases, install the matching `nextpnr-ice40-chipdb` and `nextpnr-ecp5-chipdb` packages. The four commands are also grouped as `make hardware`. The scripts keep all new logs in `build/`. The published [seed report](../benchmarks/hardware.json) includes the SHA-256 of the generated binary and all measured frequency estimates. Results can change with tool versions.

## iCEBreaker VGA demonstration

1. Check the actual board revision, FPGA part, oscillator, voltage, button polarity, header orientation and every [pin assignment](../cores/ccl-blob-dv/fpga/ice40/icebreaker.pcf) against the schematics. Disconnect power before attaching a compatible 12-bit Pmod VGA to PMOD1A and PMOD1B. This example assumes a synthetic source and a VGA monitor. No physical camera is required.
2. Run the simulation and the full five-seed build. Confirm the checks passed. The [build script](../cores/ccl-blob-dv/scripts/ice40_build.sh) routes at 25.125 MHz, uses the fastest passing seed for the bitstream, and checks it independently with icetime. The artifact is `build/icebreaker/build/reports/ice40/ice40_vga_top.bin`.
3. With only the intended device connected, verify the USB programmer and use **volatile SRAM** for a first load. The following optional command is for a supported FTDI programmer and a verified pinout. The build and CI never execute it.

```sh
iceprog -S build/icebreaker/build/reports/ice40/ice40_vga_top.bin
```

4. Release reset and check the 640×480 pattern for moving shapes. Red boxes come from the previous frame. Check the active-low drop and late LEDs and exercise the pattern switches. The long moving-shapes simulation passed all 300 overlays. Dense stripes, blocks and lattice patterns can fill the FIFO, intentionally exercising the drop indicator. The display can recover on subsequent frames. Record observed synchronization, frame loss, current and supply voltage on the actual board.
5. A power cycle clears the volatile load. A persistent flash workflow is outside this test. A board that does not match the constraints needs new constraints and a fresh build.

## ECP5 inspection experiment

`make ecp5` targets LFE5U-85F-6 CABGA381. The clock target is 50 MHz for seeds 1, 2 and 3. The input is 8-bit gray. The top includes two line stores, the streaming Sobel filter, a skid buffer, the recycling label engine and its AXI4-Lite bank. The model exposes diagnostic taps. It does not include a physical camera receiver, a memory controller or external IO delay constraints. Integrate the [top](../pipelines/inspection/inspection_top.sv) with board-specific clock, reset, pin, IO delay and transport logic, then rerun implementation before use. The ECP5 flow produces timing reports only.

本次使用開源工具完成硬體模擬、合成及佈線。iCEBreaker 位元流是獨立的連通元件 VGA 展示，五套應用可分開執行。未進行實體燒錄、實測功耗、Vivado 或 Vitis 驗證。
