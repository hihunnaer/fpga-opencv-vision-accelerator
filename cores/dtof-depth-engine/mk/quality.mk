# Depth quality analysis of the RTL outputs (run after the Verilator regression wrote *.s0.out/.s0.hout).
# Fails if any RTL output is missing or differs from the golden, or if a frozen gate is violated.
quality: data
	$(PY) scripts/quality.py --data $(BUILD)/data --coates $(BUILD)/coates --fourier $(BUILD)/fourier
