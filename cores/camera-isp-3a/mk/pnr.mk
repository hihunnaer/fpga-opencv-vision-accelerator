# ECP5 implementation stage (owner: pnr developer).
#   make synth -> build/pnr/pnr_wrapper.json (yosys 0.33 synth_ecp5 -top pnr_wrapper),
#                 per-stage synth_ecp5 of every stage module, docs/img/resources_per_stage.png,
#                 reports/gates/synth_resources.json, reports/ppa.md
#                 + optional Yosys xc7 estimate (yowasp-yosys synth_xilinx; skipped if absent)
#   make pnr   -> nextpnr-ecp5 --85k --package CABGA381 --speed 6, seeds 1..3 at 50 MHz
#                 (no --timing-allow-fail, gated) and 74.25 MHz (--timing-allow-fail,
#                 informational), at most 2 nextpnr processes at once;
#                 ecppack of the best 50 MHz run -> build/pnr/isp_50mhz.bit;
#                 reports/gates/{pnr_50mhz,pnr_74mhz}.json, reports/pnr_logs/, reports/ppa.md
SHELL := /bin/bash
ROOT  ?= $(CURDIR)
PY    ?= $(ROOT)/.venv/bin/python
PNR_JOBS ?= 2
SEEDS    ?= 1 2 3
OUT   := $(ROOT)/build/pnr
RTL   := $(wildcard $(ROOT)/rtl/*.sv) $(ROOT)/rtl/isp_regs.svh

.PHONY: synth pnr xc7 ppa clean_pnr

synth:
	bash $(ROOT)/scripts/pnr/synth.sh
	-bash $(ROOT)/scripts/pnr/xc7.sh
	$(PY) $(ROOT)/scripts/pnr/ppa.py --synth

# pnr re-runs synthesis only if the netlist is missing or older than the RTL
$(OUT)/pnr_wrapper.json: $(RTL)
	bash $(ROOT)/scripts/pnr/synth.sh

pnr: $(OUT)/pnr_wrapper.json
	@rc=0; \
	SEEDS="$(SEEDS)" PNR_JOBS=$(PNR_JOBS) bash $(ROOT)/scripts/pnr/pnr.sh || rc=1; \
	$(PY) $(ROOT)/scripts/pnr/ppa.py --pnr || rc=1; \
	PNR_JOBS=$(PNR_JOBS) bash $(ROOT)/scripts/pnr/pnr2.sh || rc=1; \
	bash $(ROOT)/scripts/pnr/ulx3s.sh || rc=1; \
	exit $$rc

xc7:
	bash $(ROOT)/scripts/pnr/xc7.sh
	$(PY) $(ROOT)/scripts/pnr/ppa.py --md

ppa:
	$(PY) $(ROOT)/scripts/pnr/ppa.py --md

clean_pnr:
	rm -rf $(OUT)
