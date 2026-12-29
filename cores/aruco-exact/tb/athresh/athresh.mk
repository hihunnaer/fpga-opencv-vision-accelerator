# ae_athresh verification (include from the top-level Makefile; run from the repo root)
#   make athresh-test    magic ROM check + lint + vectors (golden & cv2 cross-check) + sim, 6 seeds
#   make athresh-synth   Yosys ECP5 synthesis, resource report in build/athresh/yosys.log
#   make athresh-vcd     seed-1 run with VCD trace (build/athresh/tb.vcd)

ATH_DIR    := build/athresh
ATH_RTL    := rtl/ae_athresh.v
ATH_TB     := tb/athresh/tb_athresh.cpp
ATH_VEC    := $(ATH_DIR)/vectors.bin
ATH_BIN    := $(ATH_DIR)/obj/Vae_athresh
ATH_SEEDS  ?= 0 1 2 3 4 5
ATH_PNR_SEED ?= 1
ATH_VFLAGS := --cc --exe --build -O2 -j 4 -Wall --top-module ae_athresh -CFLAGS -O2

.PHONY: athresh-test athresh-magic athresh-lint athresh-synth athresh-vcd

athresh-magic:
	python3 scripts/gen_athresh_magic.py --check

athresh-lint:
	verilator --lint-only -Wall $(ATH_RTL)

$(ATH_VEC): tb/athresh/gen_vectors.py golden/aexact/athresh.py
	python3 tb/athresh/gen_vectors.py

$(ATH_BIN): $(ATH_RTL) $(ATH_TB)
	mkdir -p $(ATH_DIR)
	verilator $(ATH_VFLAGS) --Mdir $(ATH_DIR)/obj $(ATH_RTL) $(abspath $(ATH_TB))

athresh-test: athresh-magic athresh-lint $(ATH_VEC) $(ATH_BIN)
	@set -e; for s in $(ATH_SEEDS); do $(ATH_BIN) $(ATH_VEC) $$s; done
	@echo "athresh-test PASSED (seeds $(ATH_SEEDS))"

athresh-synth:
	mkdir -p $(ATH_DIR)
	yosys -q -l $(ATH_DIR)/yosys.log -p "read_verilog $(ATH_RTL); synth_ecp5 -top ae_athresh; stat" > /dev/null
	@grep -A12 "Number of cells" $(ATH_DIR)/yosys.log | tail -11

athresh-vcd: $(ATH_VEC)
	verilator $(ATH_VFLAGS) --trace --Mdir $(ATH_DIR)/obj_trace $(ATH_RTL) $(abspath $(ATH_TB))
	$(ATH_DIR)/obj_trace/Vae_athresh $(ATH_VEC) 1 --vcd $(ATH_DIR)/tb.vcd

# Standalone timing: pin-limited wrapper, Yosys + nextpnr on ECP5-85F (target >= 80 MHz)
.PHONY: athresh-pnr
athresh-pnr:
	mkdir -p $(ATH_DIR)
	yosys -q -l $(ATH_DIR)/pnr_yosys.log -p "read_verilog $(ATH_RTL) tb/athresh/athresh_pnr_top.v; synth_ecp5 -top athresh_pnr_top -json $(ATH_DIR)/pnr.json" > /dev/null
	nextpnr-ecp5 --85k --package CABGA381 --freq 80 --timing-allow-fail --seed $(ATH_PNR_SEED) \
	  --json $(ATH_DIR)/pnr.json --textcfg $(ATH_DIR)/pnr.config -l $(ATH_DIR)/pnr.log > /dev/null 2>&1
	@grep "Max frequency" $(ATH_DIR)/pnr.log | tail -1
	@grep -A6 "Device utilisation" $(ATH_DIR)/pnr.log | grep -E "TRELLIS_SLICE|DP16KD|MULT18|TRELLIS_FF|TRELLIS_COMB" || true
