# Unit test of the motion-estimation / MC module against golden/pframe.py. `make -C tb/unit/me`
DIR := $(abspath $(dir $(lastword $(MAKEFILE_LIST))))
RTL := $(DIR)/../../../rtl
all:
	$(MAKE) -f $(DIR)/cocotb.mk SIM_BUILD=$(DIR)/sim_build/me COCOTB_RESULTS_FILE=$(DIR)/sim_build/me/results.xml \
	    COCOTB_TOPLEVEL=h264_me COCOTB_TEST_MODULES=test_me VERILOG_SOURCES="$(RTL)/h264_me.sv" EXTRA_IVERILOG_ARGS=-I$(RTL)
	@echo "=== tb/unit/me: ALL TESTS PASSED ==="
