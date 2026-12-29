# tflite-exact-npu — one command reproduces every number: `make all`
# Any failing gate makes `make all` exit non-zero; reports/summary.json is always written.
SHELL   := /bin/bash
.ONESHELL:
.SHELLFLAGS := -eo pipefail -c
VENV    ?= .venv
PY      := $(VENV)/bin/python
export PYTHONPATH := $(CURDIR)
export TF_CPP_MIN_LOG_LEVEL := 3
# Delivered array variant: B (weight-stationary systolic). A (broadcast) is kept and regressed too.
VARIANT ?= B
export VARIANT
export NPU_VARIANT := $(VARIANT)
SFX := $(if $(filter B,$(VARIANT)),_b,)

all-quick: data golden compile unit-log sim lint-ok synth coverage docs summary

.PHONY: compile-mbv2 sim-mbv2 hls4ml sweep sweep-run sim-mw clean-results formal regress-a zoo all-quick unit-log lint-ok all venv data train golden compile unit sim synth pnr xilinx docs dist clean summary lint coverage

# every gate input is deleted first, so a failed step can never be masked by a stale report
clean-results:
	rm -f build/*_rtl_result.json build/*_rtl_out.bin build/bp_seed*.json build/regress_a.log build/unit.log build/lint.ok
	rm -f build/oneshot*_rtl_result.json build/zoo/*/rtl_result.json build/zoo/*/prog_rtl_out.bin build/zoo/zoo.json
	rm -rf reports/coverage reports/coverage_b build/formal.ok
	rm -f reports/summary.json reports/synth_util.txt reports/synth_util_b.txt reports/model_zoo.json reports/tflite_selfcheck.json
	rm -f reports/pnr/pnr.json build/pnr/npu.bit build/prog_*/tiled_check.json reports/xc7z020_estimate.md
	rm -f build/mbv2_rnd_seed*.json build/prog_mbv2*/rtl_out.bin reports/mbv2_perf.json reports/mbv2_rounding.json
	rm -f build/mbv3_rnd_seed*.json build/prog_mbv3*/rtl_out.bin reports/mbv3_perf.json reports/mbv3_ops.json reports/mbv3_health.json reports/lut_ops_stretch.json

all:
	@rc=0; mkdir -p build; : > build/make_all.log
	$(MAKE) --no-print-directory clean-results
	for t in data golden compile unit-log sim regress-a lint-ok synth coverage formal pnr xilinx docs; do
	  echo "=== make $$t ==="; start=$$(date +%s)
	  if $(MAKE) --no-print-directory $$t; then st=pass; else st=FAIL; rc=1; fi
	  echo "$$t $$st $$(( $$(date +%s) - start ))" >> build/make_all.log
	done
	IN_MAKE_ALL=1 $(MAKE) --no-print-directory summary || rc=1
	exit $$rc

venv:
	test -x $(PY) || (python3 -m venv $(VENV) && $(VENV)/bin/pip install -q --upgrade pip && \
	  $(VENV)/bin/pip install -q tensorflow-cpu==2.22.0 keras==3.16.0 numpy==2.5.5 scikit-learn==1.9.1 matplotlib==3.11.2 \
	    imageio cocotb==2.1.0 cocotb-test yowasp-yosys==0.71.* )

# ---- data (fetched/generated, never committed) ------------------------------------------
data/raw/package/src/digits/9.json:
	mkdir -p data/raw && cd data/raw && (npm pack mnist@1.1.0 >/dev/null 2>&1 || \
	  curl -sSL -o mnist-1.1.0.tgz https://registry.npmjs.org/mnist/-/mnist-1.1.0.tgz) && tar xzf mnist-1.1.0.tgz

data: data/raw/package/src/digits/9.json
	mkdir -p build
	$(PY) scripts/prepare_data.py

# ---- training (optional: the .tflite files are committed) ---------------------------------
train: data
	$(PY) models/train.py both
	$(PY) models/train.py ds
	$(PY) models/train_vit.py

# ---- golden gate: int_ref == TFLite BUILTIN_REF --------------------------------------------
golden: data
	$(PY) golden/tflite_selfcheck.py m w mw ds vit mbv2 mbv3 2>&1 | grep -v -i -E "warning|litert|migration|TF 2.20" | tail -n 4
	$(PY) golden/rounding_ablation.py > /dev/null 2>&1
	$(PY) golden/add_rounding.py 2>&1 | grep -E "^ADD double"
	$(PY) golden/vit_rounding.py 50 200 2>&1 | grep -E "^ADOPTED"
	$(PY) golden/mbv2_rounding.py 2>&1 | grep -E "^ADOPTED EXACT"
	$(PY) golden/mbv3_health.py 100 2>&1 | grep -E "^MBV3_HEALTH PASS"
	$(PY) golden/mbv3_ops.py 1000 2>&1 | grep -E "^MBV3_OPS EXACT"
	$(PY) golden/lut_ops_stretch.py 1000 2>&1 | grep -E "^LUT_OPS_STRETCH EXACT"

# ---- compiler + tiled-executor check -------------------------------------------------------
compile: data
	$(PY) -m compiler.build_program models/net_m.tflite data/mnist.npz build/prog_m$(SFX) --readback 50
	$(PY) -m compiler.build_program models/net_w.tflite data/wafer.npz build/prog_w$(SFX) --readback 50
	$(PY) -m compiler.build_program models/net_mw.tflite data/mnist.npz build/prog_mw$(SFX) --readback 10
	$(PY) -m compiler.build_program models/net_ds.tflite data/mnist.npz build/prog_ds$(SFX) --readback 50
	$(PY) -m compiler.build_vit models/net_vit.tflite data/mnist.npz build/prog_vit$(SFX) --readback 50 2>&1 | tail -n 1
	$(PY) tb/gen_oneshot.py build/oneshot$(SFX) 240 1
	$(PY) tb/gen_vit_oneshot.py build/vit_oneshot$(SFX) 40 2000
	$(PY) tb/vit_compile_review.py 2>&1 | grep -E "^VIT_COMPILE_REVIEW PASS"
	$(MAKE) --no-print-directory compile-mbv2

# v2.1 MobileNetV2 (DRAM + DMA): the delivered program (1000 images, DRAM latency 20, 8 B/cycle), two random
# MobileNetV2 variants (G3) and two other DRAM / prefetch configurations (cycle model exactness)
MBQ := 2>&1 | grep -E '^\{'
compile-mbv2:
	$(PY) tb/mbv2_compile_review.py 2>&1 | grep -E "^MBV2_COMPILE_REVIEW PASS"
	$(PY) -m compiler.build_mbv2 models/net_mbv2.tflite data/shapes.npz build/prog_mbv2$(SFX) --readback 50 $(MBQ)
	$(PY) -m compiler.build_mbv2 models/net_mbv2_v1.tflite data/shapes.npz build/prog_mbv2v1$(SFX) --n 200 --hw 64 --readback 10 $(MBQ)
	$(PY) -m compiler.build_mbv2 models/net_mbv2_v3.tflite data/shapes.npz build/prog_mbv2v3$(SFX) --n 200 --hw 48 --readback 10 $(MBQ)
	$(PY) -m compiler.build_mbv2 models/net_mbv2.tflite data/shapes.npz build/prog_mbv2nodb$(SFX) --n 20 --tiled 5 --lazy 2 --readback 2 --nodb $(MBQ)
	$(PY) -m compiler.build_mbv2 models/net_mbv2.tflite data/shapes.npz build/prog_mbv2slow$(SFX) --n 20 --tiled 5 --lazy 2 --readback 2 --lat 100 --ival 2 $(MBQ)
	$(PY) -m compiler.build_mbv2 models/net_mbv3.tflite data/shapes.npz build/prog_mbv3$(SFX) --n 200 --tiled 20 --lazy 10 --readback 50 $(MBQ)

include mk/rtl.mk

# ---- RTL verification (targets from mk/rtl.mk) -------------------------------------------
unit-log:
	mkdir -p build
	$(MAKE) --no-print-directory -f mk/rtl.mk unit 2>&1 | tee build/unit.log

sim: sim-oneshot sim-prog sim-mw sim-mbv2 zoo

# v2.1 (the delivered program runs fifth in sim-prog, after the four earlier programs, no reset)
#   G2: 5 seeds with random DRAM latency (+0..40 cycles per burst / B), random 1..4-cycle beat gaps (20%) and
#       random stream back-pressure (60%); data checked on every image, cycles not (they are not fixed)
#   G3: two random MobileNetV2 variants; other DRAM configs: no prefetch, latency 100 at 4 B/cycle
MBSIM = $(VBUILD)/npu_sim --variant $(VARIANT) --quiet
sim-mbv2: sim-build
	for s in 11 12 13 14 15; do $(MBSIM) --mbv2 build/prog_mbv2$(SFX) --mbv2-max 60 --seed $$s --dram-rnd-lat 40 --dram-gap-pct 20 \
	  --gap-pct 60 --stall-pct 60 --result-json build/mbv2_rnd_seed$${s}$(SFX).json | grep -E "^MBV2|RESULT"; done
	$(MBSIM) --mbv2 build/prog_mbv2v1$(SFX) --mbv2-readback 10 --seed 4 --result-json build/mbv2v1$(SFX)_rtl_result.json | grep -E "^MBV2|RESULT"
	$(MBSIM) --mbv2 build/prog_mbv2v3$(SFX) --mbv2-readback 10 --seed 5 --result-json build/mbv2v3$(SFX)_rtl_result.json | grep -E "^MBV2|RESULT"
	$(MBSIM) --mbv2 build/prog_mbv2nodb$(SFX) --mbv2-readback 2 --seed 6 --result-json build/mbv2nodb$(SFX)_rtl_result.json | grep -E "^MBV2|RESULT"
	$(MBSIM) --mbv2 build/prog_mbv2slow$(SFX) --mbv2-readback 2 --dram-lat 100 --dram-ival 2 --seed 7 --result-json build/mbv2slow$(SFX)_rtl_result.json | grep -E "^MBV2|RESULT"
	for s in 21 22 23 24 25; do $(MBSIM) --mbv3 build/prog_mbv3$(SFX) --mbv3-max 20 --seed $${s} --dram-rnd-lat 40 --dram-gap-pct 20 \
	  --gap-pct 60 --stall-pct 60 --result-json build/mbv3_rnd_seed$${s}$(SFX).json | grep -E "^MBV3|RESULT"; done

# stretch: third program (wider Net-M 16-32-32) on the same RTL, compared directly with TFLite REF in summary
sim-mw: sim-build
	$(VBUILD)/npu_sim --variant $(VARIANT) --prog build/prog_mw$(SFX) --seed 5 --readback 10 --quiet | grep -E "^PROG|RESULT"

# random-architecture .tflite zoo: int_ref == REF, tiled == int_ref, RTL == REF
# the other variant (A) keeps its own full regression so the A/B table stays honest
regress-a:
	NPU_VARIANT=A $(PY) -m compiler.build_program models/net_m.tflite data/mnist.npz build/prog_m --readback 50 > /dev/null
	NPU_VARIANT=A $(PY) -m compiler.build_program models/net_w.tflite data/wafer.npz build/prog_w --readback 50 > /dev/null
	NPU_VARIANT=A $(PY) -m compiler.build_program models/net_ds.tflite data/mnist.npz build/prog_ds --readback 50 > /dev/null
	NPU_VARIANT=A $(PY) -m compiler.build_vit models/net_vit.tflite data/mnist.npz build/prog_vit --readback 50 > /dev/null 2>&1
	NPU_VARIANT=A $(PY) tb/gen_oneshot.py build/oneshot 240 1
	NPU_VARIANT=A $(PY) tb/gen_vit_oneshot.py build/vit_oneshot 40 2000
	NPU_VARIANT=A $(PY) -m compiler.build_mbv2 models/net_mbv2.tflite data/shapes.npz build/prog_mbv2 --n 50 --tiled 5 --lazy 2 --readback 50 $(MBQ)
	NPU_VARIANT=A $(PY) -m compiler.build_mbv2 models/net_mbv3.tflite data/shapes.npz build/prog_mbv3 --n 50 --tiled 5 --lazy 2 --readback 50 $(MBQ)
	$(MAKE) --no-print-directory -f mk/rtl.mk VARIANT=A sim-oneshot sim-prog 2>&1 | grep -E "^PROG|^MBV2|^MBV3|^ONESHOT|^VIT_ONESHOT|^RESULT|REGTEST" | tee build/regress_a.log
	grep -q "RESULT PASS" build/regress_a.log && ! grep -q "RESULT FAIL" build/regress_a.log

zoo: sim-build
	$(PY) golden/model_zoo.py 20 2>&1 | grep -E "^zoo:"
	$(PY) scripts/zoo_rtl.py

lint-ok:
	rm -f build/lint.ok
	$(MAKE) --no-print-directory -f mk/rtl.mk lint && touch build/lint.ok

# ---- formal (SymbiYosys built from the yosys-0.33 tag; engines smtbmc z3 / abc pdr) -------
FORMAL_JOBS ?= axil.sby res.sby argmax.sby
# SBY may point at an existing install (e.g. a clean-room run inside the repo reuses the parent's tools/)
SBY ?= $(CURDIR)/tools/sby/bin/sby

tools/sby/bin/sby:
	mkdir -p tools/src
	test -d tools/src/sby || git clone -q --depth 1 -b yosys-0.33 https://github.com/YosysHQ/sby tools/src/sby
	$(MAKE) -C tools/src/sby install PREFIX=$(CURDIR)/tools/sby > /dev/null

formal: $(if $(wildcard $(SBY)),,tools/sby/bin/sby)
	rm -f build/formal.ok
	(cd $(CURDIR)/formal && for f in $(FORMAL_JOBS); do $(SBY) -f $$f > /dev/null || exit 1; done)
	for f in $(FORMAL_JOBS); do grep -h "DONE" $(CURDIR)/formal/$${f%.sby}*/logfile.txt; done | tee $(CURDIR)/reports/formal.txt
	! grep -qv "PASS" $(CURDIR)/reports/formal.txt && touch $(CURDIR)/build/formal.ok

# ---- stretch: hls4ml agreement (separate venv so the main toolchain stays pinned; not part of `all`)
hls4ml:
	test -x build/hls_venv/bin/python || (python3 -m venv build/hls_venv && build/hls_venv/bin/pip install -q \
	  hls4ml==1.3.1 tensorflow-cpu==2.22.0 keras==3.16.0)
	build/hls_venv/bin/python scripts/hls4ml_check.py

# ---- implementation ------------------------------------------------------------------------
pnr:
	scripts/pnr.sh

xilinx:
	$(PY) scripts/xilinx_estimate.py

docs:
	$(PY) scripts/figures.py
	$(PY) scripts/mbv2_perf.py build/prog_mbv2$(SFX) 2>&1 | grep -E '^\{'
	$(PY) scripts/mbv2_perf.py build/prog_mbv3$(SFX) models/net_mbv3.tflite mbv3 2>&1 | grep -E '^\{'
	$(PY) scripts/mbv3_compare.py build/prog_mbv2$(SFX) build/prog_mbv3$(SFX)
	$(PY) scripts/vit_figure.py > /dev/null

summary:
	$(PY) scripts/summary.py

# ---- stretch: COLS design-space sweep (4 / 8 / 16 output-channel lanes, Variant B) --------
# sweep-run: compile + full regression + P&R for COLS 4 and 16 (COLS 8 = the normal B flow:
# make compile sim, and scripts/cols_pnr.sh 8 synth 1 2 3); sweep: table + figure from results
SWEEP_SEEDS ?= 1 2 3
sweep-run: data
	for c in 4 16; do
	  NPU_COLS=$$c $(PY) -m compiler.build_program models/net_m.tflite data/mnist.npz build/prog_m_b_c$$c --readback 50
	  NPU_COLS=$$c $(PY) -m compiler.build_program models/net_w.tflite data/wafer.npz build/prog_w_b_c$$c --readback 50
	  NPU_COLS=$$c $(PY) tb/gen_oneshot.py build/oneshot_b_c$$c 240 1
	  $(MAKE) --no-print-directory -f mk/rtl.mk VARIANT=B COLS=$$c sim-oneshot sim-prog
	done
	for c in 4 8 16; do scripts/cols_pnr.sh $$c synth $(SWEEP_SEEDS); done

sweep:
	$(PY) scripts/cols_sweep.py

# ---- clean-room distribution ---------------------------------------------------------------
dist:
	rm -rf dist && mkdir -p dist/tflite-exact-npu
	git ls-files -z | xargs -0 -I{} cp --parents {} dist/tflite-exact-npu/
	cd dist && zip -qr tflite-exact-npu.zip tflite-exact-npu && rm -rf tflite-exact-npu
	ls -l $(CURDIR)/dist/tflite-exact-npu.zip

clean:
	rm -rf build sim_build results.xml
