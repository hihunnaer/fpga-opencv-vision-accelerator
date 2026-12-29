# Data / golden-model stage (owned by the data developer).
#   make data    -> build/data/ (synthetic + real crops, fixed seeds; never committed)
#   make golden  -> external-oracle checks, quality, DPC eval, AWB analysis, figures
SHELL := /bin/bash
ROOT ?= $(CURDIR)
PY ?= $(ROOT)/.venv/bin/python
export PYTHONPATH := $(ROOT):$(ROOT)/golden:$(ROOT)/scripts

.PHONY: data golden quality dpc awb figs

data:
	rm -f build/data/SYNTHETIC_ONLY
	SYNTHETIC_ONLY=$(SYNTHETIC_ONLY) $(PY) scripts/make_data.py

build/data/manifest.json:
	$(PY) scripts/make_data.py

golden: build/data/manifest.json
	@fail=0; \
	$(PY) scripts/oracle_checks.py || fail=1; \
	$(PY) scripts/quality.py      || fail=1; \
	$(PY) scripts/awb_analysis.py || fail=1; \
	$(PY) scripts/dpc_eval.py     || fail=1; \
	$(PY) scripts/figures.py      || fail=1; \
	exit $$fail

quality: build/data/manifest.json ; $(PY) scripts/quality.py
awb:     build/data/manifest.json ; $(PY) scripts/awb_analysis.py
dpc:     build/data/manifest.json ; $(PY) scripts/dpc_eval.py
figs:    build/data/manifest.json ; $(PY) scripts/figures.py
