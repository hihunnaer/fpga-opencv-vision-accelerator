# RTL-only Makefile fragment. Included from the top Makefile, or:
#   make -f mk/rtl.mk <target> [VARIANT=A|B]
# VARIANT=A (default): broadcast array (rtl/mac_array_a.sv), all paths/outputs as before.
# VARIANT=B: systolic array (rtl/mac_array_b.sv) via -DNPU_ARRAY_VARIANT=1; separate build dirs
#   (build/verilator_b, build/*_b program/test dirs) and *_b report files.
# Targets: lint, unit, sim-build, sim-cov-build, sim-oneshot, sim-prog, coverage, synth, synth-pnr-wrapper
RTL_ROOT   ?= $(abspath $(dir $(lastword $(MAKEFILE_LIST)))/..)
VENV       ?= $(RTL_ROOT)/.venv
PY         ?= $(abspath $(VENV))/bin/python
VARIANT    ?= A
ifeq ($(VARIANT),A)
ARRAY_SRC  := mac_array_a.sv
else
ARRAY_SRC  := mac_array_b.sv
endif
# only the selected array is read (npu_top elaborates just one generate branch); reading the
# unused module as well perturbs ABC and shifts Variant A's LUT4 count by ~4%
# v2.0: vpu_alu (ADD input stage + SUB / MUL) replaces add_unit in npu_top; add_unit stays as a unit-tested block
RTL_SRCS   := $(addprefix $(RTL_ROOT)/rtl/,sdp_ram.sv $(ARRAY_SRC) acc_unit.sv ppu.sv vpu_alu.sv vpu_lut.sv \
                smax_recip.sv vpu_core.sv dma_engine.sv sequencer.sv img_loader.sv result_unit.sv axil_regs.sv npu_top.sv)
ifeq ($(VARIANT),A)
VSUF       :=
VDEF       :=
YDEF       :=
else ifeq ($(VARIANT),B)
VSUF       := _b
VDEF       := -DNPU_ARRAY_VARIANT=1
YDEF       := -DNPU_ARRAY_VARIANT=1
else
$(error VARIANT must be A or B)
endif
# COLS sweep (output-channel lanes 4 / 8 / 16; default 8 = delivered build, nothing changes).
# COLS != 8 adds -DNPU_COLS and a _c<COLS> suffix to every build / program / report path.
COLS       ?= 8
ifneq ($(COLS),8)
VSUF       := $(VSUF)_c$(COLS)
VDEF       += -DNPU_COLS=$(COLS)
YDEF       += -DNPU_COLS=$(COLS)
endif
export NPU_COLS := $(COLS)
# python tools (compiler/emit.py -> cycle_model) pick the variant's cycle model from this
export NPU_VARIANT := $(VARIANT)
VBUILD     := $(RTL_ROOT)/build/verilator$(VSUF)
VFLAGS     := --cc --exe --build -O3 --x-assign fast --x-initial fast -Wno-fatal -j 4 \
              -CFLAGS "-O2 -std=c++17" --top-module npu_top $(VDEF) $(if $(filter-out 8,$(COLS)),-CFLAGS -DNPU_SIM_COLS=$(COLS))
PROG       ?= $(RTL_ROOT)/build/prog_m$(VSUF)
PROG2      ?= $(RTL_ROOT)/build/prog_w$(VSUF)
# v1.4: Net-DS (depthwise-separable + residual ADD) runs third on the same bitstream, no reset
PROG3      ?= $(RTL_ROOT)/build/prog_ds$(VSUF)
# v2.0: Net-ViT (tiny Vision Transformer) runs fourth on the same bitstream, no reset (COLS = 8 only)
PROG4      ?= $(if $(filter 8,$(COLS)),$(RTL_ROOT)/build/prog_vit$(VSUF),)
P4ARG      := $(if $(PROG4),--prog4 $(PROG4),)
# v2.1: MobileNetV2 (DRAM + DMA) runs fifth on the same bitstream, no reset (COLS = 8 only)
MBV2       ?= $(if $(filter 8,$(COLS)),$(RTL_ROOT)/build/prog_mbv2$(VSUF),)
# v2.2: MobileNetV3-Small runs sixth (after MobileNetV2), same bitstream, no reset
MBV3       ?= $(if $(filter 8,$(COLS)),$(RTL_ROOT)/build/prog_mbv3$(VSUF),)
MBARG      := $(if $(MBV2),--mbv2 $(MBV2) --mbv2-readback 50,) $(if $(MBV3),--mbv3 $(MBV3) --mbv3-readback 50,)
VIT_ONESHOT ?= $(RTL_ROOT)/build/vit_oneshot$(VSUF)
ONESHOT    ?= $(RTL_ROOT)/build/oneshot$(VSUF)
ONESHOT_BIG ?= $(RTL_ROOT)/build/oneshot_big$(VSUF)
COVDIR     := $(RTL_ROOT)/reports/coverage$(VSUF)
SEED       ?= 1

.PHONY: lint unit sim-build sim-cov-build sim-oneshot sim-prog coverage synth synth-pnr-wrapper rtl-all

lint:
	verilator --lint-only -Wall -sv $(VDEF) $(RTL_SRCS) --top-module npu_top
	verilator --lint-only -Wall -sv $(VDEF) $(RTL_SRCS) $(RTL_ROOT)/rtl/pnr_wrapper.sv --top-module pnr_wrapper
	@echo "LINT CLEAN"

unit:
	cd $(RTL_ROOT)/tb/cocotb && $(PY) -m pytest -q -p no:cacheprovider test_runner.py

$(VBUILD)/npu_sim: $(RTL_SRCS) $(RTL_ROOT)/tb/verilator/npu_sim.cpp
	mkdir -p $(VBUILD)/obj
	verilator $(VFLAGS) --Mdir $(VBUILD)/obj -o $(VBUILD)/npu_sim $(RTL_SRCS) $(RTL_ROOT)/tb/verilator/npu_sim.cpp

sim-build: $(VBUILD)/npu_sim

$(VBUILD)/npu_sim_cov: $(RTL_SRCS) $(RTL_ROOT)/tb/verilator/npu_sim.cpp
	mkdir -p $(VBUILD)/obj_cov
	verilator $(VFLAGS) --coverage-line --Mdir $(VBUILD)/obj_cov -o $(VBUILD)/npu_sim_cov $(RTL_SRCS) $(RTL_ROOT)/tb/verilator/npu_sim.cpp

sim-cov-build: $(VBUILD)/npu_sim_cov

# depends on the cycle model: the meta.json files carry the model's expected PERF_LAYER cycles
$(ONESHOT_BIG)/test_0000/meta.json: $(RTL_ROOT)/compiler/cycle_model.py
	$(PY) $(RTL_ROOT)/tb/verilator/gen_big_oneshot.py $(ONESHOT_BIG)

sim-oneshot: sim-build $(ONESHOT_BIG)/test_0000/meta.json
	$(VBUILD)/npu_sim --variant $(VARIANT) --oneshot-tests $(ONESHOT) --seed $(SEED) --result-json $(RTL_ROOT)/build/oneshot$(VSUF)_rtl_result.json
	$(VBUILD)/npu_sim --variant $(VARIANT) --oneshot-tests $(ONESHOT_BIG) --seed $(SEED) --result-json $(RTL_ROOT)/build/oneshot_big$(VSUF)_rtl_result.json
	$(if $(PROG4),test -d $(VIT_ONESHOT) || $(PY) $(RTL_ROOT)/tb/gen_vit_oneshot.py $(VIT_ONESHOT) 40 2000)
	$(if $(PROG4),$(VBUILD)/npu_sim --variant $(VARIANT) --vit-oneshot-tests $(VIT_ONESHOT) --seed $(SEED) --result-json $(RTL_ROOT)/build/vit_oneshot$(VSUF)_rtl_result.json)

sim-prog: sim-build
	$(VBUILD)/npu_sim --variant $(VARIANT) --prog $(PROG) --prog2 $(PROG2) --prog3 $(PROG3) $(P4ARG) --seed 2 --gap-pct 60 --stall-pct 60 --max-images 500 --result-json $(RTL_ROOT)/build/bp_seed2$(VSUF).json --quiet
	$(VBUILD)/npu_sim --variant $(VARIANT) --prog $(PROG) --prog2 $(PROG2) --prog3 $(PROG3) $(P4ARG) --seed 3 --burst-stall 5000 --max-images 300 --result-json $(RTL_ROOT)/build/bp_seed3$(VSUF).json --quiet
	$(VBUILD)/npu_sim --variant $(VARIANT) --prog $(PROG) --prog2 $(PROG2) --prog3 $(PROG3) $(P4ARG) $(MBARG) --seed $(SEED) --readback 50 --dump-pe $(RTL_ROOT)/build/pe_dump$(VSUF).txt

# line coverage: one-shot suite + both programs (subset of images) on the coverage build
coverage: sim-cov-build $(ONESHOT_BIG)/test_0000/meta.json
	rm -f $(VBUILD)/cov_*.dat
	$(VBUILD)/npu_sim_cov --variant $(VARIANT) --oneshot-tests $(ONESHOT_BIG) --seed 4 --coverage $(VBUILD)/cov_big.dat --result-json $(VBUILD)/cov_big.json
	$(VBUILD)/npu_sim_cov --variant $(VARIANT) --oneshot-tests $(ONESHOT) --seed 2 --coverage $(VBUILD)/cov_oneshot.dat --result-json $(VBUILD)/cov_oneshot.json
	$(VBUILD)/npu_sim_cov --variant $(VARIANT) --prog $(PROG) --prog2 $(PROG2) --prog3 $(PROG3) $(P4ARG) $(if $(MBV2),--mbv2 $(MBV2) --mbv2-max 3 --mbv2-readback 1,) $(if $(MBV3),--mbv3 $(MBV3) --mbv3-max 2 --mbv3-readback 1,) --seed 3 --readback 2 --max-images 30 --coverage $(VBUILD)/cov_prog.dat --result-json $(VBUILD)/cov_prog.json
	mkdir -p $(COVDIR)
	verilator_coverage --write $(COVDIR)/merged.dat $(VBUILD)/cov_*.dat
	rm -rf $(COVDIR)/annotated
	verilator_coverage --annotate $(COVDIR)/annotated --annotate-all --annotate-min 1 $(COVDIR)/merged.dat | tee $(COVDIR)/summary.txt
	$(PY) $(RTL_ROOT)/tb/verilator/cov_summary.py $(COVDIR)/annotated | tee -a $(COVDIR)/summary.txt

synth:
	mkdir -p $(RTL_ROOT)/reports
	cd $(RTL_ROOT) && yosys -l reports/synth_ecp5$(VSUF).log -p 'read_verilog -sv $(YDEF) $(RTL_SRCS); synth_ecp5 -top npu_top; check -assert; stat' > /dev/null
	$(PY) $(RTL_ROOT)/tb/verilator/synth_summary.py $(RTL_ROOT)/reports/synth_ecp5$(VSUF).log | tee $(RTL_ROOT)/reports/synth_util$(VSUF).txt

synth-pnr-wrapper:
	cd $(RTL_ROOT) && yosys -l reports/synth_pnr_wrapper$(VSUF).log -p 'read_verilog -sv $(YDEF) $(RTL_SRCS) rtl/pnr_wrapper.sv; synth_ecp5 -top pnr_wrapper -json build/pnr_wrapper$(VSUF).json; check -assert; stat' > /dev/null
	$(PY) $(RTL_ROOT)/tb/verilator/synth_summary.py $(RTL_ROOT)/reports/synth_pnr_wrapper$(VSUF).log

rtl-all: lint unit sim-oneshot sim-prog synth
