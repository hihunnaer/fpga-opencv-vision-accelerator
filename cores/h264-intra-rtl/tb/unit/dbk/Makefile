# Unit tests for the deblocking filter datapaths (combinational + pipelined). `make -C tb/unit/dbk`
DIR := $(abspath $(dir $(lastword $(MAKEFILE_LIST))))
RTL := $(DIR)/../../../rtl
all:
	$(MAKE) -f $(DIR)/cocotb.mk SIM_BUILD=$(DIR)/sim_build/comb COCOTB_RESULTS_FILE=$(DIR)/sim_build/comb/results.xml \
	    COCOTB_TOPLEVEL=h264_dbk_filter COCOTB_TEST_MODULES=test_dbk_filter VERILOG_SOURCES=$(RTL)/h264_dbk_filter.sv
	$(MAKE) -f $(DIR)/cocotb.mk SIM_BUILD=$(DIR)/sim_build/pipe COCOTB_RESULTS_FILE=$(DIR)/sim_build/pipe/results.xml \
	    COCOTB_TOPLEVEL=h264_dbk_filter_p COCOTB_TEST_MODULES=test_dbk_filter_p VERILOG_SOURCES=$(RTL)/h264_dbk_filter_p.sv
	@echo "=== tb/unit/dbk: ALL TESTS PASSED ==="
