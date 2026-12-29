# pyuvm environment for ccl_top on Icarus (cocotb 2.x).  Coverage build: MAX_LABELS=256, MAX_W=64.
#   make random | constrained | directed      one seeded test   (SEED=n NFRAMES=n)
#   make all                                  the three tests in parallel + coverage closure merge
#   make closure                              merge coverage of the runs in reports/coverage/runs
# Run from an activated venv (. ../../.venv/bin/activate).

ROOT     := $(abspath ../..)
RTL      := $(ROOT)/rtl
SIM      ?= icarus
SEED     ?= 1
NFRAMES  ?= 0
MAX_W    ?= 64
MAX_LABELS ?= 256
RTL_SRCS := $(filter-out $(RTL)/pnr_wrapper.sv,$(sort $(wildcard $(RTL)/*.sv)))
PY_ENV   := PYTHONPATH=$(ROOT):$(abspath .):$$PYTHONPATH SEED=$(SEED) NFRAMES=$(NFRAMES) \
            CCL_MAX_W=$(MAX_W) CCL_MAX_LABELS=$(MAX_LABELS)
SIMARGS  := -f Makefile.sim SIM=$(SIM) COCOTB_TOPLEVEL=ccl_top COCOTB_TEST_MODULES=test_ccl \
            VERILOG_SOURCES="$(RTL_SRCS)" SIM_BUILD=sim_build/ccl_top_$(MAX_W)_$(MAX_LABELS) \
            EXTRA_PARAMS="-Pccl_top.MAX_W=$(MAX_W) -Pccl_top.MAX_LABELS=$(MAX_LABELS)"

.PHONY: all random constrained directed closure build clean

all:
	./run_all.sh

build:
	$(PY_ENV) $(MAKE) $(SIMARGS) sim_build/ccl_top_$(MAX_W)_$(MAX_LABELS)/sim.vvp

random:
	$(PY_ENV) $(MAKE) $(SIMARGS) COCOTB_TEST_FILTER=RandomTest COCOTB_RESULTS_FILE=results_random_s$(SEED).xml

constrained:
	$(PY_ENV) $(MAKE) $(SIMARGS) COCOTB_TEST_FILTER=ConstrainedTest COCOTB_RESULTS_FILE=results_constrained_s$(SEED).xml

directed:
	$(PY_ENV) $(MAKE) $(SIMARGS) COCOTB_TEST_FILTER=DirectedTest COCOTB_RESULTS_FILE=results_directed_s$(SEED).xml

closure:
	PYTHONPATH=$(ROOT):$(abspath .) python closure.py

clean:
	rm -rf sim_build results_*.xml __pycache__ mismatch_frame*.npy
