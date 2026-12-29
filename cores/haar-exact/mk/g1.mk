# G1: golden model vs OpenCV oracle (included by the top-level Makefile via `include mk/*.mk`).
G1_ROOT := $(abspath $(dir $(lastword $(MAKEFILE_LIST)))/..)
PYTHON  ?= python3

.PHONY: dataset g1

# deterministic synthetic dataset, cached as build/data/ds_<w>x<h>_<srchash>.npz
dataset:
	cd $(G1_ROOT)/golden && $(PYTHON) -m haarexact.dataset $(G1_ROOT)/build/data

# full G1 suite -> build/reports/g1_summary.{json,md}
g1: dataset
	cd $(G1_ROOT)/tests && $(PYTHON) g1_all.py
