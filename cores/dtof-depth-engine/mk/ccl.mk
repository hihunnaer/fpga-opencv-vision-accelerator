# Stretch 5 (added after the freeze): CCL chain demo, depth stream -> threshold -> CCL blob analyser ->
# obstacle boxes (rtl/depth_threshold.sv, rtl/ccl_blob.sv, rtl/depth_ccl_chain.sv, rtl/dtof_ccl_chain.sv).
#   make ccl              all of the below
#   make ccl_regress      Verilator bit-exact regression vs golden/ccl_ref.py (scenario depth frames x 4 threshold
#                         settings, random + adversarial masks, stream corners; seeds 0,1,2) + photons -> boxes through
#                         dtof_ccl_chain -> reports/bitexact_ccl.md, reports/json/ccl_bitexact.json
#   make ccl_mutants      RTL mutants of ccl_blob / depth_threshold vs the same stimuli (runs ccl_regress first)
#                         -> reports/json/ccl_mutation.json
#   make ccl_formal       SBY: AXI4-Stream protocol + box-count / record consistency on ccl_blob (small parameters)
#                         -> reports/formal_ccl.log, reports/json/ccl_formal.json
#   make ccl_ppa          yosys synth_ecp5 + nextpnr-ecp5 of depth_ccl_chain (64x64, 255 labels) -> reports/ppa_ccl.md
#   make ccl_fig          docs/img/ccl_boxes.png from the dtof_ccl_chain (photons -> boxes) RTL run
CCL_RTL      := rtl/depth_threshold.sv rtl/ccl_blob.sv rtl/depth_ccl_chain.sv
CCL_OUT      := $(BUILD)/ccl
CCL_G        := -GMAX_W=64 -GMAX_H=64 -GMAX_LABELS=255
CCL_VL       := --cc --exe --build -j 4 --x-assign fast --x-initial fast -Wno-fatal -Wno-lint -Wno-style -O3 \
                -CFLAGS -O2 -I$(ROOT)/rtl
CCL_HARNESS  := $(CCL_OUT)/obj/harness
CCL_HARN_ENG := $(CCL_OUT)/obj_eng/harness
CCL_HARN_BIG := $(CCL_OUT)/obj_big/harness

.PHONY: ccl ccl_regress ccl_mutants ccl_formal ccl_ppa ccl_fig
ccl: lint_ccl ccl_regress ccl_mutants ccl_formal ccl_ppa ccl_fig
verilator: ccl_regress ccl_mutants
formal: ccl_formal
pnr: ccl_ppa
quality: ccl_fig

$(CCL_HARNESS): $(CCL_RTL) tb/ccl/harness.cpp mk/ccl.mk
	@mkdir -p $(CCL_OUT)
	verilator $(CCL_VL) --top-module depth_ccl_chain $(CCL_G) -Mdir $(CCL_OUT)/obj -o harness \
	  $(addprefix $(ROOT)/,$(CCL_RTL)) $(ROOT)/tb/ccl/harness.cpp > $(CCL_OUT)/build.log 2>&1 || { tail -30 $(CCL_OUT)/build.log; exit 1; }

# second build for the 15-bit count saturation (> 32767 pixels in a component)
$(CCL_HARN_BIG): $(CCL_RTL) tb/ccl/harness.cpp mk/ccl.mk
	@mkdir -p $(CCL_OUT)
	verilator $(CCL_VL) --top-module depth_ccl_chain -GMAX_W=256 -GMAX_H=160 -GMAX_LABELS=255 -Mdir $(CCL_OUT)/obj_big \
	  -o harness $(addprefix $(ROOT)/,$(CCL_RTL)) $(ROOT)/tb/ccl/harness.cpp > $(CCL_OUT)/build_big.log 2>&1 \
	  || { tail -30 $(CCL_OUT)/build_big.log; exit 1; }

$(CCL_HARN_ENG): $(wildcard rtl/*.sv) tb/ccl/harness.cpp mk/ccl.mk
	@mkdir -p $(CCL_OUT)
	verilator $(CCL_VL) -CFLAGS -DENGINE=1 --top-module dtof_ccl_chain $(CCL_G) -GLOG2B_P=10 -Mdir $(CCL_OUT)/obj_eng \
	  -o harness $(addprefix $(ROOT)/,$(wildcard rtl/*.sv)) $(ROOT)/tb/ccl/harness.cpp > $(CCL_OUT)/build_eng.log 2>&1 \
	  || { tail -30 $(CCL_OUT)/build_eng.log; exit 1; }

ccl_regress: $(CCL_HARNESS) $(CCL_HARN_ENG) $(CCL_HARN_BIG) data
	$(PY) tb/ccl/run_ccl.py --harness $(CCL_HARNESS) --harness-eng $(CCL_HARN_ENG) --harness-big $(CCL_HARN_BIG) \
	  --data $(BUILD)/data --out $(CCL_OUT)

# the mutants run on the stimuli ccl_regress writes to $(CCL_OUT)/stim
ccl_mutants: ccl_regress
	$(PY) tb/ccl/mutate_ccl.py --stim $(CCL_OUT)/stim --out $(CCL_OUT)/mut

ccl_formal: venv $(SBY)
	$(PY) formal/run_ccl_formal.py

ccl_ppa:
	$(PY) scripts/pnr_ccl.py

ccl_fig: ccl_regress
	$(PY) scripts/ccl_figure.py --run $(CCL_OUT)/eng

# lint of the new tops (kept here rather than in mk/lint.mk); `make lint` runs it
.PHONY: lint_ccl
lint: lint_ccl
lint_ccl:
	@set -e; for t in ccl_blob depth_threshold depth_ccl_chain dtof_ccl_chain ccl_pnr_wrapper; do \
	  for d in "" "-DSIM_ASSERT"; do \
	    echo "verilator --lint-only -Wall $$d --top-module $$t"; \
	    verilator --lint-only -Wall $$d -Irtl --top-module $$t $(LINT_RTL); \
	  done; done
	@set -e; for g in "-GMAX_W=3 -GMAX_H=2 -GMAX_LABELS=1" "-GMAX_W=100 -GMAX_H=7 -GMAX_LABELS=1000" \
	  "-GMAX_W=4096 -GMAX_H=4096 -GMAX_LABELS=65535"; do \
	  echo "verilator --lint-only -Wall $$g --top-module ccl_blob"; \
	  verilator --lint-only -Wall $$g -Irtl --top-module ccl_blob $(LINT_RTL); done
	yosys -q -p 'read_verilog -sv $(CCL_RTL); synth -top depth_ccl_chain' > /dev/null
	@echo "lint: CCL chain tops clean"
