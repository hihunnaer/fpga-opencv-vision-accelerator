# Compressive Fourier-domain mode (stretch 2, spec §4.F): dtof_top built with FOURIER_P = 1.
# (Named top_fourier.mk so that it is included after top.mk, whose variables it uses.)
#   make verilator_fourier     harness at FOURIER_P = 1 (COATES_P = 1); Fourier data sets (build/fourier,
#                              CTRL = 2 + Fourier host policy, scripts/gen_fourier_cases.py) + the whole
#                              directed set with the fourier_p = 1 golden (build/directed_f), seeds 0,1,2
#                              -> reports/bitexact_fourier.md, reports/json/bitexact_fourier.json
#                              + decoder-math mutants against the fourier_* directed cases
#                              (tb/verilator/mutate_fourier.py) -> reports/json/mutation_fourier_top.json
#   make verilator_cov_fourier coverage build at FOURIER_P = 1 -> reports/coverage_fourier/,
#                              reports/json/coverage_fourier.json
#   make cocotb_fourier        dtof_top at FOURIER_P = 1 (reset mid-pixel / mid-decode, deep back-pressure)
#                              -> reports/json/top_fourier_cocotb.json;
#                              standalone fourier_unit test (gaps, result back-pressure) + mutants
#                              -> reports/json/fourier_cocotb.json, reports/json/mutation_fourier.json
# The FOURIER_P = 0 (default) build is the main harness (make verilator_regress, reports/bitexact.md).
HARNESS_F     := $(VL_OUT)/obj_fourier/harness
HARNESS_F_COV := $(VL_OUT)/obj_fourier_cov/harness

.PHONY: verilator_fourier verilator_cov_fourier cocotb_fourier
verilator: verilator_fourier verilator_cov_fourier
cocotb: cocotb_fourier

$(HARNESS_F): $(TOP_RTL) $(VL_TB) mk/top.mk mk/top_fourier.mk
	@mkdir -p $(VL_OUT)
	verilator $(VL_COMMON) -O3 -DSIM_ASSERT --assert -Mdir $(VL_OUT)/obj_fourier -o harness \
	  -GCOATES_P=1 -GFOURIER_P=1 -CFLAGS "-O2 -DCOATES_P=1 -DFOURIER_P=1" $(VL_ABS) > $(VL_OUT)/build_f.log 2>&1 || { tail -40 $(VL_OUT)/build_f.log; exit 1; }

$(HARNESS_F_COV): $(TOP_RTL) $(VL_TB) mk/top.mk mk/top_fourier.mk
	@mkdir -p $(VL_OUT)
	verilator $(VL_COMMON) -O1 --coverage-line --coverage-toggle -Mdir $(VL_OUT)/obj_fourier_cov -o harness \
	  -GCOATES_P=1 -GFOURIER_P=1 -CFLAGS "-DCOATES_P=1 -DFOURIER_P=1" $(VL_ABS) > $(VL_OUT)/build_f_cov.log 2>&1 || { tail -40 $(VL_OUT)/build_f_cov.log; exit 1; }

verilator_fourier: $(HARNESS_F)
	@test -f $(BUILD)/data/manifest.json || { echo "ERROR: $(BUILD)/data/manifest.json missing (run make data)"; exit 1; }
	rm -rf $(BUILD)/fourier $(BUILD)/directed_f
	$(PY) scripts/gen_fourier_cases.py --data $(BUILD)/data --out $(BUILD)/fourier > $(BUILD)/gen_fourier.log
	$(PY) scripts/directed_cases.py --out $(BUILD)/directed_f --fourier-p 1 > /dev/null
	$(PY) tb/verilator/run_regress.py --harness $(HARNESS_F) --data $(BUILD)/fourier --directed $(BUILD)/directed_f \
	  --seeds 0,1,2 --jobs 4 --title "Fourier mode (FOURIER_P = 1, CTRL = 2 on the data sets; full directed set)" \
	  --report reports/bitexact_fourier.md --json reports/json/bitexact_fourier.json
	$(PY) tb/verilator/mutate_fourier.py

verilator_cov_fourier: $(HARNESS_F_COV)
	@test -f $(BUILD)/fourier/manifest.json || { echo "ERROR: run make verilator_fourier first"; exit 1; }
	$(PY) tb/verilator/run_coverage.py --harness $(HARNESS_F_COV) --data $(BUILD)/fourier \
	  --directed $(BUILD)/directed_f --out reports/coverage_fourier --json reports/json/coverage_fourier.json \
	  --title "dtof_top built with FOURIER_P = 1"

cocotb_fourier: venv
	$(PY) tb/cocotb/top/run_top.py --fourier
	$(PY) tb/cocotb/fourier/run_fourier.py
	$(PY) tb/cocotb/fourier/mutants.py
