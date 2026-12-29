# Stretch 4 (added after the freeze): flash-array mode, rtl/dtof_flash_top.sv = FLASH_P lanes of dtof_top.
#   make flash_data        split build/data column-interleaved into P lanes + per-lane golden (P = 1, 2, 4, 8; the
#                          headline set only for P = 4) -> build/flash<P>/ (scripts/gen_flash_cases.py; golden self-check)
#   make verilator_flash   bit-exact regression (P = 4: all sets seed 0 + all but headline seed 1 (gaps/stalls); P = 2, 8:
#                          all but headline seed 0 + bulk/multiframe/pileup with gaps/stalls; P = 1: all but headline;
#                          pixel periods from the seed-0 bulk runs) of the P-lane top vs the per-lane golden and, re-interleaved, vs
#                          the single-pixel golden of the whole image -> reports/bitexact_flash.md, json
#                          + mutants of the flash glue -> reports/json/mutation_flash.json
#   make formal_flash      glue proof (lanes abstracted, k-induction) + bounded per-lane framing with real lanes
#                          -> reports/json/formal_flash.json, reports/formal_flash.log
#   make pnr_flash         yosys + nextpnr-ecp5 for FLASH_P = 1, 2, 4 (P = 8, 16: make pnr_flash_max) and
#                          the analytical xc7z020 RAMB18/RAMB36 estimate -> reports/ppa_flash.md, json,
#                          docs/img/flash_ebr_budget.png
#   make lint_flash        verilator -Wall of dtof_flash_top / pnr_flash_wrapper for FLASH_P = 1, 3, 4, 8
FLASH_PS     := 1 2 4 8
# every set but the 60 large headline images (those run only at P = 4, seed 0)
FLASH_NH     := bulk,crlb,emerge,multiframe,pileup
# own name for the Verilator build dir: top.mk (defines VL_OUT) is included after this file
FLASH_VLO    := $(BUILD)/verilator
FLASH_SRC    := $(filter-out rtl/pnr_wrapper.sv rtl/pnr_flash_wrapper.sv,$(sort $(wildcard rtl/*.sv)))
FLASH_VL_SRC := $(addprefix $(ROOT)/,$(FLASH_SRC) tb/verilator/dtof_chk.sv tb/verilator/flash_harness.cpp)
FLASH_HARN    = $(FLASH_VLO)/obj_flash$(1)/harness

.PHONY: flash_data verilator_flash mutation_flash formal_flash pnr_flash lint_flash
verilator: verilator_flash
formal: formal_flash
pnr: pnr_flash
lint: lint_flash

$(FLASH_VLO)/obj_flash%/harness: $(FLASH_SRC) tb/verilator/dtof_chk.sv tb/verilator/flash_harness.cpp mk/flash.mk
	@mkdir -p $(FLASH_VLO)
	verilator --cc --exe --build -j 4 --x-assign fast --x-initial fast -Wno-fatal -Wno-lint -Wno-style \
	  --top-module dtof_flash_top -GLOG2B_P=10 -GFLASH_P=$* -I$(ROOT)/rtl -O3 -DSIM_ASSERT --assert \
	  -Mdir $(FLASH_VLO)/obj_flash$* -o harness -CFLAGS "-O2 -DFLASH_P=$*" $(FLASH_VL_SRC) \
	  > $(FLASH_VLO)/build_flash$*.log 2>&1 || { tail -40 $(FLASH_VLO)/build_flash$*.log; exit 1; }

flash_data: venv
	@test -f $(BUILD)/data/manifest.json || { echo "ERROR: $(BUILD)/data/manifest.json missing (run make data)"; exit 1; }
	@set -e; for p in $(FLASH_PS); do rm -rf $(BUILD)/flash$$p; \
	  sets=$$( [ $$p = 4 ] && echo "" || echo "$(FLASH_NH)" ); \
	  $(PY) scripts/gen_flash_cases.py --data $(BUILD)/data --out $(BUILD)/flash$$p --p $$p --sets "$$sets"; done

verilator_flash: $(foreach p,$(FLASH_PS),$(call FLASH_HARN,$(p))) flash_data
	$(PY) tb/verilator/run_flash.py --jobs 4 \
	  --group 4:$(call FLASH_HARN,4):$(BUILD)/flash4:0 \
	  --group 4:$(call FLASH_HARN,4):$(BUILD)/flash4:1:$(FLASH_NH) \
	  --group 2:$(call FLASH_HARN,2):$(BUILD)/flash2:0 \
	  --group 8:$(call FLASH_HARN,8):$(BUILD)/flash8:0 \
	  --group 1:$(call FLASH_HARN,1):$(BUILD)/flash1:0 \
	  --group 8:$(call FLASH_HARN,8):$(BUILD)/flash8:2:bulk,multiframe,pileup \
	  --group 2:$(call FLASH_HARN,2):$(BUILD)/flash2:1:bulk,multiframe,pileup \
	  --title "Flash-array mode: dtof_flash_top, FLASH_P lanes (stretch 4)" \
	  --report reports/bitexact_flash.md --json reports/json/bitexact_flash.json
	$(MAKE) -s mutation_flash

mutation_flash: venv
	$(PY) tb/verilator/mutate_flash.py

formal_flash: venv
	$(PY) formal/run_flash_formal.py

pnr_flash: venv
	$(PY) scripts/pnr_flash.py

lint_flash:
	@set -e; for p in 1 3 4 8; do for t in dtof_flash_top pnr_flash_wrapper; do for d in "" "-DSIM_ASSERT"; do \
	  echo "verilator --lint-only -Wall $$d -GFLASH_P=$$p --top-module $$t"; \
	  verilator --lint-only -Wall $$d -GFLASH_P=$$p -Irtl --top-module $$t $(sort $(wildcard rtl/*.sv)); \
	done; done; done
	@echo "lint_flash: verilator -Wall clean"

# P = 8 (~25 min of nextpnr) and 16 (router > 70 min) on the 85F: not part of `make all`; the result is kept in
# reports/json/ppa_flash.json and shown by later `make pnr_flash` runs
.PHONY: pnr_flash_max
pnr_flash_max: venv
	$(PY) scripts/pnr_flash.py --max
