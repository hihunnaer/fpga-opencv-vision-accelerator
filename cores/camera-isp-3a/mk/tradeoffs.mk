# Design trade-off measurements (feeds docs/design-decisions.md).
#   make -f mk/tradeoffs.mk tradeoffs   -> reports/tradeoffs.md + reports/tradeoffs.json
# Runs yosys synth_ecp5 (win5 x 4 MAX_W, gamma, 6 PWL variants, full pnr_wrapper) into
# build/tradeoffs/ plus twin experiments on build/data/; ~35 s, one niced process.
# Needs build/data (make data).
SHELL := /bin/bash
ROOT ?= $(CURDIR)
PY ?= $(ROOT)/.venv/bin/python
export PATH := $(ROOT)/.venv/bin:$(PATH)
export PYTHONPATH := $(ROOT):$(ROOT)/golden:$(ROOT)/scripts

.PHONY: tradeoffs tradeoffs-nosynth

tradeoffs: build/data/manifest.json
	nice -n 10 $(PY) scripts/tradeoffs.py

# reuse the netlists already in build/tradeoffs/ (twin experiments only)
tradeoffs-nosynth: build/data/manifest.json
	nice -n 10 $(PY) scripts/tradeoffs.py --no-synth

build/data/manifest.json:
	$(PY) scripts/make_data.py
