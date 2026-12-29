# Directed cocotb tests (Icarus) for frame_guard and morph_open3.
#   make            -> all
#   make test_frame_guard | test_morph
# Run from an activated venv (. ../../.venv/bin/activate) or set PYTHON_BIN.

RTL     := $(abspath ../../rtl)
ROOT    := $(abspath ../..)
SIM     ?= icarus
PY_ENV  := PYTHONPATH=$(ROOT):$(abspath .):$$PYTHONPATH

.PHONY: all test_frame_guard test_morph clean

all: test_frame_guard test_morph

test_frame_guard:
	$(PY_ENV) $(MAKE) -f Makefile.sim SIM=$(SIM) \
	    COCOTB_TOPLEVEL=frame_guard COCOTB_TEST_MODULES=test_frame_guard \
	    VERILOG_SOURCES="$(RTL)/frame_guard.sv" \
	    SIM_BUILD=sim_build/frame_guard COCOTB_RESULTS_FILE=results_frame_guard.xml \
	    EXTRA_PARAMS="-Pframe_guard.MAX_W=64"

test_morph:
	$(PY_ENV) $(MAKE) -f Makefile.sim SIM=$(SIM) \
	    COCOTB_TOPLEVEL=morph_open3 COCOTB_TEST_MODULES=test_morph \
	    VERILOG_SOURCES="$(RTL)/sdp_ram.sv $(RTL)/morph_open3.sv" \
	    SIM_BUILD=sim_build/morph_open3 COCOTB_RESULTS_FILE=results_morph.xml \
	    EXTRA_PARAMS="-Pmorph_open3.MAX_W=64"

clean:
	rm -rf sim_build results_*.xml __pycache__
