# ae_fp64mul / ae_i2d / ae_polyfit tests.   Run from the repo root:
#   make -f tb/polyfit/polyfit.mk fp64-test
#   make -f tb/polyfit/polyfit.mk polyfit-test   [SEEDS="1 2 3 4 5"] [NCONT=20000]
#   make -f tb/polyfit/polyfit.mk polyfit-lint polyfit-synth polyfit-pnr
PF_ROOT   := $(abspath .)
PF_B      := $(PF_ROOT)/build/polyfit
PF_TB     := $(PF_ROOT)/tb/polyfit
PF_RTL    := $(PF_ROOT)/rtl
PF_VFLAGS := --cc --exe --build -O2 -j 4 -Wall
PY     ?= python3
PF_SEEDS  ?= 1 2 3 4 5
NCONT  ?= 20000
NRAND  ?= 1000000

FP_SRC := $(PF_RTL)/ae_fp64mul.v $(PF_RTL)/ae_i2d.v
PF_SRC := $(PF_RTL)/ae_polyfit.v $(FP_SRC)

.PHONY: fp64-test polyfit-test polyfit-lint polyfit-synth polyfit-pnr

$(PF_B):
	mkdir -p $(PF_B)

# ---------------- fp64 ----------------
$(PF_B)/fp64_vec.txt: $(PF_TB)/gen_fp64.py | $(PF_B)
	$(PY) $(PF_TB)/gen_fp64.py $@ $(NRAND) 1

$(PF_B)/obj_fp64/Vtb_fp64: $(PF_TB)/tb_fp64_top.v $(PF_TB)/tb_fp64.cpp $(FP_SRC) | $(PF_B)
	verilator $(PF_VFLAGS) --top-module tb_fp64_top -Mdir $(PF_B)/obj_fp64 -o Vtb_fp64 \
	  $(PF_TB)/tb_fp64_top.v $(FP_SRC) $(PF_TB)/tb_fp64.cpp

fp64-test: $(PF_B)/fp64_vec.txt $(PF_B)/obj_fp64/Vtb_fp64
	$(PF_B)/obj_fp64/Vtb_fp64 $(PF_B)/fp64_vec.txt

# ---------------- polyfit ----------------
$(PF_B)/pf_stim.txt: $(PF_TB)/gen_polyfit.py | $(PF_B)
	$(PY) $(PF_TB)/gen_polyfit.py $(PF_B)/pf_stim.txt $(NCONT) 1

# default build (MAX_PTS=2048) and a small-RAM build (MAX_PTS=256) to exercise point overflow
$(PF_B)/obj_pf/Vtb_polyfit: $(PF_TB)/tb_polyfit.cpp $(PF_SRC) | $(PF_B)
	verilator $(PF_VFLAGS) --top-module ae_polyfit -GWIN=1 -Mdir $(PF_B)/obj_pf -o Vtb_polyfit \
	  $(PF_SRC) $(PF_TB)/tb_polyfit.cpp

$(PF_B)/obj_pf256/Vtb_polyfit: $(PF_TB)/tb_polyfit.cpp $(PF_SRC) | $(PF_B)
	verilator $(PF_VFLAGS) --top-module ae_polyfit -GWIN=1 -GMAX_PTS=256 -CFLAGS -DMAX_PTS=256 \
	  -Mdir $(PF_B)/obj_pf256 -o Vtb_polyfit $(PF_SRC) $(PF_TB)/tb_polyfit.cpp

polyfit-test: $(PF_B)/pf_stim.txt $(PF_B)/obj_pf/Vtb_polyfit $(PF_B)/obj_pf256/Vtb_polyfit
	@set -e; for s in $(PF_SEEDS); do $(PF_B)/obj_pf/Vtb_polyfit $(PF_B)/pf_stim.txt $$s; done
	$(PF_B)/obj_pf256/Vtb_polyfit $(PF_B)/pf_stim.txt 7

polyfit-lint:
	verilator --lint-only -Wall --top-module ae_polyfit $(PF_SRC)

polyfit-synth: | $(PF_B)
	yosys -q -l $(PF_B)/synth_polyfit.log -p "read_verilog $(PF_SRC); synth_ecp5 -top ae_polyfit" \
	  > /dev/null
	grep -A60 "=== ae_polyfit ===" $(PF_B)/synth_polyfit.log | grep -E "cells|LUT4|TRELLIS_FF|DP16KD|MULT18|CCU2C|PFUMX|L6MUX|TRELLIS_DPR16X4"

# standalone P&R (pin-limited wrapper), ECP5-85F, target 80 MHz; prints the final Max frequency
PF_PNR_FREQ ?= 80
PF_PNR_SEED ?= 1
polyfit-pnr: | $(PF_B)
	yosys -q -l $(PF_B)/pnr_synth.log -p "read_verilog $(PF_SRC) $(PF_TB)/pf_pnr_top.v; \
	  synth_ecp5 -top pf_pnr_top -json $(PF_B)/pf_pnr.json" > /dev/null
	nextpnr-ecp5 --85k --package CABGA381 --freq $(PF_PNR_FREQ) --timing-allow-fail --seed $(PF_PNR_SEED) \
	  --json $(PF_B)/pf_pnr.json --log $(PF_B)/pf_pnr.log > /dev/null 2>&1
	grep "Max frequency" $(PF_B)/pf_pnr.log | tail -1
