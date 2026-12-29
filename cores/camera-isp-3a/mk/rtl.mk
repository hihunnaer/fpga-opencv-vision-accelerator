# RTL stage (owner: top-level / RTL developer).
#   make lint  -> reports/gates/lint.json
#   make unit  -> reports/gates/unit_window.json (window developer, if present), unit_top.json
#   make sim   -> reports/gates/{bitexact,error_injection,func_coverage,rtl_opencv,line_coverage}.json
#                 reports/bitexact_matrix.csv, reports/throughput.csv, reports/coverage/
# At most 2 parallel jobs (shared machine).
SHELL := /bin/bash
ROOT  ?= $(CURDIR)
PY    ?= $(ROOT)/.venv/bin/python
JOBS  ?= 2
OBJ     := $(ROOT)/build/verilator/obj
OBJ_COV := $(ROOT)/build/verilator/obj_cov
RTL     := $(wildcard $(ROOT)/rtl/*.sv) $(ROOT)/rtl/isp_regs.svh
HARNESS := $(ROOT)/tb/verilator/harness.cpp

.PHONY: lint unit sim harness harness_cov bitexact coverage

lint:
	bash $(ROOT)/tb/verilator/lint.sh

unit:
	@rc=0; \
	if [ -x $(ROOT)/tb/unit/run_unit_window.sh ]; then bash $(ROOT)/tb/unit/run_unit_window.sh || rc=1; \
	else echo "tb/unit/run_unit_window.sh not present"; fi; \
	bash $(ROOT)/tb/unit/run_unit_top.sh || rc=1; exit $$rc

$(OBJ)/Visp_top: $(RTL) $(HARNESS) $(ROOT)/tb/verilator/build.sh
	bash $(ROOT)/tb/verilator/build.sh $(OBJ)

$(OBJ_COV)/Visp_top: $(RTL) $(HARNESS) $(ROOT)/tb/verilator/build.sh
	bash $(ROOT)/tb/verilator/build.sh $(OBJ_COV) --coverage-line

harness: $(OBJ)/Visp_top
harness_cov: $(OBJ_COV)/Visp_top

bitexact: harness
	$(PY) $(ROOT)/tb/verilator/run_bitexact.py --jobs $(JOBS) --obj $(OBJ)

coverage: harness_cov
	$(PY) $(ROOT)/tb/verilator/coverage.py --run --jobs $(JOBS)

# both parts always run; the stage fails if either fails
sim: harness harness_cov
	@rc=0; \
	$(MAKE) --no-print-directory -f $(ROOT)/mk/rtl.mk bitexact || rc=1; \
	$(MAKE) --no-print-directory -f $(ROOT)/mk/rtl.mk coverage || rc=1; \
	$(MAKE) --no-print-directory -f $(ROOT)/mk/awb.mk awb_loop || rc=1; \
	$(MAKE) --no-print-directory -f $(ROOT)/mk/awb.mk ae_loop || rc=1; \
	$(MAKE) --no-print-directory -f $(ROOT)/mk/awb.mk af_loop || rc=1; \
	$(PY) $(ROOT)/tb/verilator/sim_mutants.py --jobs $(JOBS) || rc=1; \
	$(PY) $(ROOT)/tb/verilator2/run_2ppc.py || rc=1; \
	$(PY) $(ROOT)/tb/board/tmds_decode.py || rc=1; \
	$(PY) $(ROOT)/tb/board/tmds_decode.py --csi2 || rc=1; \
	exit $$rc
