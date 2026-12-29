# AWB firmware-in-the-loop (owner: AWB / cocotb developer).
#   make -f mk/awb.mk awb_loop
#     1. cocotb 2.1 + Icarus 12 on rtl/isp_top: AXI-Lite register-bank unit test, then the
#        16-frame 160x120 AWB closed loop for 2 scenes (synthetic, indoor1), in parallel (JOBS)
#     2. scripts/awb_loop_twin.py: twin loop, RTL-vs-twin re-check of the dumps,
#        reports/awb_convergence.csv, reports/gates/awb_loop.json,
#        docs/img/awb_convergence.png, docs/img/awb_loop.gif
# Runtime ~2 min wall with JOBS=2 (~0.43 M sim cycles per scene, ~100 s each on a shared 4-vCPU box);
# ~3.5 min with JOBS=1.  Needs build/data (make data) for the Indoor1 crop.
# Intended to be called from `make sim` (integrator: add `$(MAKE) -f mk/awb.mk awb_loop` there).
SHELL := /bin/bash
ROOT  ?= $(CURDIR)
PY    ?= $(ROOT)/.venv/bin/python
JOBS  ?= 2

.PHONY: awb_loop awb_cocotb awb_report ae_loop af_loop

awb_loop:
	@rc=0; \
	$(MAKE) --no-print-directory -f $(ROOT)/mk/awb.mk awb_cocotb || rc=1; \
	$(MAKE) --no-print-directory -f $(ROOT)/mk/awb.mk awb_report || rc=1; \
	exit $$rc

awb_cocotb:
	rm -rf $(ROOT)/build/awb_loop/synthetic $(ROOT)/build/awb_loop/indoor1 $(ROOT)/build/awb_loop/axil_regs
	cd $(ROOT) && $(PY) tb/cocotb/run_cocotb.py all --jobs $(JOBS)

# runs even if the simulation failed: the gate then records FAIL with the reason
awb_report:
	cd $(ROOT) && $(PY) scripts/awb_loop_twin.py

# 3A loop (AE + AWB, stretch goal): cocotb closed loop on isp_top, then twin re-check, gate, figures
ae_loop:
	@rc=0; \
	cd $(ROOT) && $(PY) tb/cocotb/run_cocotb.py ae || rc=1; \
	cd $(ROOT) && $(PY) scripts/ae_loop_twin.py || rc=1; \
	exit $$rc

# full 3A loop (AE + AWB + AF, v1.7): AF convergence study (twin), cocotb closed loop on isp_top,
# twin re-check -> gates af_converge + 3a_full, docs/img/af_*.png, af_focus_pull.gif
af_loop:
	@rc=0; \
	cd $(ROOT) && $(PY) tb/cocotb/run_cocotb.py af || rc=1; \
	cd $(ROOT) && $(PY) scripts/af_loop_twin.py || rc=1; \
	exit $$rc
