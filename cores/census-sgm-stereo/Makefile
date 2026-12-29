# census-sgm-stereo: one command from a clean checkout to every report.
#   make all            everything, including ~1 h of nextpnr place & route (4 jobs in parallel)
#   make all PNR=reuse  verify and reuse archived P&R results
#   make check          everything except P&R
# Any failing step stops make with a non-zero exit; `make summary` writes reports/summary.json.
SHELL := /bin/bash
PY    := . .venv/bin/activate && python
PNR   ?= run

.PHONY: verify-reports smoke fresh all check setup versions golden lint sim cov mutation cocotb formal eval ablations figures ppa pnr summary clean dist extra

all: fresh check ppa figures summary

# a failed run must never leave a passing summary behind
fresh:
	rm -f reports/summary.json

.NOTPARALLEL:
check: fresh versions golden lint sim cov mutation cocotb formal eval ablations

verify-reports:
	python3 scripts/verify_reports.py

smoke:
	./scripts/smoke.sh

setup:
	./scripts/setup.sh

versions:
	./scripts/versions.sh > /dev/null

golden:
	$(PY) scripts/check_golden.py
	$(PY) scripts/check_rectify_golden.py

lint:
	$(PY) scripts/check_mutants.py
	./scripts/lint.sh

sim:
	$(PY) scripts/run_rtl.py random
	$(PY) scripts/run_rtl.py errors
	$(PY) scripts/run_rtl.py regs
	$(PY) scripts/run_rtl.py motorcycle
	$(PY) scripts/run_rtl.py procedural
	$(PY) scripts/run_rtl.py corners
	$(PY) scripts/run_rtl.py stretch
	$(PY) scripts/run_rtl.py random --ii 2
	$(PY) scripts/run_rtl.py errors --ii 2
	$(PY) scripts/run_rtl.py regs --ii 2
	$(PY) scripts/run_rtl.py stretch --ii 2
	$(PY) scripts/run_rtl.py random --census-r 3
	$(PY) scripts/run_rtl.py errors --census-r 3
	$(PY) scripts/run_rtl.py motorcycle --census-r 3
	$(PY) scripts/run_rtl.py bigd
	$(PY) scripts/run_rtl.py bigd --census-r 3
	$(PY) scripts/run_rect.py random
	$(PY) scripts/run_rect.py variants
	$(PY) scripts/run_rect.py miss
	$(PY) scripts/run_rect.py errors
	$(PY) scripts/run_rect.py regs
	$(PY) scripts/run_rect.py limits
	$(PY) scripts/run_rect.py fuzz
	$(PY) scripts/run_rect.py full
	$(PY) scripts/run_rect.py motorcycle

cov:
	$(PY) scripts/run_rtl.py coverage
	$(PY) scripts/run_rect.py coverage

mutation:
	$(PY) scripts/mutation_test.py
	$(PY) scripts/mutation_rect.py

cocotb:
	$(PY) tb/cocotb/run.py

formal:
	./formal/run_formal.sh

ablations:
	$(PY) scripts/ablations.py

eval: sim
	$(PY) scripts/eval_quality.py --rtl-dir build/rtl_out
	$(PY) scripts/eval_stretch.py
	$(PY) scripts/eval_stretch5.py
	$(PY) scripts/eval_rect.py

pnr:
ifeq ($(PNR),reuse)
	python3 scripts/verify_reports.py --ppa-only
else
	./scripts/pnr/run_all_pnr.sh
endif

ppa: pnr
ifneq ($(PNR),reuse)
	$(PY) scripts/ppa_report.py
endif

figures:
	$(PY) scripts/make_figures.py

summary: check ppa figures
	$(PY) scripts/summarize.py

dist:
	./scripts/make_dist.sh

# The archived regression reports are part of the source distribution.
clean:
	rm -rf build dist formal/*/

# Stretch 4 (optional, needs network once; data is git-ignored and never packaged)
extra:
	@test -d extdata/opencv_extra || (git clone --depth 1 --filter=blob:none --sparse https://github.com/opencv/opencv_extra.git extdata/opencv_extra && git -C extdata/opencv_extra sparse-checkout set testdata/cv/stereomatching/datasets)
	$(PY) scripts/eval_extra.py
