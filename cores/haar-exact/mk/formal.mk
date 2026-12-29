# G5: formal verification with SymbiYosys (included by the top-level Makefile via `include mk/*.mk`).
#   make formal                         all tasks -> build/reports/formal_summary.md
#   make formal FORMAL_FILTER=wq_cons   only tasks whose name matches the regex
FORMAL_ROOT   := $(abspath $(dir $(lastword $(MAKEFILE_LIST)))/..)
SBY           ?= sby
FORMAL_FILTER ?= .

.PHONY: formal

formal:
	SBY=$(SBY) $(FORMAL_ROOT)/formal/run_formal.sh '$(FORMAL_FILTER)'
