# Unit test of the CABAC arithmetic engine against golden/cabac.py. `make -C tb/unit/cabac`
DIR := $(abspath $(dir $(lastword $(MAKEFILE_LIST))))
RTL := $(DIR)/../../../rtl
all:
	$(MAKE) -f $(DIR)/cocotb.mk SIM_BUILD=$(DIR)/sim_build/eng COCOTB_RESULTS_FILE=$(DIR)/sim_build/eng/results.xml \
	    COCOTB_TOPLEVEL=h264_cabac_engine COCOTB_TEST_MODULES=test_cabac_engine VERILOG_SOURCES="$(RTL)/h264_cabac_engine.sv $(RTL)/h264_cabac_out.sv" \
	    EXTRA_IVERILOG_ARGS=-I$(RTL)
	@echo "=== tb/unit/cabac: ALL TESTS PASSED ==="
