# dtof_top stream / bus protocol verification.
#   make formal_streams   SymbiYosys proofs (formal/dtof_streams.sby) of the AXI4-Stream (s_axis_evt,
#                         m_axis_depth, m_axis_hist) and AXI4-Lite protocol at LOG2B_P=4
#                         -> reports/json/formal.json (key "streams"), reports/formal_streams.log
#                         depths / timeouts / task list: STREAMS_FV_* (see formal/run_streams_formal.py)
.PHONY: formal_streams
formal: formal_streams

formal_streams: venv $(SBY)
	$(PY) formal/run_streams_formal.py

# COATES_P = 0 build == pre-Coates engine (formal/ref_pre_coates), yosys sequential equivalence
#   -> reports/json/formal.json (key "equiv_nocoates"), reports/formal_equiv.log
.PHONY: formal_equiv
formal: formal_equiv

formal_equiv: venv
	$(PY) formal/run_equiv_nocoates.py

# FOURIER_P = 0 (default) build == the engine before stretch 2 (formal/ref_pre_fourier = v1.1), yosys
# sequential equivalence -> reports/json/formal.json (key "equiv_nofourier"), reports/formal_equiv_fourier.log
.PHONY: formal_equiv_fourier
formal: formal_equiv_fourier

formal_equiv_fourier: venv
	$(PY) formal/run_equiv_nofourier.py
