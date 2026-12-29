# one cocotb run (Icarus); invoked from Makefile with the per-test variables
SIM                ?= icarus
TOPLEVEL_LANG      ?= verilog
COMPILE_ARGS       += $(EXTRA_IVERILOG_ARGS)
export PYTHONPATH  := $(dir $(abspath $(lastword $(MAKEFILE_LIST)))):$(PYTHONPATH)
include $(shell cocotb-config --makefiles)/Makefile.sim
