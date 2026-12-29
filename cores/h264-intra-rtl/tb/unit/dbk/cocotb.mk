SIM ?= icarus
TOPLEVEL_LANG = verilog
export COCOTB_TOPLEVEL COCOTB_TEST_MODULES
include $(shell cocotb-config --makefiles)/Makefile.sim
