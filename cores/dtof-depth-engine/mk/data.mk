# Simulation data + golden expectations (scripts/gen_cases.py) and golden self-test.
DATA_DEPS := sim/params.yaml sim/scene.py sim/photons.py scripts/gen_cases.py golden/dtof_ref.py

data: $(BUILD)/data/manifest.json
$(BUILD)/data/manifest.json: $(DATA_DEPS)
	rm -rf $(BUILD)/data
	$(PY) scripts/gen_cases.py --out $(BUILD)/data

golden_selftest: data
	$(PY) scripts/golden_selftest.py
