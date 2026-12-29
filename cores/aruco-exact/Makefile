# aruco-exact - one command regenerates every report: `make all`
SHELL := /bin/bash
.SHELLFLAGS := -o pipefail -ec
PY    ?= python3
# SymbiYosys; override with `make SBY=/path/to/sby` if it is not on PATH
SBY   ?= sby
B     := build
R     := $(B)/reports
SEEDS ?= 0 1 2 3 4 5
PNR_SEEDS ?= 1 2 3
PNR_FREQ ?= 50
TARGET_FREQ ?= 75

RTL := rtl/ae_csr.v rtl/ae_athresh.v rtl/ae_fbuf.v rtl/ae_tracer.v rtl/ae_fp64mul.v rtl/ae_i2d.v \
       rtl/ae_polyfit.v rtl/ae_candmux.v rtl/aruco_frontend.v
RTL += $(filter-out $(RTL),$(wildcard rtl/ae_polyfit_*.v rtl/ae_tracer_*.v))

.PHONY: all g1 unit lint sys g2 g3 cov formal synth pnr perf ccl demo figures summary clean-note
all: g1 unit lint sys cov formal synth pnr perf ccl figures demo summary

include tb/athresh/athresh.mk
include tb/polyfit/polyfit.mk
include tb/tracer/tracer.mk

$(R):
	mkdir -p $(R)

# ---------------- G1: golden vs OpenCV ----------------
g1: | $(R)
	$(PY) tests/g1_oracle.py --out $(R)/g1.json

unit: athresh-test fp64-test polyfit-test tracer-test

# ---------------- G6: lint / yosys check ----------------
lint: | $(R)
	verilator --lint-only -Wall --top-module aruco_frontend $(RTL) 2>&1 | tee $(R)/lint.txt
	verilator --lint-only -Wall -GMAX_W=640 -GMAX_H=480 -GMAX_PTS=2560 --top-module aruco_frontend $(RTL) 2>&1 | tee -a $(R)/lint.txt
	verilator --lint-only -Wall -GMAX_W=64 -GMAX_H=48 -GMAX_CONTOURS=200 -GMAX_PTS=512 --top-module aruco_frontend $(RTL) 2>&1 | tee -a $(R)/lint.txt
	@! grep -q "%Warning\|%Error" $(R)/lint.txt
	yosys -q -p "read_verilog -DSYNTHESIS $(RTL); hierarchy -top aruco_frontend; proc; check -assert; select -assert-none t:\$$dlatch t:\$$adlatch" 2>&1 | tee $(R)/yosys_check.txt
	@echo "lint: verilator -Wall clean, yosys check -assert clean, no latches" | tee -a $(R)/lint.txt

# ---------------- G2/G3: full system ----------------
SYSBIN := $(B)/sys/obj/Varuco_frontend
$(SYSBIN): $(RTL) tb/system/tb_system.cpp
	mkdir -p $(B)/sys
	verilator --cc --exe --build -O2 -j 4 -Wno-fatal --top-module aruco_frontend -Mdir $(B)/sys/obj \
	  $(RTL) $(abspath tb/system/tb_system.cpp) -o Varuco_frontend > $(B)/sys/build.log 2>&1

$(B)/sys/g2/list.txt: tests/sysvec.py
	$(PY) tests/sysvec.py gen $(B)/sys/g2 g2
$(B)/sys/g3/list.txt: tests/sysvec.py
	$(PY) tests/sysvec.py gen $(B)/sys/g3 g3

g2: $(SYSBIN) $(B)/sys/g2/list.txt | $(R)
	set -e; for s in $(SEEDS); do \
	  $(SYSBIN) $(B)/sys/g2 $(B)/sys/g2/beats_$$s.txt $$s $(B)/sys/g2/stats_$$s.json | tee $(B)/sys/g2/sim_$$s.log; \
  ! grep -q "ERROR:" $(B)/sys/g2/sim_$$s.log; \
	  AE_EXPECT_NO_OVF=1 $(PY) tests/sysvec.py check $(B)/sys/g2 $(B)/sys/g2/beats_$$s.txt --json $(R)/g2_seed$$s.json; done

g3: $(SYSBIN) $(B)/sys/g3/list.txt | $(R)
	set -e; for s in 0 1 2 3 4; do \
	  $(SYSBIN) $(B)/sys/g3 $(B)/sys/g3/beats_$$s.txt $$s $(B)/sys/g3/stats_$$s.json | tee $(B)/sys/g3/sim_$$s.log; \
  ! grep -q "ERROR:" $(B)/sys/g3/sim_$$s.log; \
	  AE_EXPECT_NO_OVF=1 $(PY) tests/sysvec.py check $(B)/sys/g3 $(B)/sys/g3/beats_$$s.txt --json $(R)/g3_seed$$s.json; done
	$(MAKE) g3-ovf

# overflow behaviour: small MAX_CONTOURS / MAX_PTS build
OVFBIN := $(B)/sys/objovf/Varuco_frontend
$(OVFBIN): $(RTL) tb/system/tb_system.cpp
	verilator --cc --exe --build -O2 -j 4 -Wno-fatal --top-module aruco_frontend -Mdir $(B)/sys/objovf \
	  -GMAX_CONTOURS=200 -GMAX_PTS=512 $(RTL) $(abspath tb/system/tb_system.cpp) -o Varuco_frontend > $(B)/sys/buildovf.log 2>&1
g3-ovf: $(OVFBIN) | $(R)
	AE_MAX_CONTOURS=200 AE_MAX_PTS=512 $(PY) tests/sysvec.py gen $(B)/sys/g3ovf g3
	set -e; for s in 0 3; do \
	  $(OVFBIN) $(B)/sys/g3ovf $(B)/sys/g3ovf/beats_$$s.txt $$s $(B)/sys/g3ovf/stats_$$s.json | tee $(B)/sys/g3ovf/sim_$$s.log; \
  ! grep -q "ERROR:" $(B)/sys/g3ovf/sim_$$s.log; \
	  AE_MAX_CONTOURS=200 AE_MAX_PTS=512 $(PY) tests/sysvec.py check $(B)/sys/g3ovf $(B)/sys/g3ovf/beats_$$s.txt --json $(R)/g3ovf_seed$$s.json; done

sys: g2 g3

# ---------------- coverage ----------------
COVBIN := $(B)/cov/obj/Varuco_frontend
$(COVBIN): $(RTL) tb/system/tb_system.cpp
	mkdir -p $(B)/cov
	verilator --cc --exe --build -O1 -j 4 -Wno-fatal --coverage-line --top-module aruco_frontend -Mdir $(B)/cov/obj \
	  $(RTL) $(abspath tb/system/tb_system.cpp) -o Varuco_frontend > $(B)/cov/build.log 2>&1
cov: $(COVBIN) $(B)/sys/g3/list.txt $(B)/sys/g2/list.txt | $(R)
	AE_COV=$(B)/cov/g3.dat $(COVBIN) $(B)/sys/g3 $(B)/cov/b3.txt 2
	$(PY) scripts/mini_list.py $(B)/sys/g2 $(B)/cov/g2mini 12
	AE_COV=$(B)/cov/g2.dat $(COVBIN) $(B)/cov/g2mini $(B)/cov/b2.txt 1
	verilator_coverage --write $(B)/cov/merged.dat $(B)/cov/g3.dat $(B)/cov/g2.dat
	verilator_coverage --annotate $(B)/cov/annot --annotate-min 1 $(B)/cov/merged.dat > $(B)/cov/annot.log 2>&1
	$(PY) scripts/cov_summary.py $(B)/cov/merged.dat $(R)/coverage.json

# ---------------- G5: formal ----------------
formal: | $(R)
	mkdir -p $(B)/formal
	cd formal && $(SBY) -f candmux.sby -d ../$(B)/formal/candmux > ../$(B)/formal_candmux.log 2>&1
	grep -q "DONE (PASS" $(B)/formal_candmux.log
	$(MAKE) tracer-formal
	$(PY) scripts/formal_summary.py $(B) $(R)/formal.json

# ---------------- G7: synthesis + P&R ----------------
synth: | $(R)
	mkdir -p $(B)/syn
	yosys -l $(B)/syn/yosys.log -p "read_verilog -DSYNTHESIS $(RTL) syn/ae_syn_top.v; synth_ecp5 -top ae_syn_top -json $(B)/syn/top.json" > /dev/null
	$(PY) scripts/syn_summary.py $(B)/syn/yosys.log $(R)/synth.json

pnr: synth
	set -e; for s in $(PNR_SEEDS); do \
	  (nextpnr-ecp5 --85k --package CABGA381 --json $(B)/syn/top.json --freq $(PNR_FREQ) --seed $$s \
	     --textcfg $(B)/syn/top_s$$s.config > $(B)/syn/pnr_s$$s.log 2>&1; echo $$? > $(B)/syn/pnr_s$$s.rc) & done; wait
	$(PY) scripts/pnr_summary.py $(B)/syn $(R)/pnr.json "$(PNR_SEEDS)"

# exploratory: highest frequency reached (timing-allow-fail), one seed
pnr75: synth
	nextpnr-ecp5 --85k --package CABGA381 --json $(B)/syn/top.json --freq $(TARGET_FREQ) --seed 1 --timing-allow-fail \
	  > $(B)/syn/pnr75_s1.log 2>&1
	grep "Max frequency" $(B)/syn/pnr75_s1.log | tail -1

# G4: cycles/frame and fps (needs g2 + pnr)
perf: | $(R)
	$(PY) scripts/perf.py $(R)

ccl: | $(R)
	$(PY) scripts/ccl_baseline.py 200

figures: | $(R)
	$(PY) scripts/make_figures.py

# demo GIF: 24-frame moving-marker sequence through the RTL model, every frame checked vs OpenCV
demo: $(SYSBIN)
	$(PY) scripts/make_demo.py gen $(B)/demo
	$(SYSBIN) $(B)/demo $(B)/demo/beats.txt 0 $(B)/demo/stats.json | tee $(B)/demo/sim.log
	! grep -q "ERROR:" $(B)/demo/sim.log
	$(PY) scripts/make_demo.py render $(B)/demo $(B)/demo/beats.txt docs/img/demo.gif

summary:
	$(PY) scripts/summary.py $(R)
