# ULX3S DVI demo (spec stretch 3), included by the top-level Makefile via `include mk/*.mk`.
# Deliberately NOT part of `all`.  Bitstream built, NOT tested on hardware.
#   make ulx3s          -> board/ulx3s/build/haar_ulx3s.bit (yosys, nextpnr-ecp5, ecppack)
#   make ulx3s-sim      -> reduced 96x72 full-chip simulation of the demo (Verilator) + checks
#   make ulx3s-sim-full -> the same with the 320x240 board image (~30 s)
ULX3S_ROOT := $(abspath $(dir $(lastword $(MAKEFILE_LIST)))/..)

.PHONY: ulx3s ulx3s-sim ulx3s-sim-full

# (no dependency on `rom`: rtl/gen/cascade_rom.hex is committed and is used read-only here)
ulx3s:
	cd $(ULX3S_ROOT) && board/ulx3s/build.sh

ulx3s-sim:
	cd $(ULX3S_ROOT) && board/ulx3s/sim/run_sim.sh sim 200 2

ulx3s-sim-full:
	cd $(ULX3S_ROOT) && board/ulx3s/sim/run_sim.sh board 600 2
