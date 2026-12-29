# streamdet top-level flow. Run from the repository root.
#
#   make fetch-mnist    one-time download of the MNIST digits (npm mnist@1.1.0; not committed)
#   make all FAST=1     data -> (committed model) -> onnx gate -> eval -> gen -> unit tests ->
#                       system regression -> RTL demo GIF (+ synthesis/P&R of both F in parallel) -> reports
#   make all            same, but trains + exports the model first (~15-20 min extra)
#   make gen F=4        regenerate rtl/generated/F4 from model/streamdet_int.npz
#   make test-requant  SAT and pre/post-synthesis head-lane checks (no data, no Python)
#   make test-sys       Verilator full-system regression (reports/regression.md)
#   make test-py        Python unit tests (packet format v1/v2, python/tests)
#   make syn            yosys + nextpnr for F=16 and F=4 in parallel (reports/resources.md)
#   make demo           RTL (Verilator, F=4) on the 64-frame video -> docs/img/demo_rtl.gif + figures (~20 s)
#   make dist           ../streamdet.zip (no build/, .git, caches, venvs)
#   make sweep          folding sweep F=2/8: gen + quick verification + P&R (one at a time) -> reports/sweep.*
#   make nano           iCE40 UP5K nano variant: gen + bit-exact regression + iCE40 P&R (docs/nano.md)
#   make shapes         320x240 shapes top: gen + bit-exact regression + ECP5 P&R + demo (docs/shapes.md)
#   make pcb            PCB defect inspection (ref + test, 2 ch): gen + regression + ECP5 P&R + demo (docs/pcb.md)
#   make test-variants  v2.3: unit level of F4_320 / F4_pcb / nano (part of all); formal-variants, mutate-variants
#
# Variables: FAST=1 (skip training/export), FS="16 4" (folding factors), J=4 (parallel jobs).

SHELL   := /bin/bash
PY      := PYTHONPATH=python python3
FAST    ?= 0
FS      ?= 16 4
F       ?=
J       ?= 4
MODEL   := model/streamdet_int.npz
GEN_FS  := $(if $(F),$(F),$(FS))
MNIST_NPZ := third_party/mnist/mnist_npm_1.1.0.npz
DIST    ?= ../streamdet.zip

.PHONY: all data train export onnx eval gen test-unit test-sys syn static reports demo dist check-clean clean help sweep

help:
	@sed -n '2,21p' Makefile

# ------------------------------------------------------------------ ML (python/streamdet, see README_ML.md)
# The MNIST digits are not committed (THIRD_PARTY_NOTICES.md): `make fetch-mnist` downloads them once.
.PHONY: fetch-mnist
fetch-mnist:
	scripts/fetch_mnist.sh

data:
	@test -f $(MNIST_NPZ) || { echo "make data: $(MNIST_NPZ) is missing; run 'make fetch-mnist' first (downloads npm mnist@1.1.0)"; exit 1; }
	$(PY) -m streamdet.data
	$(PY) -m streamdet.data --sizes 16x16,128x64 --count 32

train:
ifeq ($(FAST),1)
	@echo "FAST=1: training skipped (using committed $(MODEL))"
else
	$(PY) -m streamdet.train
endif

export:
ifeq ($(FAST),1)
	@echo "FAST=1: export skipped (using committed $(MODEL) / model/streamdet_int.json)"
else
	$(PY) -m streamdet.export
endif

onnx:
	$(PY) -m streamdet.onnx_check

# exits != 0 when the integer F1 < 0.90 (gate); EVAL_ARGS e.g. "--model review/bad_model --report build/x"
eval:
	@if python3 -c "import torch" 2>/dev/null; then $(PY) -m streamdet.evaluate $(EVAL_ARGS); \
	 else $(PY) -m streamdet.evaluate --no-torch $(EVAL_ARGS); fi

# ------------------------------------------------------------------ RTL generation
gen:
	@for f in $(GEN_FS); do \
	  python3 python/streamdet/gen_rtl.py --model $(MODEL) --F $$f --out rtl/generated/F$$f || exit 1; \
	done

# ------------------------------------------------------------------ verification
# Python unit tests: packet format v1/v2 (old-decoder rejection, new-decoder round trip), peaks/overlay offsets
.PHONY: test-py
test-py:
	$(PY) -m pytest -q -p no:cacheprovider python/tests

.PHONY: test-requant test-requant-exhaustive
test-requant:
	scripts/check_requant.sh

test-requant-exhaustive:
	scripts/check_requant.sh --exhaustive

test-unit:
	tb/cocotb/conv/run_all.sh -j $(J)
	tb/cocotb/periph/run_all.sh

test-sys:
	tb/verilator/run_regress.sh -j $(J) --F $(shell echo $(FS) | tr ' ' ',')

# ------------------------------------------------------------------ synthesis
# The two P&R runs (~10+ min each) run in parallel.
syn:
	@mkdir -p build/syn
	@pids=""; for f in $(FS); do \
	  syn/synth_ecp5.sh $$f > build/syn/F$$f.out 2>&1 & pids="$$pids $$!"; \
	done; rc=0; for p in $$pids; do wait $$p || rc=1; done; cat build/syn/F*.out; \
	for f in $(FS); do python3 syn/mem_account.py $$f || rc=1; done; exit $$rc

static:
	syn/static_checks.sh

reports: static
	python3 syn/report.py $(FS)

# ------------------------------------------------------------------ demo
# Streams build/data/video64.npz through the generated F=4 top (scripts/demo_capture.cpp driver),
# asserts RTL m_axis beats == golden, draws the RTL's detections (docs/img/demo_rtl.gif, demo_frame.png,
# reports/demo.md); then the README figures (docs/img/arch.png, latency_lines.png from the test-sys logs).
demo:
	python3 scripts/make_demo.py --F 4
	python3 scripts/make_figures.py

# ------------------------------------------------------------------ stretch 1: video overlay (docs/overlay.md)
# Not part of `make all`. gen-ovl: rtl/generated/F4_ovl; test-ovl-unit: sd_overlay cocotb bench (~2 min,
# Icarus); test-ovl: Verilator full-system overlay regression (reports/overlay_regression.md, ~10 min);
# static-ovl: lint/yosys check of the overlay top; syn-ovl: ECP5 synthesis + P&R of F4_ovl (~15 min);
# demo-overlay: docs/img/demo_overlay.gif from the RTL m_axis_vid frames (~1-2 min after the harness build).
.PHONY: gen-ovl test-ovl-unit test-ovl static-ovl syn-ovl demo-overlay
gen-ovl:
	python3 python/streamdet/gen_rtl.py --model $(MODEL) --F 4 --overlay

test-ovl-unit:
	python3 tb/cocotb/overlay/run_ovl.py

test-ovl:
	python3 tb/verilator/run_ovl_regress.py -j $(J) --F 4

static-ovl:
	syn/static_checks_ovl.sh

syn-ovl:
	@mkdir -p build/syn
	syn/synth_ecp5_ovl.sh 4

demo-overlay:
	python3 scripts/make_overlay_demo.py --F 4

# ------------------------------------------------------------------ stretch 3: formal verification (docs/formal.md)
# Not part of `make all`. SymbiYosys (SBY=sby by default) on reduced configurations:
# sd_fifo no-loss/no-dup (unbounded), maxpool2->fifo chain (unbounded), sd_peak vs naive §3 reference
# (bounded), covers, and mutants that must fail. formal-quick skips the slow tasks.
.PHONY: formal formal-quick
formal:
	formal/run_formal.sh

formal-quick:
	formal/run_formal.sh --quick

# ------------------------------------------------------------------ v2.3: test level of the variant tops (docs/verification.md)
# test-variants: lint + cocotb benches of the F4_320 / F4_pcb / nano parameterisations, the three variant top
# smoke tests, the F4_320/F4_pcb conv matrix and the sd_nano_conv matrix (tb/run_variants.sh; part of `make all`,
# FAST=1 runs the --quick subset). formal-variants[-quick]: only the variant proofs of formal/run_formal.sh
# (`make formal` / `formal-quick` run them together with the main proofs). mutate-variants: tb/mutate_variants.py
# -> reports/mutation_variants.md (unit + formal + system layers, ~2-3 h, not part of `make all`).
.PHONY: test-variants formal-variants formal-variants-quick mutate-variants
test-variants:
	J=$(J) tb/run_variants.sh $(if $(filter 1,$(FAST)),--quick)

formal-variants:
	formal/run_formal.sh --variants

formal-variants-quick:
	formal/run_formal.sh --variants --quick

mutate-variants:
	python3 tb/mutate_variants.py -j 2

# ------------------------------------------------------------------ stretch 4: iCE40 UP5K nano (docs/nano.md)
# Not part of `make all`. train-nano/export-nano retrain the small model (CPU, a few minutes; the
# committed model/nano_* is used otherwise); eval-nano: reports/nano_detection_quality.* (no gate);
# gen-nano: rtl/generated/nano; test-nano: Verilator bit-exact regression (reports/nano_regression.*)
# + pin-wrapper Icarus bench; mutate-nano: reports/nano_mutation.*; syn-nano: yosys synth_ice40 +
# nextpnr-ice40 --up5k (24 MHz, no --timing-allow-fail) + icepack -> build/syn_nano/nano.bin,
# reports/nano.md. `make nano` = gen + test + syn.
# v2.2b: arch nano2 = 14-channel head (sub-cell offset, packet v2); the committed model used exactly this recipe
NANO_EPOCHS ?= 12
.PHONY: nano train-nano export-nano eval-nano gen-nano test-nano mutate-nano syn-nano
train-nano:
	$(PY) -m streamdet.train --arch nano2 --epochs $(NANO_EPOCHS) --float-epochs 4 --exact-epochs 2 \
	  --lr 5e-3 --threads 2 --out model/nano_qat.pt

export-nano:
	$(PY) -m streamdet.export --ckpt model/nano_qat.pt --out model/nano_int --common-shift

eval-nano:
	$(PY) -m streamdet.evaluate --model model/nano_int --ckpt model/nano_qat.pt \
	  --report reports/nano_detection_quality --gate 0

gen-nano:
	python3 python/streamdet/gen_rtl.py --nano --model model/nano_int.npz

test-nano:
	python3 tb/verilator/run_nano.py -j $(J)
	tb/nano/run_wrap.sh

mutate-nano:
	python3 tb/verilator/mutate_nano.py -j 2

syn-nano:
	@mkdir -p build/syn_nano
	syn/synth_ice40.sh rtl/generated/nano
	python3 syn/nano_report.py

nano: gen-nano test-nano syn-nano

# ------------------------------------------------------------------ stretch 5: 320x240 + geometric shapes (docs/shapes.md)
# Not part of `make all`. data-shapes: build/data/shapes_* (procedural, ~20 s); train-shapes/export-shapes
# retrain the shapes model (CPU, ~8 min on an idle 4-vCPU machine; the committed model/shapes_* is used otherwise);
# eval-shapes: IoU mAP (VOC mAP@0.5, COCO mAP@[.5:.95]) -> reports/shapes_quality.*, map-mnist: the same
# metric for the MNIST model -> reports/map_mnist.*; gen-shapes: rtl/generated/F4_320 (MAX_W = 320);
# test-shapes: Verilator bit-exact regression (reports/shapes_regression.*); syn-shapes: ECP5 P&R at 50 MHz
# (no --timing-allow-fail) -> build/syn/F4_320 + reports/shapes_resources.md; demo-shapes: RTL detections
# drawn on 320x240 scenes -> docs/img/demo_shapes.png. `make shapes` = gen + test + syn + demo.
SHAPES_GEN := rtl/generated/F4_320
.PHONY: shapes data-shapes train-shapes export-shapes eval-shapes map-mnist gen-shapes test-shapes syn-shapes demo-shapes
data-shapes:
	$(PY) -m streamdet.shapes

train-shapes:
	$(PY) -m streamdet.train --data-prefix shapes_ --epochs 16 --float-epochs 3 --exact-epochs 3 \
	  --bs 32 --lr 2e-3 --quick-val 200 --out model/shapes_qat.pt

export-shapes:
	$(PY) -m streamdet.export --ckpt model/shapes_qat.pt --out model/shapes_int --data-prefix shapes_

eval-shapes:
	$(PY) -m streamdet.eval_map --model model/shapes_int --data shapes_test --ckpt model/shapes_qat.pt \
	  --report reports/shapes_quality --title "Shapes model, 320x240: IoU-based detection quality"

map-mnist:
	$(PY) -m streamdet.eval_map --model model/streamdet_int --data test --ckpt model/streamdet_qat.pt \
	  --report reports/map_mnist --title "IoU-based mAP of the MNIST model (128x128, re-reported)"

gen-shapes:
	python3 python/streamdet/gen_rtl.py --model model/shapes_int.npz --F 4 --max-w 320 --out $(SHAPES_GEN)

test-shapes:
	python3 tb/verilator/run_shapes.py -j $(J) --gen $(SHAPES_GEN)

syn-shapes:
	@test -s reports/resources.csv || { echo "Generate the reference first: make syn reports" >&2; exit 1; }
	@mkdir -p build/syn
	SD_GEN=$(SHAPES_GEN) SD_SYN_OUT=build/syn/F4_320 syn/synth_ecp5.sh 4
	python3 syn/mem_account.py 4 $(SHAPES_GEN) build/syn/F4_320
	python3 syn/shapes_report.py

demo-shapes:
	python3 scripts/make_shapes_demo.py

shapes: gen-shapes test-shapes syn-shapes demo-shapes

# ------------------------------------------------------------------ stretch 6: PCB defect inspection (docs/pcb.md)
# Not part of `make all`. Reference + test image per pixel (16-bit s_axis_tdata = {test, ref}), first conv
# CIN = 2, 256x256 (MAX_W = 256), 7 defect classes. data-pcb: build/data/pcb_{train,val,test,hw} (procedural,
# per-pair seeds in disjoint ranges, ~2 min); train-pcb/export-pcb retrain the 2-channel model (CPU; the committed
# model/pcb_* is used otherwise): every 'exact' epoch is checkpointed and the checkpoint with the best pcb_val F1
# is copied to model/pcb_qat.pt (select_pcb, val only); train-pcb-baseline/export-pcb-baseline: same net on the
# test image only (model/pcb_testonly_*), selected the same way; eval-pcb: reports/pcb_quality.* on pcb_test --
# ONE-SHOT (--final; build/pcb/test_eval_once.json; a re-run needs PCB_RERUN="<reason>", which is logged);
# gen-pcb: rtl/generated/F4_pcb; test-pcb: Verilator bit-exact regression (reports/pcb_regression.*);
# syn-pcb: ECP5 P&R at 50 MHz (no --timing-allow-fail) -> reports/pcb_resources.*; demo-pcb:
# docs/img/demo_pcb.png from RTL-emitted detections. `make pcb` = gen + test + syn + demo.
# Epoch counts chosen on pcb_val (reports/pcb.md, v2.1 decision log).
PCB_GEN := rtl/generated/F4_pcb
PCB_EPOCHS ?= 45
PCB_BASE_EPOCHS ?= 45
PCB_SEED ?= 1
PCB_TRAIN := --data-prefix pcb_ --float-epochs 4 --exact-epochs 4 --bs 32 --lr 2e-3 \
  --quick-val 100 --aug-per-channel --threads 2 --save-exact-ckpts
PCB_RERUN ?=
.PHONY: pcb data-pcb train-pcb export-pcb train-pcb-baseline export-pcb-baseline eval-pcb gen-pcb test-pcb syn-pcb demo-pcb
data-pcb:
	$(PY) -m streamdet.pcb

train-pcb:
	@mkdir -p build/pcb/train
	$(PY) -m streamdet.train --arch pcb $(PCB_TRAIN) --epochs $(PCB_EPOCHS) --seed $(PCB_SEED) --out build/pcb/train/pcb_qat.pt
	$(PY) -m streamdet.select_pcb --val pcb_val --cands-from build/pcb/train/pcb_qat \
	  --report build/pcb/train/select_pcb --copy-best-to model/pcb_qat.pt

export-pcb:
	$(PY) -m streamdet.export --ckpt model/pcb_qat.pt --out model/pcb_int --data-prefix pcb_

train-pcb-baseline:
	@mkdir -p build/pcb/train
	$(PY) -m streamdet.train $(PCB_TRAIN) --epochs $(PCB_BASE_EPOCHS) --channels 1 --out build/pcb/train/pcb_testonly_qat.pt
	$(PY) -m streamdet.select_pcb --val pcb_val --channels 1 --cands-from build/pcb/train/pcb_testonly_qat \
	  --report build/pcb/train/select_pcb_testonly --copy-best-to model/pcb_testonly_qat.pt

export-pcb-baseline:
	$(PY) -m streamdet.export --ckpt model/pcb_testonly_qat.pt --out model/pcb_testonly_int --data-prefix pcb_ --channels 1

eval-pcb:
	$(PY) -m streamdet.eval_pcb --final --model model/pcb_int --ckpt model/pcb_qat.pt \
	  --baseline-model model/pcb_testonly_int --report reports/pcb_quality $(if $(PCB_RERUN),--rerun-reason "$(PCB_RERUN)")

gen-pcb:
	python3 python/streamdet/gen_rtl.py --model model/pcb_int.npz --pcb --F 4 --max-w 256 --out $(PCB_GEN)

test-pcb:
	python3 tb/verilator/run_pcb.py -j $(J) --gen $(PCB_GEN)

syn-pcb:
	@test -s reports/resources.csv && test -s reports/shapes_resources.json || { echo "Generate references first: make syn reports syn-shapes" >&2; exit 1; }
	@mkdir -p build/syn
	SD_GEN=$(PCB_GEN) SD_SYN_OUT=build/syn/F4_pcb SD_WRAP=syn/streamdet_pcb_syn_top.sv syn/synth_ecp5.sh 4
	SD_WRAP=syn/streamdet_pcb_syn_top.sv python3 syn/mem_account.py 4 $(PCB_GEN) build/syn/F4_pcb
	python3 syn/pcb_report.py

demo-pcb:
	python3 scripts/make_pcb_demo.py

pcb: gen-pcb test-pcb syn-pcb demo-pcb

# ------------------------------------------------------------------ everything
# Synthesis is started in the background while the simulations run (2 cores each).
all: test-requant data train export onnx eval gen
	@t0=$$(date +%s); mkdir -p build; \
	$(MAKE) --no-print-directory syn > build/make_syn.log 2>&1 & synpid=$$!; \
	rc=0; \
	$(MAKE) --no-print-directory test-py || rc=1; \
	$(MAKE) --no-print-directory test-unit J=2 || rc=1; \
	$(MAKE) --no-print-directory test-variants J=2 || rc=1; \
	$(MAKE) --no-print-directory test-sys J=2 || rc=1; \
	$(MAKE) --no-print-directory demo || rc=1; \
	wait $$synpid || { echo "syn FAILED (build/make_syn.log)"; rc=1; }; \
	cat build/make_syn.log; \
	$(MAKE) --no-print-directory reports || rc=1; \
	$(MAKE) --no-print-directory check-clean || rc=1; \
	echo "make all: $$(( ($$(date +%s) - t0) / 60 )) min after gen, rc=$$rc"; exit $$rc

# ------------------------------------------------------------------ folding sweep (stretch 2, not part of `all`)
# F=16/F=4 results are taken from build/syn + reports/regression.json (make syn / test-sys).
# F=2/F=8: regenerate, quick Verilator subset (reports/sweep_verif/), then P&R strictly one after the
# other (a timing failure at 50 MHz is reported in reports/sweep.md, not hidden), then syn/sweep.py.
SWEEP_FS ?= 2 8
sweep:
	@mkdir -p build/sweep
	$(MAKE) --no-print-directory gen FS="$(SWEEP_FS)"
	tb/verilator/run_regress.sh -j 2 --F $(shell echo $(SWEEP_FS) | tr ' ' ',') --sweep --report-dir reports/sweep_verif
	@for f in $(SWEEP_FS); do syn/synth_ecp5.sh $$f > build/sweep/syn_F$$f.out 2>&1; cat build/sweep/syn_F$$f.out; done
	python3 syn/sweep.py

# ------------------------------------------------------------------ packaging
dist:
	scripts/make_dist.sh $(DIST)

# N9: generated RTL and tracked reports must be reproducible. Only inside a git work tree
# (the unzipped clean room has no .git and skips this). Wall-clock timings live in build/, not reports/.
check-clean:
	@if git rev-parse --is-inside-work-tree >/dev/null 2>&1; then \
	  git diff --stat --exit-code -- reports/ rtl/generated/ || \
	  { echo "check-clean: tracked reports/ or rtl/generated/ differ from HEAD after make all"; exit 1; }; \
	else echo "check-clean: not a git work tree, skipped"; fi

clean:
	rm -rf build sim_build obj_dir
	find . -name __pycache__ -type d -prune -exec rm -rf {} +
	find tb -name sim_build -type d -prune -exec rm -rf {} +
