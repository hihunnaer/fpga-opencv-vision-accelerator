# Unit tests for the CAVLC / bitstream modules (cocotb 2.x + Icarus).
#   make -C tb/unit/cavlc             run every test bench, non-zero exit on any failure
#   make -C tb/unit/cavlc cavlc_blk   run one bench (also: bit_packer ep_insert expgolomb)
#   make -C tb/unit/cavlc lint        verilator -Wall lint of the four modules
# Each bench builds into sim_build/<dut>/ (results.xml there).

DUTS := cavlc_blk bit_packer ep_insert expgolomb
RTL  := $(abspath ../../../rtl)

.PHONY: all lint $(DUTS)

all:
	@fail=""; \
	for d in $(DUTS); do \
	  $(MAKE) --no-print-directory -f Makefile.cocotb DUT=$$d || fail="$$fail $$d"; \
	done; \
	if [ -n "$$fail" ]; then echo "CAVLC UNIT TESTS FAILED:$$fail"; exit 1; fi; \
	echo "CAVLC UNIT TESTS: all passed"

$(DUTS):
	$(MAKE) --no-print-directory -f Makefile.cocotb DUT=$@

lint:
	@for d in $(DUTS); do \
	  verilator --lint-only -Wall -I$(RTL) $(RTL)/h264_$$d.sv --top-module h264_$$d || exit 1; \
	done; echo "lint clean"
