# camera-isp-3a top-level flow.  `make all` = every gate, then reports/summary.json.
# Each stage lives in mk/<stage>.mk (owned by one developer, edited independently).
SHELL := /bin/bash
export ROOT := $(CURDIR)
export PY := $(ROOT)/.venv/bin/python
export PATH := $(ROOT)/.venv/bin:$(ROOT)/tools/sby/bin:$(PATH)
export PYTHONPATH := $(ROOT):$(ROOT)/golden:$(ROOT)/scripts

STAGES := data golden unit sim formal synth pnr csi2 docs
.PHONY: all $(STAGES) lint regmap dist clean summary setup

all:
	@rm -rf reports/gates; mkdir -p reports/gates
	@date +%s > reports/.run_start
	@fail=0; bash scripts/versions.sh >/dev/null; for s in regmap lint $(STAGES); do \
	  echo "=================== make $$s ==================="; \
	  if $(MAKE) --no-print-directory $$s; then rc=0; else rc=$$?; echo "*** stage $$s FAILED"; fail=1; fi; \
	  $(PY) scripts/gate_stage.py $$s $$rc; \
	done; \
	$(MAKE) --no-print-directory summary || fail=1; exit $$fail

summary:
	$(PY) scripts/summary.py

regmap:
	$(PY) regmap.py

setup:
	bash scripts/setup.sh

data golden:   ; $(MAKE) -f mk/data.mk $@
lint unit sim: ; $(MAKE) -f mk/rtl.mk $@
formal:        ; $(MAKE) -f mk/formal.mk $@
csi2:          ; $(MAKE) -f mk/csi2.mk $@
synth pnr:     ; $(MAKE) -f mk/pnr.mk $@
docs:          ; $(MAKE) -f mk/docs.mk $@
tradeoffs:     ; $(MAKE) -f mk/tradeoffs.mk $@

dist:
	bash scripts/dist.sh

clean:
	rm -rf build reports/gates obj_dir sim_build
