# Unit tests for the transform / quant / prediction-setup leaf modules.
# `make -C tb/unit/tq` runs every test; exits non-zero if any test fails.
TQ_DIR   := $(abspath $(dir $(lastword $(MAKEFILE_LIST))))
RTL_DIR  := $(abspath $(TQ_DIR)/../../../rtl)
BUILD    := $(TQ_DIR)/sim_build
PYTHON   ?= python3

# name : toplevel : test module : rtl file : extra iverilog args
TESTS := fwd4x4 hadamard_16_20 hadamard_16_18 hadamard_13_18 quant dequant_ac \
         luma_dc_dequant chroma_dc_dequant idct4x4 plane16_setup plane8_setup \
         chroma_qp qp_divmod luma_dc_scale idct4x4_p

top_fwd4x4            := h264_fwd4x4
mod_fwd4x4            := test_fwd4x4
top_hadamard_16_20    := h264_hadamard4x4
mod_hadamard_16_20    := test_hadamard4x4
arg_hadamard_16_20    := -Ph264_hadamard4x4.IW=16 -Ph264_hadamard4x4.OW=20
top_hadamard_16_18    := h264_hadamard4x4
mod_hadamard_16_18    := test_hadamard4x4
arg_hadamard_16_18    := -Ph264_hadamard4x4.IW=16 -Ph264_hadamard4x4.OW=18
top_hadamard_13_18    := h264_hadamard4x4
mod_hadamard_13_18    := test_hadamard4x4
arg_hadamard_13_18    := -Ph264_hadamard4x4.IW=13 -Ph264_hadamard4x4.OW=18
top_quant             := h264_quant
mod_quant             := test_quant
top_dequant_ac        := h264_dequant_ac
mod_dequant_ac        := test_dequant_ac
top_luma_dc_dequant   := h264_luma_dc_dequant
mod_luma_dc_dequant   := test_luma_dc_dequant
top_chroma_dc_dequant := h264_chroma_dc_dequant
mod_chroma_dc_dequant := test_chroma_dc_dequant
top_idct4x4           := h264_idct4x4
mod_idct4x4           := test_idct4x4
top_plane16_setup     := h264_plane16_setup
mod_plane16_setup     := test_plane_setup
top_plane8_setup      := h264_plane8_setup
mod_plane8_setup      := test_plane_setup
top_chroma_qp         := h264_chroma_qp
mod_chroma_qp         := test_qp
top_qp_divmod         := h264_qp_divmod
mod_qp_divmod         := test_qp
top_luma_dc_scale     := h264_luma_dc_scale
mod_luma_dc_scale     := test_luma_dc_scale
src_luma_dc_scale     := $(RTL_DIR)/h264_qp_divmod.sv
top_idct4x4_p         := h264_idct4x4_p
mod_idct4x4_p         := test_idct4x4_p

.PHONY: all golden $(TESTS)
all: golden $(TESTS)
	@echo "=== tb/unit/tq: ALL TESTS PASSED ==="

golden:
	cd $(TQ_DIR) && $(PYTHON) -m pytest -q -p no:cacheprovider test_golden_crosscheck.py test_dc_identities.py

$(TESTS):
	$(MAKE) -f $(TQ_DIR)/cocotb.mk \
	    SIM_BUILD=$(BUILD)/$@ \
	    COCOTB_RESULTS_FILE=$(BUILD)/$@/results.xml \
	    COCOTB_TOPLEVEL=$(top_$@) \
	    COCOTB_TEST_MODULES=$(mod_$@) \
	    VERILOG_SOURCES="$(RTL_DIR)/$(top_$@).sv $(src_$@)" \
	    EXTRA_IVERILOG_ARGS="$(arg_$@)"
