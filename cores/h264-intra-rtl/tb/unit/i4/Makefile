# Unit test of the Intra4x4 engine against golden/intra4x4.py i4_path(). `make -C tb/unit/i4`
DIR := $(abspath $(dir $(lastword $(MAKEFILE_LIST))))
RTL := $(DIR)/../../../rtl
all:
	$(MAKE) -f $(DIR)/cocotb.mk SIM_BUILD=$(DIR)/sim_build/eng COCOTB_RESULTS_FILE=$(DIR)/sim_build/eng/results.xml \
	    COCOTB_TOPLEVEL=h264_i4_engine COCOTB_TEST_MODULES=test_i4_engine \
	    VERILOG_SOURCES="$(RTL)/h264_i4_engine.sv $(RTL)/h264_quant.sv $(RTL)/h264_dequant_ac.sv $(RTL)/h264_fwd4x4.sv $(RTL)/h264_idct4x4_p.sv" \
	    EXTRA_IVERILOG_ARGS=-I$(RTL)
	@echo "=== tb/unit/i4: ALL TESTS PASSED ==="
