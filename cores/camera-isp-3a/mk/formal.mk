# Formal verification stage (SymbiYosys from tools/sby, Yosys 0.33, engines
# `smtbmc z3` and `abc pdr` only).  Owned by the formal developer.
#
#   make formal              every task of formal/{skid_buffer,frame_guard,shadow_regs}.sby
#                            + the RTL mutants (formal/mutants.py), then the gate
#                            reports/gates/formal.json
#   make -f mk/formal.mk formal-<target>   one target, no gate (quick iteration)
#
# At most FORMAL_JOBS solvers run at the same time (shared 4-vCPU machine).
SHELL := /bin/bash
ROOT  ?= $(CURDIR)
PY    ?= $(ROOT)/.venv/bin/python
export PATH := $(ROOT)/.venv/bin:$(ROOT)/tools/sby/bin:$(PATH)
FORMAL_JOBS ?= 2
TARGETS := skid_buffer frame_guard shadow_regs

.PHONY: formal formal-clean $(addprefix formal-,$(TARGETS))

formal:
	$(PY) formal/run_formal.py -j $(FORMAL_JOBS)

$(addprefix formal-,$(TARGETS)): formal-%:
	$(PY) formal/run_formal.py -j $(FORMAL_JOBS) --only $*

formal-clean:
	rm -rf build/formal
