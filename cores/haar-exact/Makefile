# haar-exact: one command reproduces every report:  make all
# (Python: $(PYTHON); tools: verilator 5.020, yosys 0.33, nextpnr-ecp5, sby)
# PYTHON must have opencv-python-headless==4.14.0.94 (see README "Reproduce"), e.g.
#   make all PYTHON=/path/to/venv/bin/python     (or activate the venv first)
PYTHON ?= python3
export PYTHON
SEEDS  ?= 1 2 3
PNR_CFG ?= e2c2
export PNR_CFG

.PHONY: all rom hwmodel vnf lint sim g2 g2quick cocotb coverage synth pnr perf figures report

all: rom hwmodel vnf lint g1 g1x sim cocotb g2 coverage formal fixedpoint cdriver synth pnr perf figures report
	@echo "== make all: done; reports in build/reports =="

include mk/*.mk

rom:
	$(PYTHON) scripts/gen_rom.py

hwmodel: rom
	$(PYTHON) tests/test_hwmodel.py
	$(PYTHON) tests/test_driver_protocol.py

vnf:
	scripts/vnf_exhaustive.sh

lint: rom
	scripts/lint.sh

sim: rom
	sim/build.sh build/vl_e2c2 2 2 320 240 13
	sim/build.sh build/vl_e4c1 4 1 320 240 13
	sim/build.sh build/vl_e4c2 4 2 320 240 13
	sim/build.sh build/vl_640 4 2 640 480 14

g2: sim
	$(PYTHON) tests/g2_rtl.py --jobs 4

g2quick: sim
	$(PYTHON) tests/g2_rtl.py --quick --jobs 4

coverage: rom
	scripts/coverage.sh

synth: rom
	syn/run_synth_all.sh

pnr: synth
	CFG=$(PNR_CFG) syn/run_pnr.sh $(SEEDS)

perf: sim
	$(PYTHON) scripts/perf.py

report:
	$(PYTHON) scripts/make_report.py

cocotb: rom
	cd tests/cocotb && PATH=$(dir $(shell command -v $(PYTHON))):$$PATH $(MAKE) RSQRT_N=20000

figures: sim
	$(PYTHON) scripts/make_figures.py

g1x: dataset
	$(PYTHON) tests/g1_maxstages.py
