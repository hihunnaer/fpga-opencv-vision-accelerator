# Stretch item 2: golden model on other OpenCV cascades (alt, alt2 trees, eye in face crops)
# (included by the top-level Makefile via `include mk/*.mk`; NOT part of `make all`).
#   make stretch_cascades                 -> build/reports/stretch_cascades.{json,md}  (~35 min, 1 process)
#                                            + build/reports/stretch_vnf_range.json (vnf rounding exceptions
#                                              for nf in [10497601, 3808124100], for the RTL notes)
#   make stretch_cascades STRETCH_ARGS=--quick   smoke run (~2 min, *_quick.{json,md})
STRETCH_ROOT := $(abspath $(dir $(lastword $(MAKEFILE_LIST)))/..)
PYTHON       ?= python3
STRETCH_ARGS ?= --n 100 --faces 60

.PHONY: stretch_cascades

stretch_cascades: dataset
	$(PYTHON) $(STRETCH_ROOT)/tests/stretch_cascades.py $(STRETCH_ARGS)
	$(PYTHON) $(STRETCH_ROOT)/tests/stretch_vnf_range.py
