# Optional C reference driver (driver/c) cross-checked against the Python driver and OpenCV
# (included by the top-level Makefile via `include mk/*.mk`).
#   make cdriver   -> builds build/cdriver/test_driver, writes build/reports/cdriver.json
CDRV_ROOT := $(abspath $(dir $(lastword $(MAKEFILE_LIST)))/..)
PYTHON    ?= python3

.PHONY: cdriver

cdriver:
	$(PYTHON) $(CDRV_ROOT)/tests/test_c_driver.py
