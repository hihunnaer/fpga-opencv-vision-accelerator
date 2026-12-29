# MIPI CSI-2 receiver stage (v2.0): G1 units, G2 end-to-end, G3 error injection, G4 CDC +
# FIFO sizing, G1/G4/G5 formal, G6 ECP5 P&R, v2.5 line coverage.  Gates: csi2_units, csi2_e2e,
# csi2_errors, csi2_cdc, csi2_fifo, csi2_formal, csi2_pnr, csi2_coverage, csi2_vcx (v2.6: VCX mode as
# built; its wire format is NOT verified against the CSI-2 specification).
SHELL := /bin/bash
ROOT  ?= $(CURDIR)
PY    ?= $(ROOT)/.venv/bin/python
export PATH := $(ROOT)/.venv/bin:$(ROOT)/tools/sby/bin:$(PATH)
JOBS  ?= 3
.PHONY: csi2

csi2:
	@rc=0; \
	bash $(ROOT)/tb/csi2/build.sh || rc=1; \
	$(PY) $(ROOT)/tb/csi2/run_units.py || rc=1; \
	$(PY) $(ROOT)/tb/csi2/run_csi2.py --no-build --e2e --jobs $(JOBS) || rc=1; \
	$(PY) $(ROOT)/tb/csi2/run_csi2.py --no-build --errors 1000 --jobs $(JOBS) || rc=1; \
	$(PY) $(ROOT)/tb/csi2/run_csi2.py --no-build --cdc 60 --jobs $(JOBS) || rc=1; \
	$(PY) $(ROOT)/tb/csi2/run_csi2.py --no-build --fifo --jobs $(JOBS) || rc=1; \
	$(PY) $(ROOT)/tb/csi2/run_csi2.py --no-build --vcx --jobs $(JOBS) || rc=1; \
	$(PY) $(ROOT)/tb/csi2/run_csi2.py --cov --jobs $(JOBS) || rc=1; \
	$(PY) $(ROOT)/formal/run_csi2_formal.py || rc=1; \
	$(PY) $(ROOT)/scripts/pnr/csi2_pnr.py || rc=1; \
	$(PY) $(ROOT)/scripts/csi2_figures.py || rc=1; \
	exit $$rc
