# jpeg-exact: one command from a clean checkout to every report.
#   make all    -> versions, data, golden gates, lint, unit, sim (SHA campaign + protocol),
#                  coverage, formal, synth, pnr, docs; writes reports/summary.json; exits non-zero on any failure
# Every step records its exit status in build/status/<step>; `summary` turns them into reports/summary.json.
SHELL   := /bin/bash
VENV    ?= .venv
PY      := $(VENV)/bin/python
STATUS  := build/status
RUN      = mkdir -p $(STATUS); ( $(1) ) > build/log_$(2).txt 2>&1; rc=$$?; echo $$rc > $(STATUS)/$(2); \
           tail -3 build/log_$(2).txt; [ $$rc -eq 0 ] && echo "[$(2)] PASS" || echo "[$(2)] FAIL (rc=$$rc, see build/log_$(2).txt)"

.PHONY: all venv versions data golden lint unit sim protocol fuzz coverage formal synth pnr docs summary dist clean \
        dec dec_golden dec_lint dec_sim dec_robust dec_cov dec_formal dec_e2e dec_synth dec_pnr \
        opt opt_golden opt_tgen opt_sim opt_perf prog prog_golden prog_sim dri_sim

all:
	@rm -rf $(STATUS)
	@$(MAKE) --no-print-directory versions
	@if [ "$$(cat $(STATUS)/versions)" != 0 ]; then echo "oracle version mismatch: stopping"; $(MAKE) --no-print-directory summary; exit 1; fi
	@$(MAKE) --no-print-directory data golden lint unit sim protocol fuzz coverage formal synth pnr dec opt prog dri_sim docs
	@$(MAKE) --no-print-directory summary; rc=$$?; $(PY) scripts/make_docs.py > /dev/null; exit $$rc
	# (v4.2, B46) make_docs again after summary: the README gate table is built from summary.json

venv:
	test -x $(PY) || (python3 -m venv $(VENV) && $(VENV)/bin/pip install -q --upgrade pip && \
	  $(VENV)/bin/pip install -q pillow==13.0.0 numpy scipy scikit-image scikit-learn \
	  opencv-python-headless==5.1.0.95 matplotlib imageio cocotb==2.1.0 cocotb-test yowasp-yosys pytest)
	test -x tools/sby/bin/sby || (git clone -q --depth 1 -b yosys-0.33 https://github.com/YosysHQ/sby tools/src/sby && \
	  make -C tools/src/sby install PREFIX=$$PWD/tools/sby)

versions:
	@$(call RUN,$(PY) tools/versions.py,versions)

data:
	@$(call RUN,$(PY) scripts/make_data.py,data)

golden:
	@$(call RUN,$(PY) scripts/golden_gate.py && $(PY) scripts/golden420_gate.py,golden)

lint:
	@$(call RUN,verilator --lint-only -Wall -Irtl --top-module jpeg_enc_top rtl/[a-o]*.sv rtl/[q-z]*.sv && $(PY) scripts/ppa.py lint,lint)

unit:
	@$(call RUN,$(PY) tb/cocotb/run_all.py,unit)

sim:
	@$(call RUN,make -C tb/verilator -s && $(PY) scripts/run_cases.py --campaign full,sim)

protocol:
	@$(call RUN,$(PY) scripts/run_protocol.py --build,protocol)

fuzz:
	@$(call RUN,make -C tb/verilator -s && $(PY) scripts/fuzz_campaign.py 500,fuzz)

coverage:
	@$(call RUN,$(PY) scripts/coverage.py && $(PY) scripts/symbol_coverage.py,coverage)

formal:
	@$(call RUN,$(PY) scripts/formal_check.py,formal)

synth:
	@$(call RUN,$(PY) scripts/ppa.py synth && $(PY) scripts/ppa.py xc7,synth)

pnr:
	@$(call RUN,$(PY) scripts/ppa.py pnr && $(PY) scripts/ppa.py report,pnr)

# ---- v3.0 decoder (needs build/verilator/Vjpeg_enc_top from `sim` for the round trip) ----
dec: dec_golden dec_lint dec_sim dec_robust dec_cov dec_formal dec_e2e dec_synth dec_pnr

dec_golden:
	@$(call RUN,$(PY) scripts/dec_golden_gate.py,dec_golden)

dec_lint:
	@$(call RUN,$(PY) scripts/dec_ppa.py lint,dec_lint)

dec_sim:
	@$(call RUN,make -C tb/verilator -s dec && $(PY) scripts/run_dec_cases.py --campaign full && $(PY) scripts/run_dec_roundtrip.py,dec_sim)

dec_robust:
	@$(call RUN,make -C tb/verilator -s dec && $(PY) scripts/run_dec_corrupt.py --seeds 1000 && $(PY) scripts/run_dec_backpressure.py && $(PY) scripts/run_dec_directed.py,dec_robust)

dec_cov:
	@$(call RUN,$(PY) scripts/dec_coverage.py,dec_cov)

dec_formal:
	@$(call RUN,$(PY) scripts/dec_formal.py,dec_formal)

dec_e2e:
	@$(call RUN,$(PY) scripts/e2e_gif.py,dec_e2e)

dec_synth:
	@$(call RUN,$(PY) scripts/dec_ppa.py synth && $(PY) scripts/dec_ppa.py xc7,dec_synth)

dec_pnr:
	@$(call RUN,$(PY) scripts/dec_ppa.py pnr && $(PY) scripts/dec_ppa.py report,dec_pnr)

docs:
	@$(call RUN,$(PY) scripts/figures.py && $(PY) scripts/dec_figure.py && $(PY) scripts/make_docs.py,docs)

summary:
	@$(PY) scripts/summary.py

dist:
	rm -rf dist && mkdir -p dist
	git ls-files -z | xargs -0 zip -q dist/jpeg-exact.zip
	@ls -l dist/jpeg-exact.zip

clean:
	rm -rf build data dist sim_build

# ---- v4.0 optimized Huffman tables (two-pass, CTRL.OPTIMIZE) ----
opt: opt_golden opt_tgen opt_sim opt_perf

opt_golden:
	@$(call RUN,$(PY) scripts/huff_opt_gate.py,opt_golden)

opt_tgen:
	@$(call RUN,make -C tb/verilator -s opt && $(PY) scripts/run_opt_tgen.py,opt_tgen)

opt_sim:
	@$(call RUN,make -C tb/verilator -s && make -C tb/verilator -s dec && $(PY) scripts/run_opt_cases.py,opt_sim)

opt_perf:
	@$(call RUN,make -C tb/verilator -s && $(PY) scripts/opt_perf.py,opt_perf)

# ---- v4.1 progressive encoder ----
prog: prog_golden prog_sim

prog_golden:
	@$(call RUN,$(PY) scripts/prog_gate.py,prog_golden)

prog_sim:
	@$(call RUN,make -C tb/verilator -s && make -C tb/verilator -s pbig && $(PY) scripts/run_prog_cases.py,prog_sim)

# ---- v4.2 restart intervals (DRI / RSTn) ----
dri_sim:
	@$(call RUN,make -C tb/verilator -s && make -C tb/verilator -s dec && $(PY) scripts/run_dri_cases.py,dri_sim)
