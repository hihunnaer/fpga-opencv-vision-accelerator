# "Why exact matters": typical FPGA Viola-Jones approximations vs OpenCV
# (included by the top-level Makefile via `include mk/*.mk`).
#   make fixedpoint   -> build/reports/fixedpoint.{json,md}, fixedpoint_example.png  (~40 min, 4 cores)
FXP_ROOT ?= $(abspath $(dir $(lastword $(MAKEFILE_LIST)))/..)
PYTHON   ?= python3
FXP_JOBS ?= 4

.PHONY: fixedpoint

fixedpoint: dataset
	$(PYTHON) $(FXP_ROOT)/tests/fixedpoint_baseline.py --jobs $(FXP_JOBS)
