# coates_unit standalone verification (stretch).
#   make cocotb_coates   Icarus/cocotb test of rtl/coates_unit.sv vs the golden per-bin C, random input gaps
#                        and output back-pressure -> reports/json/coates_cocotb.json, reports/coates_cocotb.log
#                        + stall/event-logic mutants of the same test -> reports/json/mutation_coates.json
.PHONY: cocotb_coates
cocotb: cocotb_coates

cocotb_coates: venv
	$(PY) tb/cocotb/coates/run_coates.py
	$(PY) tb/cocotb/coates/mutants.py
