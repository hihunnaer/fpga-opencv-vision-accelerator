# ae_fbuf + ae_tracer verification. Run from the repository root:
#   make -f tb/tracer/tracer.mk tracer-test      (vectors + Verilator, TR_SEEDS seeds)
#   make -f tb/tracer/tracer.mk tracer-formal    (SymbiYosys proofs + mutants that must FAIL)
#   make -f tb/tracer/tracer.mk tracer-lint tracer-synth tracer-pnr
# Every recipe exits non-zero on a mismatch / non-PASS proof.
TR_BUILD     ?= build/tracer
TR_SEEDS        ?= 1 2 3 4 5 6
TR_MAXC      ?= 2000
VERILATOR    ?= verilator
PYTHON       ?= python3
YOSYS        ?= yosys
SBY          ?= sby

TR_RTL   := rtl/ae_fbuf.v rtl/ae_tracer.v
TR_TOP   := tb/tracer/tb_tracer_top.v
TR_BIN   := $(TR_BUILD)/obj/Vtb_tracer_top

.PHONY: tracer-test tracer-vectors tracer-build tracer-lint tracer-formal tracer-synth tracer-pnr

tracer-vectors: $(TR_BUILD)/images.bin

$(TR_BUILD)/images.bin $(TR_BUILD)/expect.bin: tb/tracer/gen_tracer_vectors.py golden/aexact/contours.py
	mkdir -p $(TR_BUILD)
	$(PYTHON) tb/tracer/gen_tracer_vectors.py --out $(TR_BUILD) --max-contours $(TR_MAXC)

tracer-build: $(TR_BIN)

$(TR_BIN): $(TR_RTL) $(TR_TOP) tb/tracer/tb_tracer.cpp
	mkdir -p $(TR_BUILD)/obj
	$(VERILATOR) --cc --exe --build -O2 -j 4 -Wall -Wno-fatal --top-module tb_tracer_top \
	    -GMAX_CONTOURS=$(TR_MAXC) -Mdir $(TR_BUILD)/obj -o Vtb_tracer_top \
	    $(TR_RTL) $(TR_TOP) $(abspath tb/tracer/tb_tracer.cpp) > $(TR_BUILD)/verilator_build.log

tracer-test: $(TR_BIN) $(TR_BUILD)/images.bin
	@set -e; for s in $(TR_SEEDS); do \
	    rc=0; $(TR_BIN) $$s $(TR_BUILD)/images.bin $(TR_BUILD)/expect.bin > $(TR_BUILD)/run_seed$$s.log 2>&1 || rc=$$?; \
	    cat $(TR_BUILD)/run_seed$$s.log; \
	    if [ $$rc -ne 0 ]; then echo "tracer-test: seed $$s FAILED (rc=$$rc)"; exit 1; fi; \
	done

tracer-lint:
	$(VERILATOR) --lint-only -Wall $(TR_RTL) $(TR_TOP) --top-module tb_tracer_top

tracer-formal:
	mkdir -p $(TR_BUILD)/formal
	cd formal && $(SBY) -f -d $(abspath $(TR_BUILD))/formal/fbuf fbuf.sby > /dev/null || true
	cd formal && $(SBY) -f -d $(abspath $(TR_BUILD))/formal/tracer tracer.sby > /dev/null || true
	@for t in fbuf tracer; do \
	    st=$$(cat $(TR_BUILD)/formal/$$t/status 2>/dev/null | cut -d' ' -f1); \
	    echo "tracer-formal: $$t: $${st:-NO STATUS}"; [ "$$st" = PASS ] || exit 1; \
	done
	SBY=$(SBY) bash tb/tracer/formal_mutants.sh $(TR_BUILD)/formal_mut

tracer-synth:
	mkdir -p $(TR_BUILD)
	$(YOSYS) -q -l $(TR_BUILD)/synth.log -p "read_verilog $(TR_RTL) $(TR_TOP); \
	    synth_ecp5 -top tb_tracer_top; stat" > /dev/null
	grep -A40 "=== design hierarchy ===\|Number of cells" $(TR_BUILD)/synth.log | tail -40

# Standalone timing of ae_fbuf + 3 x ae_tracer (320x240, MAX_CONTOURS=65535) on ECP5-85F.
TR_PNR_FREQ ?= 80
tracer-pnr:
	mkdir -p $(TR_BUILD)/pnr
	$(YOSYS) -q -l $(TR_BUILD)/pnr/yosys.log -p "read_verilog $(TR_RTL) $(TR_TOP) tb/tracer/pnr_tracer_top.v; \
	    synth_ecp5 -top pnr_tracer_top -json $(TR_BUILD)/pnr/top.json" > /dev/null
	nextpnr-ecp5 --85k --package CABGA381 --freq $(TR_PNR_FREQ) --timing-allow-fail \
	    --json $(TR_BUILD)/pnr/top.json --log $(TR_BUILD)/pnr/pnr.log > /dev/null 2>&1
	@grep "Max frequency" $(TR_BUILD)/pnr/pnr.log | tail -1
	@grep -E "LUT4|TRELLIS_FF|DP16KD" $(TR_BUILD)/pnr/yosys.log | tail -3
