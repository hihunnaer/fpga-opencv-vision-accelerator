# hist_unit verification.
#   make cocotb_hist   Icarus/cocotb suite (tb/cocotb/hist) at LOG2B_P 4/6/10, CNT_W 4/16
#                      -> reports/json/hist_cocotb.json, reports/hist_cocotb.log
#   make formal_hist   SymbiYosys proofs (formal/hist_conservation.sby) at LOG2B_P=4
#                      -> reports/json/formal.json, reports/formal_hist.log
#   make synth_hist    Yosys synth_ice40 / synth_ecp5 of hist_unit -> reports/hist_synth.md (part of pnr)
#   make mutants_hist  RTL mutation check of the cocotb suite (not part of `make all`)
.PHONY: cocotb_hist formal_hist synth_hist mutants_hist
cocotb: cocotb_hist
formal: formal_hist
pnr: synth_hist

cocotb_hist: venv
	$(PY) tb/cocotb/hist/run_hist.py

formal_hist: venv $(SBY)
	$(PY) formal/run_hist_formal.py
	$(PY) formal/hist4_mutants.py

synth_hist:
	$(PY) tb/cocotb/hist/synth_hist.py

mutants_hist: venv
	bash tb/cocotb/hist/mutants.sh
