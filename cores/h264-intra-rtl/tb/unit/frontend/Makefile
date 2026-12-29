# cocotb 2.x unit tests of h264_frontend + h264_axil_csr (Icarus).
#   make -C tb/unit/frontend            # all tests
#   make -C tb/unit/frontend COCOTB_TEST_FILTER=test_csr
SIM ?= icarus
TOPLEVEL_LANG = verilog

FE_DIR   := $(dir $(abspath $(lastword $(MAKEFILE_LIST))))
RTL_DIR  := $(abspath $(FE_DIR)/../../../rtl)
GOLD_DIR := $(abspath $(FE_DIR)/../../../golden)

VERILOG_SOURCES = $(RTL_DIR)/h264_fe_sdpram.sv \
                  $(RTL_DIR)/h264_frontend.sv \
                  $(RTL_DIR)/h264_axil_csr.sv \
                  $(FE_DIR)/tb_fe_top.sv

COCOTB_TOPLEVEL     = tb_fe_top
COCOTB_TEST_MODULES = test_frontend
SIM_BUILD           = $(FE_DIR)sim_build
COCOTB_RESULTS_FILE = $(FE_DIR)sim_build/results.xml

export PYTHONPATH := $(FE_DIR):$(GOLD_DIR):$(PYTHONPATH)

include $(shell cocotb-config --makefiles)/Makefile.sim
