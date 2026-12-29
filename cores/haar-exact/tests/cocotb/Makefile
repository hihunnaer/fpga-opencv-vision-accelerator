# cocotb 2.1 + Icarus unit test of the exact rsqrt pipeline
SIM ?= icarus
TOPLEVEL_LANG = verilog
VERILOG_SOURCES = $(abspath ../../rtl/haar_rsqrt.sv)
COMPILE_ARGS += -g2012
COCOTB_TOPLEVEL = haar_rsqrt
COCOTB_TEST_MODULES = test_rsqrt
export PYTHONPATH := $(abspath .):$(PYTHONPATH)
include $(shell cocotb-config --makefiles)/Makefile.sim
