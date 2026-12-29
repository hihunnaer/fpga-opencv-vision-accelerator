# fast-brief-engine — one command reproduces every report:  make all
# Reports land in build/reports/. Total about 161 min on 4 vCPU in the v3.0 clean room (P&R dominates).
SHELL := /bin/bash
.SHELLFLAGS := -o pipefail -c
PY    ?= python3
export PATH := $(HOME)/.local/bin:$(PATH)

.PHONY: all deps golden unit system cocotb formal synth quality figures clean summary v2 system_v2 synth_v2 \
	v3 bfm_golden bfm_unit bfm_synth formal_bfm system_v3 synth_v3
all: deps golden unit system system_v2 cocotb formal synth synth_v2 quality eval_v2 v3 system_v3 synth_v3 \
	figures summary

deps:
	scripts/install_tools.sh

# 1. golden models vs external oracles (OpenCV FAST, cv2.filter2D, cv2 Hamming)
golden:
	$(PY) model/check_fast_vs_cv2.py --frames 200
	$(PY) model/selftest_golden.py
	$(PY) scripts/knn_golden.py
	$(PY) model/check_v2_golden.py

# 2. block-level RTL vs golden (Verilator)
unit:
	mkdir -p build
	$(PY) tb/fast_unit/run.py
	$(PY) tb/brief_unit/run.py | tee build/brief_unit.log
	$(PY) tb/match_unit/run.py --recompute-real
	$(PY) tb/pyr_unit/run.py --negative
	$(PY) tb/orb_unit/run.py

# 3. system gates: parity vs cv2, descriptors, drops, stalls, errors, tiny, coverage
system:
	$(PY) tb/sys/regress.py

# v2 (fbe_top_v2, multi-scale ORB): system gates, ECP5 builds, evaluation with RTL features.
# synth_v2 never stops make: scripts/summary.py gates its per-build/per-speed nextpnr return codes.
v2: system_v2 synth_v2 eval_v2
system_v2:
	$(PY) tb/sys_v2/regress_v2.py
synth_v2:
	syn/synth_v2.sh || echo "[synth_v2] some P&R run failed timing; gated in scripts/summary.py"
eval_v2:
	$(PY) scripts/eval_v2.py --source rtl

# v3 (fbe_bfm, cv2.BFMatcher-exact matcher engine): G1 golden vs cv2, G2 RTL vs golden, ECP5 P&R.
# bfm_synth never stops make: scripts/summary.py gates the LANES=16 nextpnr return codes.
v3: bfm_golden bfm_unit bfm_synth formal_bfm
# v3 G3 formal (sby): fbe_bfm crossCheck == two-pass definition, ties -> smallest index (~45 min, JOBS=3)
formal_bfm:
	JOBS=3 formal/run_formal_bfm.sh
bfm_golden:
	$(PY) model/check_bfm_golden.py
bfm_unit:
	mkdir -p build
	$(PY) tb/bfm_unit/run.py | tee build/bfm_unit.log
bfm_synth:
	syn/bfm_synth.sh || echo "[bfm_synth] some P&R run failed; gated in scripts/summary.py"

# v3 integrated top fbe_top_v3 (fbe_top_v2 NLEV=2 + adapter + fbe_bfm LANES=4): G4 end-to-end + stalls /
# errors / capacity (Verilator), G5 P&R (top_v3 and standalone fbe_bfm LANES=16, speeds -6/-8 x seeds 1..3).
# synth_v3 never stops make: scripts/summary.py gates every run's nextpnr return code.
system_v3:
	$(PY) tb/sys_v3/regress_v3.py
synth_v3:
	syn/synth_v3.sh || echo "[synth_v3] some P&R run failed; gated in scripts/summary.py"

cocotb:
	mkdir -p build
	$(PY) tb/cocotb/run.py | tee build/cocotb.log

formal:
	formal/run_formal.sh

synth:
	syn/synth_ecp5.sh
	$(PY) tb/match_unit/synth.py

quality:
	$(PY) scripts/quality.py

figures:
	$(PY) scripts/make_gif.py
	$(PY) scripts/make_figures.py
	$(PY) scripts/make_v3_figure.py

summary:
	$(PY) scripts/summary.py

clean:
	rm -rf build obj_dir sim_build
