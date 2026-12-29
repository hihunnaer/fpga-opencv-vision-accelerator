# Stretch 3 (spec §4.T / §5.T): 4 bins/clk scan (BPC_P = 4) and top-2 peaks (TOP2_P = 1).
# (Named top2.mk so that it is included after top.mk, whose variables it uses.)
#   make verilator_x4     harness BPC_P = 4, TOP2_P = 1, COATES_P = 0:
#                         build/data (CTRL = 0: the default golden) + build/top2 (CTRL = 4, top2_p = 1 golden,
#                         incl. the two-return set) + the whole directed set with the coates_p = 0 / top2_p = 1
#                         golden, seeds 0,1,2 -> reports/bitexact_x4.md, reports/json/bitexact_x4.json
#                         harness BPC_P = 4, TOP2_P = 0 (pure 4 bins/clk build): build/data + directed (coates_p = 0)
#                         -> reports/bitexact_x4n.md, reports/json/bitexact_x4n.json
#                         + peak/hist datapath mutants against the t2_* directed cases -> reports/json/mutation_x4.json
#   make verilator_t2     harness BPC_P = 1, TOP2_P = 1, COATES_P = 1 (top-2 at 1 bin/clk, gearbox, Coates in
#                         the path): build/top2 + the whole directed set (coates_p = 1, top2_p = 1 golden)
#                         -> reports/bitexact_t2.md, reports/json/bitexact_t2.json
#                         harness BPC_P = 1, TOP2_P = 1, COATES_P = 0: the whole directed set (coates_p = 0 / top2_p = 1
#                         golden, = build/directed_x4) + the CTRL = 4 pileup set -> reports/bitexact_t2n.md, json
#   make verilator_cov_x4 coverage of the BPC_P = 4 / TOP2_P = 1 build and of the BPC_P = 1 / TOP2_P = 1 build
#                         -> reports/coverage_x4/, reports/coverage_t2/, reports/json/coverage_{x4,t2}.json
#   make cocotb_x4        peak_unit4 standalone (golden, gaps, back-pressure) + mutants -> reports/json/peak4_cocotb.json,
#                         reports/json/mutation_peak4.json; the same tests on the Yosys netlist of peak_unit4
#                         -> reports/json/peak4_netlist_cocotb.json
#   make quality_top2     two-return quality report from the RTL outputs -> reports/quality_top2.md, json
#   make formal_equiv_top2  BPC_P = 1 / TOP2_P = 0 (default) build == the engine before stretch 3 (formal/ref_pre_top2
#                         = v1.2), yosys sequential equivalence -> reports/json/formal.json (key "equiv_notop2")
#   pixel periods per L of the default / BPC_P = 4 / top-2 builds (scripts/measure_period.py, part of verilator_x4)
#                         -> reports/pixel_period.md, reports/json/pixel_period.json (read by scripts/pnr.py)
HARNESS_X4     := $(VL_OUT)/obj_x4/harness
HARNESS_X4N    := $(VL_OUT)/obj_x4n/harness
HARNESS_T2     := $(VL_OUT)/obj_t2/harness
HARNESS_X4_COV := $(VL_OUT)/obj_x4_cov/harness
HARNESS_T2_COV := $(VL_OUT)/obj_t2_cov/harness
HARNESS_T2N    := $(VL_OUT)/obj_t2n/harness
TOP2_RTL  := rtl/hist_unit4.sv rtl/peak_unit4.sv rtl/frac_divp.sv rtl/scan_gb14.sv
VL_ABS_X4 := $(VL_ABS) $(addprefix $(ROOT)/,$(TOP2_RTL))
X4_G      := -GCOATES_P=0 -GBPC_P=4 -GTOP2_P=1
X4_D      := -DCOATES_P=0 -DBPC_P=4 -DTOP2_P=1
X4N_G     := -GCOATES_P=0 -GBPC_P=4 -GTOP2_P=0
X4N_D     := -DCOATES_P=0 -DBPC_P=4 -DTOP2_P=0
T2_G      := -GCOATES_P=1 -GBPC_P=1 -GTOP2_P=1
T2_D      := -DCOATES_P=1 -DBPC_P=1 -DTOP2_P=1
T2N_G     := -GCOATES_P=0 -GBPC_P=1 -GTOP2_P=1
T2N_D     := -DCOATES_P=0 -DBPC_P=1 -DTOP2_P=1

.PHONY: verilator_x4 verilator_t2 verilator_cov_x4 cocotb_x4 quality_top2 top2_data formal_equiv_top2 pixel_period
formal: formal_equiv_top2
quality: quality_top2
verilator: verilator_x4 verilator_t2 verilator_cov_x4
cocotb: cocotb_x4

$(HARNESS_X4): $(TOP_RTL) $(TOP2_RTL) $(VL_TB) mk/top.mk mk/top2.mk
	@mkdir -p $(VL_OUT)
	verilator $(VL_COMMON) -O3 -DSIM_ASSERT --assert -Mdir $(VL_OUT)/obj_x4 -o harness $(X4_G) \
	  -CFLAGS "-O2 $(X4_D)" $(VL_ABS_X4) > $(VL_OUT)/build_x4.log 2>&1 || { tail -40 $(VL_OUT)/build_x4.log; exit 1; }

$(HARNESS_X4N): $(TOP_RTL) $(TOP2_RTL) $(VL_TB) mk/top.mk mk/top2.mk
	@mkdir -p $(VL_OUT)
	verilator $(VL_COMMON) -O3 -DSIM_ASSERT --assert -Mdir $(VL_OUT)/obj_x4n -o harness $(X4N_G) \
	  -CFLAGS "-O2 $(X4N_D)" $(VL_ABS_X4) > $(VL_OUT)/build_x4n.log 2>&1 || { tail -40 $(VL_OUT)/build_x4n.log; exit 1; }

$(HARNESS_T2): $(TOP_RTL) $(TOP2_RTL) $(VL_TB) mk/top.mk mk/top2.mk
	@mkdir -p $(VL_OUT)
	verilator $(VL_COMMON) -O3 -DSIM_ASSERT --assert -Mdir $(VL_OUT)/obj_t2 -o harness $(T2_G) \
	  -CFLAGS "-O2 $(T2_D)" $(VL_ABS_X4) > $(VL_OUT)/build_t2.log 2>&1 || { tail -40 $(VL_OUT)/build_t2.log; exit 1; }

$(HARNESS_T2N): $(TOP_RTL) $(TOP2_RTL) $(VL_TB) mk/top.mk mk/top2.mk
	@mkdir -p $(VL_OUT)
	verilator $(VL_COMMON) -O3 -DSIM_ASSERT --assert -Mdir $(VL_OUT)/obj_t2n -o harness $(T2N_G) \
	  -CFLAGS "-O2 $(T2N_D)" $(VL_ABS_X4) > $(VL_OUT)/build_t2n.log 2>&1 || { tail -40 $(VL_OUT)/build_t2n.log; exit 1; }

$(HARNESS_X4_COV): $(TOP_RTL) $(TOP2_RTL) $(VL_TB) mk/top.mk mk/top2.mk
	@mkdir -p $(VL_OUT)
	verilator $(VL_COMMON) -O1 --coverage-line --coverage-toggle -Mdir $(VL_OUT)/obj_x4_cov -o harness $(X4_G) \
	  -CFLAGS "$(X4_D)" $(VL_ABS_X4) > $(VL_OUT)/build_x4_cov.log 2>&1 || { tail -40 $(VL_OUT)/build_x4_cov.log; exit 1; }

$(HARNESS_T2_COV): $(TOP_RTL) $(TOP2_RTL) $(VL_TB) mk/top.mk mk/top2.mk
	@mkdir -p $(VL_OUT)
	verilator $(VL_COMMON) -O1 --coverage-line --coverage-toggle -Mdir $(VL_OUT)/obj_t2_cov -o harness $(T2_G) \
	  -CFLAGS "$(T2_D)" $(VL_ABS_X4) > $(VL_OUT)/build_t2_cov.log 2>&1 || { tail -40 $(VL_OUT)/build_t2_cov.log; exit 1; }

top2_data: venv
	@test -f $(BUILD)/data/manifest.json || { echo "ERROR: $(BUILD)/data/manifest.json missing (run make data)"; exit 1; }
	rm -rf $(BUILD)/top2 $(BUILD)/directed_x4 $(BUILD)/directed_x4n $(BUILD)/directed_t2
	$(PY) scripts/gen_top2_cases.py --data $(BUILD)/data --out $(BUILD)/top2 > $(BUILD)/gen_top2.log
	$(PY) scripts/directed_cases.py --out $(BUILD)/directed_x4 --coates-p 0 --top2-p 1 > /dev/null
	$(PY) scripts/directed_cases.py --out $(BUILD)/directed_x4n --coates-p 0 --top2-p 0 > /dev/null
	$(PY) scripts/directed_cases.py --out $(BUILD)/directed_t2 --coates-p 1 --top2-p 1 > /dev/null

verilator_x4: $(HARNESS_X4) $(HARNESS_X4N) top2_data
	$(PY) tb/verilator/run_regress.py --harness $(HARNESS_X4) --data $(BUILD)/data --extra-data $(BUILD)/top2 \
	  --directed $(BUILD)/directed_x4 --seeds 0,1,2 --jobs 4 \
	  --title "4 bins/clk + top-2 (BPC_P = 4, TOP2_P = 1, COATES_P = 0; build/data CTRL = 0, build/top2 CTRL = 4)" \
	  --report reports/bitexact_x4.md --json reports/json/bitexact_x4.json
	$(PY) tb/verilator/run_regress.py --harness $(HARNESS_X4N) --data $(BUILD)/data --directed $(BUILD)/directed_x4n \
	  --seeds 0,1,2 --jobs 4 --title "4 bins/clk without top-2 (BPC_P = 4, TOP2_P = 0, COATES_P = 0)" \
	  --report reports/bitexact_x4n.md --json reports/json/bitexact_x4n.json
	$(PY) tb/verilator/mutate_x4.py

verilator_t2: $(HARNESS_T2) $(HARNESS_T2N) top2_data
	$(PY) tb/verilator/run_regress.py --harness $(HARNESS_T2) --data $(BUILD)/top2 --directed $(BUILD)/directed_t2 \
	  --seeds 0,1,2 --jobs 4 --title "top-2 at 1 bin/clk (BPC_P = 1, TOP2_P = 1, COATES_P = 1; build/top2 CTRL = 4)" \
	  --report reports/bitexact_t2.md --json reports/json/bitexact_t2.json
	$(PY) tb/verilator/run_regress.py --harness $(HARNESS_T2N) --data $(BUILD)/top2 --directed $(BUILD)/directed_x4 \
	  --only-set directed,pileup --seeds 0,1,2 --jobs 4 \
	  --title "top-2 at 1 bin/clk without Coates (BPC_P = 1, TOP2_P = 1, COATES_P = 0; directed + pileup CTRL = 4)" \
	  --report reports/bitexact_t2n.md --json reports/json/bitexact_t2n.json
	$(MAKE) -s pixel_period

pixel_period: $(HARNESS) $(HARNESS_X4) $(HARNESS_X4N) $(HARNESS_T2)
	$(PY) scripts/measure_period.py default=$(HARNESS) x4n=$(HARNESS_X4N) x4=$(HARNESS_X4) x4_top2=$(HARNESS_X4):top2 \
	  t2_top2=$(HARNESS_T2):top2

verilator_cov_x4: $(HARNESS_X4_COV) $(HARNESS_T2_COV)
	@test -f $(BUILD)/top2/manifest.json || { echo "ERROR: run make verilator_x4 first"; exit 1; }
	$(PY) tb/verilator/run_coverage.py --harness $(HARNESS_X4_COV) --data $(BUILD)/top2 \
	  --directed $(BUILD)/directed_x4 --out reports/coverage_x4 --json reports/json/coverage_x4.json \
	  --title "dtof_top built with BPC_P = 4, TOP2_P = 1, COATES_P = 0"
	$(PY) tb/verilator/run_coverage.py --harness $(HARNESS_T2_COV) --data $(BUILD)/top2 \
	  --directed $(BUILD)/directed_t2 --out reports/coverage_t2 --json reports/json/coverage_t2.json \
	  --title "dtof_top built with BPC_P = 1, TOP2_P = 1, COATES_P = 1"

cocotb_x4: venv
	$(PY) tb/cocotb/peak4/run_peak4.py
	$(PY) tb/cocotb/peak4/run_peak4.py --netlist
	$(PY) tb/cocotb/peak4/mutants.py

quality_top2: venv
	$(PY) scripts/quality_top2.py --top2 $(BUILD)/top2

formal_equiv_top2: venv
	$(PY) formal/run_equiv_notop2.py
