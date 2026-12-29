# h264-intra-rtl -- one command to rebuild every result from a clean tree.
#   make all      lint + unit tests + golden/FFmpeg gate + RTL system gate + P&R + reports
#   make quick    fast subset (minutes)
#   make dist     ../h264-intra-rtl.zip (sources only)
PY      ?= python3
FREQ    ?= 50
SEEDS   ?= 1 2 3
RTL     := $(wildcard rtl/*.sv)

# FFmpeg-derived CAVLC tables are generated, not committed (see THIRD_PARTY_NOTICES.md)
CAVLC_GEN := golden/cavlc_tables.py rtl/h264_cavlc_tables.svh

.PHONY: tables all quick lint unit unit-cavlc unit-tq unit-frontend unit-dbk unit-i4 unit-me unit-cabac golden-gate golden-gate-quick golden-i4 golden-crop golden-p golden-cabac golden-slices formal rc-report \
        system system-quick synth perf rd rd-cabac demo summary dist

all: tables lint unit golden-gate golden-i4 golden-crop golden-p golden-cabac golden-slices formal system synth perf rd rd-cabac rc-report demo summary
	@echo "==== make all: PASS ===="

quick: tables lint unit golden-gate-quick system-quick
	@echo "==== make quick: PASS ===="

# ---------------------------------------------------------------- generated CAVLC tables
# downloads FFmpeg's h264_cavlc.c at a pinned commit (SHA-256 checked) once; offline: FFMPEG_H264_CAVLC_C=<file>
tables:
	PY=$(PY) bash tools/fetch_cavlc_tables.sh
lint unit-cavlc unit-tq unit-frontend unit-dbk unit-i4 unit-me unit-cabac golden-gate golden-gate-quick golden-i4 golden-crop \
golden-p golden-cabac golden-slices formal rc-report system system-quick synth perf rd rd-cabac demo: tables

# ---------------------------------------------------------------- static checks
lint:
	verilator --lint-only -Wall -Irtl $(RTL) --top-module h264_enc_top
	yosys -q -p "read_verilog -sv -Irtl $(RTL); hierarchy -check -top h264_enc_top; proc; check -assert"
	@echo "lint: verilator -Wall clean, yosys check clean"

# ---------------------------------------------------------------- unit tests (cocotb + Icarus)
unit: unit-cavlc unit-tq unit-frontend unit-dbk unit-i4 unit-me unit-cabac
unit-cavlc:
	$(MAKE) -C tb/unit/cavlc
unit-tq:
	$(MAKE) -C tb/unit/tq
unit-frontend:
	$(MAKE) -C tb/unit/frontend
unit-dbk:
	$(MAKE) -C tb/unit/dbk
unit-i4:
	$(MAKE) -C tb/unit/i4
unit-me:
	$(MAKE) -C tb/unit/me
unit-cabac:
	$(MAKE) -C tb/unit/cabac

# ---------------------------------------------------------------- golden vs FFmpeg oracle
golden-gate:
	$(PY) scripts/gate_golden_oracle.py
golden-gate-quick:
	$(PY) scripts/gate_golden_oracle.py --quick
# Intra4x4 golden vs FFmpeg: all 9 modes, all 48 coded_block_pattern values, mixed I4/I16 pictures
golden-i4:
	$(PY) tb/golden/test_i4_coverage.py > reports/gate_golden_i4.txt; rc=$$?; cat reports/gate_golden_i4.txt; exit $$rc
# P pictures (Stretch 6, golden): IDR + P sequences vs FFmpeg
golden-p:
	$(PY) tb/golden/test_pframes.py > reports/gate_golden_p.txt; rc=$$?; cat reports/gate_golden_p.txt; exit $$rc
# v2.0 CABAC: G2 tables vs PyAV's libavcodec/libx264/libx265, cycle model vs bit-serial encoder, G1 + G3
golden-cabac:
	$(PY) tb/golden/test_cabac_tables.py
	$(PY) tb/golden/test_cabac_hw_model.py
	$(PY) tb/golden/test_cabac.py
# v2.1 multi-slice (N MB rows per slice), CAVLC + CABAC, I + P, vs FFmpeg
golden-slices:
	$(PY) tb/golden/test_slices.py
# formal (Stretch 5): Yosys sat BMC / k-induction + planted mutants
formal:
	$(PY) scripts/formal.py
rc-report:
	$(PY) scripts/rc_report.py
# frame cropping golden vs FFmpeg: 1x1 ... 641x479
golden-crop:
	$(PY) tb/golden/test_crop.py > reports/gate_golden_crop.txt; rc=$$?; cat reports/gate_golden_crop.txt; exit $$rc

# ---------------------------------------------------------------- RTL (Verilator) vs golden vs FFmpeg
system:
	$(PY) tb/verilator/run_system.py
system-quick:
	$(PY) tb/verilator/run_system.py --quick --out reports/gate_rtl_system_quick.json

# ---------------------------------------------------------------- ECP5 synthesis / P&R (timing must pass)
# yosys once, then one nextpnr per seed in parallel; every seed must meet timing
synth:
	bash scripts/synth_ecp5.sh --yosys-only
	@pids=""; for s in $(SEEDS); do bash scripts/synth_ecp5.sh $(FREQ) $$s & pids="$$pids $$!"; done; \
	 rc=0; for p in $$pids; do wait $$p || rc=1; done; exit $$rc
	$(PY) scripts/synth_report.py --freq $(FREQ) --seeds "$(SEEDS)"

perf:
	$(PY) scripts/perf_cycles.py

# ---------------------------------------------------------------- quality / figures
rd:
	$(PY) scripts/rd_compare.py
rd-cabac:
	$(PY) scripts/rd_cabac.py
demo:
	$(PY) scripts/make_demo.py

summary:
	$(PY) scripts/summarize.py

# ---------------------------------------------------------------- packaging
dist:
	$(PY) scripts/make_dist.py
