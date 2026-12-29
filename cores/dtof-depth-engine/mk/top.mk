# dtof_top verification: Verilator C++ regression (bit-exact vs golden), coverage, cocotb top tests.
#   make verilator       build harness, directed cases, run data+directed x seeds 0,1,2, compare,
#                        reports/bitexact.md + reports/json/bitexact.json, then coverage run
#   make verilator_cov   coverage build + subset run -> reports/coverage/, reports/json/coverage.json
#   make verilator_trace harness with --trace support (build/verilator/obj_trace/harness)
#   make cocotb_top      Icarus/cocotb tests of dtof_top (tb/cocotb/top)
TOP_RTL   := rtl/dtof_top.sv rtl/axil_regs.sv rtl/hist_unit.sv rtl/peak_unit.sv rtl/frac_div.sv rtl/dtof_fifo.sv \
             rtl/coates_unit.sv rtl/coates_ln_rom.sv rtl/fourier_unit.sv rtl/fourier_rom.sv rtl/fourier_drom.sv
VL_TB     := tb/verilator/dtof_chk.sv tb/verilator/harness.cpp
VL_OUT    := $(BUILD)/verilator
VL_COMMON := --cc --exe --build -j 4 --x-assign fast --x-initial fast -Wno-fatal -Wno-lint -Wno-style \
             --top-module dtof_top -GLOG2B_P=10 -I$(ROOT)/rtl
VL_ABS    := $(addprefix $(ROOT)/,$(TOP_RTL) $(VL_TB))
HARNESS     := $(VL_OUT)/obj/harness
HARNESS_COV := $(VL_OUT)/obj_cov/harness
HARNESS_TR  := $(VL_OUT)/obj_trace/harness
HARNESS_NC  := $(VL_OUT)/obj_nocoates/harness

.PHONY: verilator verilator_regress verilator_coates verilator_nocoates verilator_cov verilator_trace cocotb_top directed
cocotb: cocotb_top
verilator: verilator_regress verilator_coates verilator_nocoates verilator_cov

$(HARNESS): $(TOP_RTL) $(VL_TB) mk/top.mk
	@mkdir -p $(VL_OUT)
	verilator $(VL_COMMON) -O3 -DSIM_ASSERT --assert -Mdir $(VL_OUT)/obj -o harness \
	  -GCOATES_P=1 -CFLAGS "-O2 -DCOATES_P=1" $(VL_ABS) > $(VL_OUT)/build.log 2>&1 || { tail -40 $(VL_OUT)/build.log; exit 1; }

# the same harness built without the Coates unit (COATES_P = 0; harness expects PARAMS.bit16 = 0 and
# CTRL / SHOTS unmapped)
$(HARNESS_NC): $(TOP_RTL) $(VL_TB) mk/top.mk
	@mkdir -p $(VL_OUT)
	verilator $(VL_COMMON) -O3 -DSIM_ASSERT --assert -Mdir $(VL_OUT)/obj_nocoates -o harness \
	  -GCOATES_P=0 -CFLAGS "-O2 -DCOATES_P=0" $(VL_ABS) > $(VL_OUT)/build_nc.log 2>&1 || { tail -40 $(VL_OUT)/build_nc.log; exit 1; }

# coverage build: no SIM_ASSERT (assert-failure branches are not coverage targets; the regression
# build checks them), line + toggle coverage
$(HARNESS_COV): $(TOP_RTL) $(VL_TB) mk/top.mk
	@mkdir -p $(VL_OUT)
	verilator $(VL_COMMON) -O1 --coverage-line --coverage-toggle -Mdir $(VL_OUT)/obj_cov -o harness \
	  $(VL_ABS) > $(VL_OUT)/build_cov.log 2>&1 || { tail -40 $(VL_OUT)/build_cov.log; exit 1; }

$(HARNESS_TR): $(TOP_RTL) $(VL_TB) mk/top.mk
	@mkdir -p $(VL_OUT)
	verilator $(VL_COMMON) -O2 --trace -DSIM_ASSERT --assert -Mdir $(VL_OUT)/obj_trace -o harness \
	  $(VL_ABS) > $(VL_OUT)/build_trace.log 2>&1 || { tail -40 $(VL_OUT)/build_trace.log; exit 1; }
verilator_trace: $(HARNESS_TR)

directed: venv
	$(PY) scripts/directed_cases.py --out $(BUILD)/directed

verilator_regress: $(HARNESS) directed
	@test -f $(BUILD)/data/manifest.json || { echo "ERROR: $(BUILD)/data/manifest.json missing (run make data)"; exit 1; }
	$(PY) tb/verilator/run_regress.py --harness $(HARNESS) --data $(BUILD)/data --directed $(BUILD)/directed \
	  --seeds 0,1,2 --jobs 4 --report reports/bitexact.md --json reports/json/bitexact.json

# Coates pile-up correction enabled (CTRL=1, SHOTS=shots) on the pileup/emerge/headline/crlb data
# (build/coates, scripts/gen_coates_cases.py; build/data untouched), seeds 0,1,2
#   -> reports/bitexact_coates.md, reports/json/bitexact_coates.json
verilator_coates: $(HARNESS)
	@test -f $(BUILD)/data/manifest.json || { echo "ERROR: $(BUILD)/data/manifest.json missing (run make data)"; exit 1; }
	rm -rf $(BUILD)/coates && $(PY) scripts/gen_coates_cases.py --data $(BUILD)/data --out $(BUILD)/coates > $(BUILD)/gen_coates.log
	$(PY) tb/verilator/run_regress.py --harness $(HARNESS) --data $(BUILD)/coates --directed $(BUILD)/coates/no_directed \
	  --seeds 0,1,2 --jobs 4 --title "Coates correction enabled (CTRL=1, SHOTS=shots)" \
	  --report reports/bitexact_coates.md --json reports/json/bitexact_coates.json

# COATES_P = 0 build: directed set with the golden of an engine without the unit (CTRL / SHOTS
# writes ignored) + the pileup data set, seeds 0,1,2 -> reports/bitexact_nocoates.md + json
verilator_nocoates: $(HARNESS_NC)
	@test -f $(BUILD)/data/manifest.json || { echo "ERROR: $(BUILD)/data/manifest.json missing (run make data)"; exit 1; }
	rm -rf $(BUILD)/directed_nc $(BUILD)/data_nc && $(PY) scripts/directed_cases.py --out $(BUILD)/directed_nc --coates-p 0 > /dev/null
	$(PY) scripts/gen_coates_cases.py --data $(BUILD)/data --out $(BUILD)/data_nc --sets pileup --link-only
	$(PY) tb/verilator/run_regress.py --harness $(HARNESS_NC) --data $(BUILD)/data_nc --directed $(BUILD)/directed_nc \
	  --only-set directed,pileup --seeds 0,1,2 --jobs 4 --title "built with COATES_P = 0" \
	  --report reports/bitexact_nocoates.md --json reports/json/bitexact_nocoates.json

verilator_cov: $(HARNESS_COV) directed
	$(PY) tb/verilator/run_coverage.py --harness $(HARNESS_COV) --data $(BUILD)/data \
	  --directed $(BUILD)/directed --out reports/coverage --json reports/json/coverage.json

cocotb_top: venv
	$(PY) tb/cocotb/top/run_top.py

.PHONY: verilator_mutation
verilator_mutation: directed
	$(PY) tb/verilator/mutate.py
