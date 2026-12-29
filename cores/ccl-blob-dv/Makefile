# ccl-blob-dv: one command from a clean checkout to every report.
#   make setup     # python venv + SymbiYosys (apt tools: see README "Toolchain")
#   make all       # gates -> lint -> directed -> exhaustive -> volume -> coverage -> pyuvm -> formal
#                  #   -> mutation -> PPA -> pcb_aoi -> label-recycling variant (rc_*: gates, lint, exhaustive,
#                  #   volume, coverage, formal, mutation) -> iCE40 VGA demo -> v2.0 LiDAR range-image
#                  #   front end (v2_*) -> 2 px/clk run-length variant (rle_*) -> figures -> summary
#   make v2        # only the v2.0 LiDAR range-image pipeline (docs/spec_v2.md)
#   make rle       # only the 2 px/clk run-length variant (docs/spec_rle.md)
#   make rc        # only the label-recycling variant + iCE40 demo (docs/spec_rc.md)
#   make quick     # gates + lint + directed + exhaustive 4x4/5x4 + quick volume + PPA synth (~10 min)
# Knobs: EXH_BIG=5x5|6x4|none (default 5x5), SKIP_PNR=1, SKIP_MUT=1, SKIP_FORMAL=1, SKIP_PYUVM=1
SHELL   := /bin/bash
.SHELLFLAGS := -o pipefail -c
ROOT    := $(abspath .)
VENV    := . $(ROOT)/.venv/bin/activate &&
EXH_BIG ?= 5x5
RTL_ALL := $(filter-out rtl/pnr_wrapper.sv,$(wildcard rtl/*.sv))

.PHONY: all run_stamp quick setup data gates lint directed vl_builds exhaustive volume codecov pyuvm formal mutation \
        ppa pcb_aoi figures summary clean dist rc rc_gates rc_builds rc_lint rc_exhaustive rc_volume rc_codecov \
        rc_formal rc_mutation ice40

all: run_stamp setup gates lint directed exhaustive volume codecov pyuvm formal mutation ppa pcb_aoi \
     rc_gates rc_lint rc_exhaustive rc_volume rc_codecov rc_formal rc_mutation ice40 v2 rle figures
	$(MAKE) summary FRESH_SINCE=build/run_start.stamp

# summarize.py --fresh-since marks any report older than this stamp as STALE (FAIL), so a report
# shipped in the zip can never stand in for a step that silently failed in this run.
run_stamp:
	mkdir -p build && touch build/run_start.stamp

quick: setup gates lint directed
	$(MAKE) exhaustive EXH_BIG=none
	$(VENV) python scripts/volume.py --quick
	SKIP_PNR=1 $(MAKE) ppa

setup: .venv/.ok tools/sby/bin/sby
.venv/.ok:
	python3 -m venv .venv && $(VENV) pip install -q --upgrade pip && \
	  pip install -q cocotb==2.1.0 pyuvm==5.0.0 cocotb-coverage==2.0 cocotb-test numpy \
	    opencv-python-headless==5.1.0.95 scikit-image matplotlib imageio yowasp-yosys==0.71.0.0.post1285 && touch $@
tools/sby/bin/sby:
	@mkdir -p tools/src
	[ -d tools/src/sby ] || git clone -q --depth 1 -b yosys-0.33 https://github.com/YosysHQ/sby tools/src/sby
	$(MAKE) -C tools/src/sby install PREFIX=$(ROOT)/tools/sby >/dev/null

# ---------------------------------------------------------------- pre-RTL gates (model, BFS, morph vs OpenCV)
data gates:
	@mkdir -p reports
	scripts/versions.sh >/dev/null
	$(VENV) python golden/gate_model.py
	$(MAKE) -C tb/verilator bfs_gate >/dev/null
	$(VENV) python scripts/gate_bfs.py

# ---------------------------------------------------------------- lint (verilator -Wall, both parameter sets)
lint:
	verilator --lint-only -Wall --top-module pnr_wrapper rtl/*.sv
	verilator --lint-only -Wall --top-module ccl_top -GMAX_W=64 -GMAX_LABELS=256 $(RTL_ALL)
	verilator --lint-only -Wall --top-module cca_core -GMAX_W=6 -GMAX_LABELS=16 rtl/sdp_ram.sv rtl/eof_scanner.sv rtl/cca_core.sv
	@echo "lint clean" | tee reports/lint.txt

# ---------------------------------------------------------------- directed: cocotb front end + core unit vs model
directed:
	$(VENV) $(MAKE) -C tb/cocotb all 2>&1 | tee build_cocotb.log | grep -E "TESTS=|FAIL" ; ! grep -q "FAIL=[1-9]" build_cocotb.log
	rm -rf build/core_256_64 build/core_4096_64 build/core_16_64
	$(VENV) python tb/core/run_core.py 400 1 256 | tee reports/core_unit.txt
	$(VENV) python tb/core/run_core.py 400 2 4096 | tee -a reports/core_unit.txt
	$(VENV) python tb/core/run_core.py 400 3 16 | tee -a reports/core_unit.txt
	@rm -f build_cocotb.log

# ---------------------------------------------------------------- Verilator builds (SVA compiled in, --assert)
vl_builds:
	$(MAKE) -C tb/verilator custom MDIR=build/vl_product_sva HMAX_LABELS=4096 HMAX_W=1024 ASSERT=1 >/dev/null
	$(MAKE) -C tb/verilator custom MDIR=build/vl_cov_sva HMAX_LABELS=256 HMAX_W=1024 ASSERT=1 >/dev/null

exhaustive: vl_builds
	rm -f reports/exhaustive.json
	$(VENV) python scripts/exhaustive.py 3 3 --build build/vl_product_sva
	$(VENV) python scripts/exhaustive.py 4 4 --build build/vl_product_sva
	$(VENV) python scripts/exhaustive.py 4 4 --build build/vl_cov_sva --gap 0.3 --bp 0.3 --report build/exh_handshake
	$(VENV) python scripts/exhaustive.py 5 4 --build build/vl_product_sva
	$(VENV) python scripts/exhaustive.py 1 20 --build build/vl_product_sva
	$(VENV) python scripts/exhaustive.py 20 1 --build build/vl_product_sva
	$(VENV) python scripts/exhaustive.py 7 3 --build build/vl_product_sva
	$(VENV) python scripts/exhaustive.py 8 3 --build build/vl_product_sva
	@if [ "$(EXH_BIG)" = "5x5" ]; then $(VENV) python scripts/exhaustive.py 5 5 --build build/vl_product_sva; fi
	@if [ "$(EXH_BIG)" = "5x5" ] || [ "$(EXH_BIG)" = "6x4" ]; then $(VENV) python scripts/exhaustive.py 6 4 --build build/vl_product_sva; fi

volume: vl_builds
	$(VENV) python scripts/volume.py
	build/vl_cov_sva/harness --random 3000 --seed 11 --gap 0.3 --bp 0.5 --malformed 0.2 --maxw 64 --maxh 64 --quiet | tee reports/random_cov_build.txt
	build/vl_cov_sva/harness --random 2000 --seed 12 --stream --gap 0.2 --bp 0.3 --quiet | tee -a reports/random_cov_build.txt

codecov:
	scripts/code_coverage_run.sh

pyuvm:
	@if [ -z "$(SKIP_PYUVM)" ]; then SEEDS="1 2" tb/pyuvm/run_all.sh; fi

formal: setup
	@if [ -z "$(SKIP_FORMAL)" ]; then formal/run_formal.sh; fi

mutation: vl_builds
	@if [ -z "$(SKIP_MUT)" ]; then $(VENV) python mutation/run_mutants.py --all; fi

ppa:
	@if [ -n "$(SKIP_PNR)" ]; then $(VENV) SEEDS="1" scripts/ppa.sh || true; else $(VENV) scripts/ppa.sh; fi

# Stretch: PCB AOI back end demo, 100 synthetic 640x480 boards, 7 defect types; RTL boxes == cv2 flow
pcb_aoi: vl_builds
	$(VENV) python apps/pcb_aoi/pcb_aoi.py

# ---------------------------------------------------------------- label-recycling variant (docs/spec_rc.md)
# rc_gates: live-label bound proof + model == OpenCV; rc_builds: Verilator builds with tb/sva/ccl_sva_rc.sv
#   vl_rc_sva: product params (MAX_W=1024, MAX_LABELS=1024); vl_rc_t4/_t8: LABEL_CAP exactly the bound of the
#   exhaustive frame width (3 for W=4, 4 for W=5/6); vl_rc_u4: deliberately undersized (overflow reachable)
RC_VL := $(MAKE) -C tb/verilator rc ASSERT=1
rc_gates:
	@mkdir -p reports
	$(VENV) python scripts/live_bound_proof.py
	$(VENV) python golden/gate_model_rc.py

rc_builds:
	$(RC_VL) MDIR=build/vl_rc_sva HMAX_LABELS=1024 HMAX_W=1024 >/dev/null
	$(RC_VL) MDIR=build/vl_rc_t4 HMAX_LABELS=4 HMAX_W=8 HCAP=3 >/dev/null
	$(RC_VL) MDIR=build/vl_rc_t8 HMAX_LABELS=8 HMAX_W=8 HCAP=4 >/dev/null
	$(RC_VL) MDIR=build/vl_rc_u4 HMAX_LABELS=4 HMAX_W=8 HCAP=2 >/dev/null

RC_EXH := $(VENV) python scripts/exhaustive.py --report reports/exhaustive_rc
rc_exhaustive: rc_builds
	rm -f reports/exhaustive_rc.json
	$(RC_EXH) 3 3 --build build/vl_rc_sva
	$(RC_EXH) 4 4 --build build/vl_rc_sva
	$(RC_EXH) 4 4 --build build/vl_rc_sva --gap 0.3 --bp 0.3 --key "4x4 gap0.3 bp0.3"
	$(RC_EXH) 5 4 --build build/vl_rc_sva
	$(RC_EXH) 1 20 --build build/vl_rc_sva
	$(RC_EXH) 20 1 --build build/vl_rc_sva
	$(RC_EXH) 4 4 --build build/vl_rc_t4 --key "4x4 cap3"
	$(RC_EXH) 5 4 --build build/vl_rc_t8 --key "5x4 cap4"
	$(RC_EXH) 4 4 --build build/vl_rc_u4 --key "4x4 cap2 undersized"
	@if [ "$(EXH_BIG)" = "5x5" ]; then $(RC_EXH) 5 5 --build build/vl_rc_sva; fi
	@if [ "$(EXH_BIG)" = "5x5" ] || [ "$(EXH_BIG)" = "6x4" ]; then $(RC_EXH) 6 4 --build build/vl_rc_t8 --key "6x4 cap4"; fi

rc_volume: rc_builds
	$(VENV) python scripts/volume_rc.py
	build/vl_rc_sva/harness --random 3000 --seed 21 --gap 0.3 --bp 0.5 --malformed 0.2 --maxw 64 --maxh 64 --quiet | tee reports/random_rc.txt
	build/vl_rc_sva/harness --random 2000 --seed 22 --stream --gap 0.2 --bp 0.3 --quiet | tee -a reports/random_rc.txt
	build/vl_rc_u4/harness --random 3000 --seed 23 --gap 0.2 --bp 0.3 --malformed 0.1 --maxw 8 --maxh 8 --quiet | tee -a reports/random_rc.txt

RC_TOP_RTL := rtl/sdp_ram.sv rtl/axis_skid.sv rtl/frame_guard.sv rtl/morph_open3.sv rtl/record_fifo.sv \
              rtl/axil_regs_rc.sv rtl/cca_core_rc.sv rtl/ccl_top_rc.sv
ICE40_RTL  := rtl/sdp_ram.sv rtl/fwft_fifo.sv rtl/cca_core_rc.sv rtl/vga_pattern.sv rtl/vga_overlay.sv \
              rtl/spram_pair.sv rtl/spram16k.sv rtl/ice40_vga_core.sv rtl/ice40_vga_top.sv
rc_lint:
	verilator --lint-only -Wall --top-module ccl_top_rc $(RC_TOP_RTL)
	verilator --lint-only -Wall --top-module cca_core_rc -GMAX_W=4 -GMAX_LABELS=4 -GLABEL_CAP=3 rtl/sdp_ram.sv rtl/cca_core_rc.sv
	verilator --lint-only -Wall --top-module cca_core_rc -GMAX_W=640 -GMAX_LABELS=512 rtl/sdp_ram.sv rtl/cca_core_rc.sv
	verilator --lint-only -Wall --top-module ice40_vga_top $(ICE40_RTL)
	@mkdir -p build/rc_latch
	yosys -q -l build/rc_latch/synth.log -p "read_verilog -sv $(RC_TOP_RTL); synth -top ccl_top_rc" >/dev/null
	@n=$$(grep -c "Latch inferred" build/rc_latch/synth.log || true); echo "lint clean (ccl_top_rc, cca_core_rc 4/4/3 and 640/512, ice40_vga_top); latches ccl_top_rc: $$n" | tee reports/lint_rc.txt; [ "$$n" = "0" ]

rc_codecov: rc_volume
	scripts/code_coverage_rc_run.sh

rc_formal: setup
	@if [ -z "$(SKIP_FORMAL)" ]; then formal/rc/run_formal_rc.sh -j 2; fi

rc_mutation:
	@if [ -z "$(SKIP_MUT)" ]; then $(VENV) python mutation/run_mutants_rc.py --jobs 2; fi

# iCE40 UP5K VGA60 demo: Verilator simulation (records == model, overlay == boxes, real-time measurements,
# docs/img/ice40_vga_frame.png) and yosys/nextpnr-ice40/icepack/icetime on 5 seeds (apt: nextpnr-ice40 fpga-icestorm)
ice40:
	$(VENV) python scripts/ice40_sim.py
	$(VENV) scripts/ice40_build.sh

rc: rc_gates rc_lint rc_exhaustive rc_volume rc_codecov rc_formal rc_mutation ice40

# ---------------------------------------------------------------- v2.0 LiDAR range-image front end (docs/spec_v2.md)
# v2_lint: verilator -Wall (product top + core at the formal size); v2_build: rimg_top with SVA + coverage;
# v2_regress: 115 frames vs model + independent BFS + invariants (incl. resets with frames in flight and register
# writes in flight); v2_core_exh: every contract-valid small link frame (partition vs BFS);
# v2_quality: RTL output vs simulator ground truth; v2_demo: figures; v2_coverage: line / toggle / SVA covers;
# v2_formal: SymbiYosys BMC + covers of cca_link_core (~3 h at -j2, longer than the rest of make v2);
# v2_mutation: 142 mutants; v2_ppa: ECP5 5 seeds at 75 MHz + xc7z020 estimate.
V2_RTL := rtl/sdp_ram.sv rtl/axis_skid.sv rtl/v2/rom_32x1024/rimg_ring_rom.sv rtl/v2/rom_32x1024/rimg_az_rom.sv \
          rtl/v2/rom_32x1024/rimg_aup_rom.sv \
          rtl/v2/rimg_fe.sv rtl/v2/cca_link_core.sv rtl/v2/rimg_regs.sv rtl/v2/rimg_top.sv
V2_JOBS ?= 2
.PHONY: v2 v2_lint v2_build v2_regress v2_core_exh v2_quality v2_demo v2_coverage v2_formal v2_mutation v2_ppa
v2: v2_lint v2_regress v2_core_exh v2_quality v2_demo v2_coverage v2_formal v2_mutation v2_ppa

v2_lint:
	@mkdir -p reports/v2
	verilator --lint-only -Wall --top-module rimg_top $(V2_RTL)
	verilator --lint-only -Wall --top-module cca_link_core -GRINGS=3 -GCOLS=2 -GMAX_LABELS=4 rtl/sdp_ram.sv rtl/v2/cca_link_core.sv
	@{ echo "lint clean (verilator -Wall: rimg_top 32x1024 ML1024, cca_link_core 3x2 ML4); sha256 of the linted files:"; \
	  sha256sum $(V2_RTL); } > reports/v2/lint.txt
	@head -1 reports/v2/lint.txt

v2_build:
	$(MAKE) -C tb/v2 build MDIR=build/vl_rimg_sva ASSERT=1 COVERAGE=1

v2_regress: v2_build
	$(VENV) python scripts/v2_regress.py > build/v2_regress.log || (tail -30 build/v2_regress.log; exit 1)
	@sed -n 3p reports/v2/regress.md

v2_core_exh:
	@mkdir -p build
	$(VENV) python scripts/v2_core_exhaustive.py > build/v2_core_exh.log || (tail -30 build/v2_core_exh.log; exit 1)
	@tail -1 reports/v2/core_exhaustive.md

v2_quality: v2_build
	$(VENV) python scripts/v2_quality.py > build/v2_quality.log || (tail -30 build/v2_quality.log; exit 1)
	@sed -n 3p reports/v2/quality.md

v2_demo: v2_build
	$(VENV) python scripts/v2_demo.py > build/v2_demo.log || (tail -30 build/v2_demo.log; exit 1)

v2_coverage: v2_regress v2_quality v2_demo
	$(VENV) python scripts/v2_coverage.py

v2_formal: setup
	@if [ -z "$(SKIP_FORMAL)" ]; then formal/v2/run_formal_v2.sh -j $(V2_JOBS); fi

v2_mutation:
	@if [ -z "$(SKIP_MUT)" ]; then $(VENV) python mutation/run_mutants_v2.py --jobs $(V2_JOBS); fi

v2_ppa:
	@if [ -n "$(SKIP_PNR)" ]; then $(VENV) SEEDS="1" scripts/v2_ppa.sh || true; else $(VENV) JOBS=$(V2_JOBS) scripts/v2_ppa.sh; fi

# ---------------------------------------------------------------- v2.1: 2 px/clk run-length variant (docs/spec_rle.md)
# rle_gates: model == OpenCV (400 images) + emission order == v1 model; rle_builds: rle_top + tb/sva/rle_sva.sv
#   vl_rle_sva: product (MAX_W=1024, MAX_LABELS=4096, run FIFO 512); vl_rle_t8: MAX_W=8, MAX_LABELS=8, run FIFO 4
#   (FIFO-full stalls frequent); vl_rle_u4: MAX_W=8, MAX_LABELS=4, run FIFO 2 (undersized: overflow reachable)
# rle_volume: v1 volume set (no morphology) + odd widths + run-capacity frames vs OpenCV and the model, random
#   TVALID/TREADY; then every frame back to back vs the pipeline cycle model (stall statistics)
RLE_RTL := rtl/sdp_ram.sv rtl/axis_skid.sv rtl/record_fifo.sv rtl/fwft_fifo.sv rtl/eof_scanner.sv rtl/axil_regs.sv \
           rtl/rle/rle_guard.sv rtl/rle/rle_runs.sv rtl/rle/cca_rle_core.sv rtl/rle/rle_top.sv
RLE_VL  := $(MAKE) -C tb/verilator rle ASSERT=1
RLE_EXH := $(VENV) python scripts/exhaustive.py --report reports/rle/exhaustive
.PHONY: rle rle_gates rle_lint rle_builds rle_exhaustive rle_volume rle_reset rle_codecov rle_formal rle_mutation rle_ppa
rle: rle_gates rle_lint rle_exhaustive rle_volume rle_reset rle_codecov rle_formal rle_mutation rle_ppa

rle_gates:
	@mkdir -p reports/rle
	$(VENV) python scripts/rle_gate.py

rle_lint:
	@mkdir -p reports/rle build/rle_latch
	verilator --lint-only -Wall --top-module rle_top $(RLE_RTL)
	verilator --lint-only -Wall --top-module rle_top -GMAX_W=4 -GMAX_LABELS=8 -GRUN_AW=1 $(RLE_RTL)
	yosys -q -l build/rle_latch/synth.log -p "read_verilog -sv $(RLE_RTL); chparam -set MAX_W 8 -set MAX_LABELS 8 -set RUN_AW 2 rle_top; synth -top rle_top" >/dev/null
	@n=$$(grep -c "Latch inferred" build/rle_latch/synth.log || true); [ "$$n" = "0" ] || { echo "latches: $$n"; exit 1; }
	@{ echo "lint clean (verilator -Wall: rle_top 1024/4096/512 and 4/8/2; yosys synth 8/8/4: 0 latches); sha256 of the linted files:"; \
	  sha256sum $(RLE_RTL); } > reports/rle/lint.txt
	@head -1 reports/rle/lint.txt

rle_builds:
	$(RLE_VL) MDIR=build/vl_rle_sva HMAX_LABELS=4096 HMAX_W=1024 RUN_AW=9 >/dev/null
	$(RLE_VL) MDIR=build/vl_rle_t8 HMAX_LABELS=8 HMAX_W=8 RUN_AW=2 >/dev/null
	$(RLE_VL) MDIR=build/vl_rle_u4 HMAX_LABELS=4 HMAX_W=8 RUN_AW=1 >/dev/null

rle_exhaustive: rle_builds
	@mkdir -p reports/rle
	echo '{}' > reports/rle/exhaustive.json
	$(RLE_EXH) 3 3 --build build/vl_rle_sva
	$(RLE_EXH) 4 4 --build build/vl_rle_sva
	$(RLE_EXH) 4 4 --build build/vl_rle_sva --gap 0.3 --bp 0.3 --key "4x4 gap0.3 bp0.3"
	$(RLE_EXH) 5 4 --build build/vl_rle_sva
	$(RLE_EXH) 6 4 --build build/vl_rle_sva
	$(RLE_EXH) 3 5 --build build/vl_rle_sva
	$(RLE_EXH) 7 3 --build build/vl_rle_sva
	$(RLE_EXH) 8 3 --build build/vl_rle_sva
	$(RLE_EXH) 1 20 --build build/vl_rle_sva
	$(RLE_EXH) 20 1 --build build/vl_rle_sva
	$(RLE_EXH) 4 4 --build build/vl_rle_t8 --gap 0.2 --bp 0.5 --key "4x4 fifo4 gap0.2 bp0.5"
	$(RLE_EXH) 5 4 --build build/vl_rle_t8 --key "5x4 fifo4"
	$(RLE_EXH) 6 4 --build build/vl_rle_t8 --gap 0.1 --bp 0.3 --key "6x4 fifo4 gap0.1 bp0.3"
	$(RLE_EXH) 4 4 --build build/vl_rle_u4 --key "4x4 ML4 undersized"
	@if [ "$(EXH_BIG)" = "5x5" ]; then $(RLE_EXH) 5 5 --build build/vl_rle_sva; fi

rle_volume: rle_builds
	$(VENV) python scripts/rle_volume.py

# synchronous reset with a frame in flight (random point between the first beat and the end of the scan), then
# the following frames vs BFS; register reset values after each reset (harness_rle --rst)
rle_reset: rle_builds
	@mkdir -p reports/rle
	build/vl_rle_sva/harness --random 3000 --rst 0.3 --seed 61 --gap 0.2 --bp 0.3 --malformed 0.05 --maxw 64 --maxh 64 --quiet | tee reports/rle/reset.txt
	build/vl_rle_sva/harness --random 2000 --rst 0.3 --stream --seed 62 --gap 0.1 --bp 0.3 --maxw 64 --maxh 32 --quiet | tee -a reports/rle/reset.txt
	build/vl_rle_u4/harness --random 5000 --rst 0.3 --seed 63 --gap 0.2 --bp 0.3 --maxw 8 --maxh 8 --quiet | tee -a reports/rle/reset.txt

rle_codecov: rle_volume
	scripts/rle_coverage.sh

rle_formal: setup
	@if [ -z "$(SKIP_FORMAL)" ]; then formal/rle/run_formal_rle.sh -j $(V2_JOBS); fi

rle_mutation:
	@if [ -z "$(SKIP_MUT)" ]; then $(VENV) python mutation/run_mutants_rle.py --jobs 3; fi

rle_ppa:
	@if [ -n "$(SKIP_PNR)" ]; then $(VENV) SEEDS="1" scripts/rle_ppa.sh || true; else $(VENV) JOBS=$(V2_JOBS) scripts/rle_ppa.sh; fi

figures:
	$(VENV) python scripts/render_uf_gif.py
	$(VENV) python scripts/render_overlays.py

summary:
	$(VENV) python scripts/summarize.py $(if $(FRESH_SINCE),--fresh-since $(FRESH_SINCE))

dist:
	scripts/make_dist.sh

clean:
	rm -rf build sim_build tb/cocotb/sim_build tb/pyuvm/sim_build formal/work
