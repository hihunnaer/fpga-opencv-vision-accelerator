# dToF photon-to-depth engine — top-level flow. `make all` reproduces every report from clean.
SHELL := /bin/bash
.SHELLFLAGS := -eo pipefail -c
ROOT  := $(abspath .)
VENV  := $(ROOT)/.venv
PY    := $(VENV)/bin/python
SBY   := $(ROOT)/tools/sby/bin/sby
BUILD := $(ROOT)/build
export PATH := $(VENV)/bin:$(ROOT)/tools/sby/bin:$(PATH)

# Stages read each other's outputs: never run in parallel.
.NOTPARALLEL:

.PHONY: all venv versions lint data golden_selftest cocotb verilator formal pnr quality summary clean
all: versions lint data golden_selftest cocotb verilator formal pnr quality summary

venv: $(VENV)/bin/activate
$(VENV)/bin/activate:
	python3 -m venv $(VENV) && $(VENV)/bin/pip install -q --upgrade pip && \
	$(VENV)/bin/pip install -q numpy scipy matplotlib pyyaml imageio cocotb==2.1.0 cocotb-test

$(SBY):
	mkdir -p tools/src && ( [ -d tools/src/sby ] || git clone -q --depth 1 -b yosys-0.33 https://github.com/YosysHQ/sby tools/src/sby ) && \
	$(MAKE) -s -C tools/src/sby install PREFIX=$(ROOT)/tools/sby

versions: venv
	mkdir -p reports build && touch build/.make_all_stamp
	{ yosys -V; iverilog -V 2>&1 | sed -n 1p; verilator --version; nextpnr-ecp5 --version 2>&1 | sed -n 1p; \
	  nextpnr-ice40 --version 2>&1 | sed -n 1p; z3 --version; $(PY) -V; \
	  $(PY) -c "import numpy,scipy,cocotb;print('numpy',numpy.__version__,'scipy',scipy.__version__,'cocotb',cocotb.__version__)"; } > reports/versions.txt
	cat reports/versions.txt

include $(wildcard mk/*.mk)

summary:
	$(PY) scripts/summary.py

clean:
	rm -rf $(BUILD) sim_build results.xml
