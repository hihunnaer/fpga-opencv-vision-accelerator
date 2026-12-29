# Lint: Verilator -Wall on every RTL top (with and without SIM_ASSERT), plus a Yosys 0.33
# `read_verilog -sv` + `synth -top dtof_top` smoke check (and parse of pnr_wrapper).
LINT_RTL  := $(sort $(wildcard rtl/*.sv))
LINT_TOPS := dtof_top pnr_wrapper axil_regs peak_unit frac_div dtof_fifo hist_unit coates_unit coates_ln_rom \
             fourier_unit fourier_rom fourier_drom hist_unit4 peak_unit4 frac_divp scan_gb14

.PHONY: lint lint_verilator lint_yosys lint_coates_lut lint_fourier_lut
lint: lint_coates_lut lint_fourier_lut lint_verilator lint_yosys
	@mkdir -p reports/json && echo '{"pass": true, "verilator_wall": "clean", "yosys": "clean"}' > reports/json/lint.json

# the committed Coates ln ROM must be exactly what the shared generator (golden/coates_lut.py) writes
lint_coates_lut:
	$(PY) golden/coates_lut.py --check rtl/coates_ln_rom.sv

# the committed Fourier cosine ROM must be exactly what golden/fourier_lut.py writes
lint_fourier_lut:
	$(PY) golden/fourier_lut.py --check rtl

lint_verilator:
	@mkdir -p $(BUILD)/lint
	@set -e; for t in $(LINT_TOPS); do \
	  for d in "" "-DSIM_ASSERT"; do \
	    echo "verilator --lint-only -Wall $$d --top-module $$t"; \
	    verilator --lint-only -Wall $$d -Irtl --top-module $$t $(LINT_RTL); \
	  done; \
	done
	@set -e; for t in dtof_top pnr_wrapper axil_regs; do for d in "" "-DSIM_ASSERT"; do \
	    echo "verilator --lint-only -Wall $$d -GCOATES_P=0 --top-module $$t"; \
	    verilator --lint-only -Wall $$d -GCOATES_P=0 -Irtl --top-module $$t $(LINT_RTL); \
	  done; done
	@set -e; for t in dtof_top pnr_wrapper axil_regs; do for g in "-GFOURIER_P=1" "-GFOURIER_P=1 -GCOATES_P=0"; do \
	  for d in "" "-DSIM_ASSERT"; do \
	    echo "verilator --lint-only -Wall $$d $$g --top-module $$t"; \
	    verilator --lint-only -Wall $$d $$g -Irtl --top-module $$t $(LINT_RTL); \
	  done; done; done
	@set -e; for t in dtof_top pnr_wrapper axil_regs; do \
	  for g in "-GBPC_P=4 -GTOP2_P=1 -GCOATES_P=0" "-GBPC_P=4 -GTOP2_P=0 -GCOATES_P=0" "-GTOP2_P=1" "-GTOP2_P=1 -GCOATES_P=0"; do \
	  for d in "" "-DSIM_ASSERT"; do \
	    echo "verilator --lint-only -Wall $$d $$g --top-module $$t"; \
	    verilator --lint-only -Wall $$d $$g -Irtl --top-module $$t $(LINT_RTL); \
	  done; done; done
	@set -e; for d in "" "-DSIM_ASSERT"; do \
	  echo "verilator --lint-only -Wall $$d -GTOP2_P=1 --top-module peak_unit4"; \
	  verilator --lint-only -Wall $$d -GTOP2_P=1 -Irtl --top-module peak_unit4 $(LINT_RTL); done
	@echo "lint: verilator -Wall clean"

lint_yosys:
	@mkdir -p $(BUILD)/lint
	yosys -q -l $(BUILD)/lint/yosys_synth.log -p 'read_verilog -sv $(LINT_RTL); synth -top dtof_top; stat' \
	  > /dev/null
	yosys -q -l $(BUILD)/lint/yosys_wrapper.log -p 'read_verilog -sv $(LINT_RTL); hierarchy -check -top pnr_wrapper' \
	  > /dev/null
	yosys -q -l $(BUILD)/lint/yosys_synth_fourier.log -p 'read_verilog -sv $(LINT_RTL); chparam -set FOURIER_P 1 dtof_top; synth -top dtof_top; stat' \
	  > /dev/null
	yosys -q -l $(BUILD)/lint/yosys_synth_x4.log -p 'read_verilog -sv $(LINT_RTL); chparam -set BPC_P 4 -set TOP2_P 1 -set COATES_P 0 dtof_top; synth -top dtof_top; stat' \
	  > /dev/null
	yosys -q -l $(BUILD)/lint/yosys_synth_t2.log -p 'read_verilog -sv $(LINT_RTL); chparam -set TOP2_P 1 dtof_top; synth -top dtof_top; stat' \
	  > /dev/null
	@! grep -i "warning" $(BUILD)/lint/yosys_synth_x4.log $(BUILD)/lint/yosys_synth_t2.log | grep -v -i "network is combinational\|replacing memory\|is used but has no driver.*unused\|warnings: [0-9]* unique messages" \
	  || { echo "lint: yosys warnings (see $(BUILD)/lint/yosys_synth_{x4,t2}.log)"; exit 1; }
	@! grep -i "warning" $(BUILD)/lint/yosys_synth_fourier.log | grep -v -i "network is combinational\|replacing memory\|is used but has no driver.*unused\|warnings: [0-9]* unique messages" \
	  || { echo "lint: yosys warnings (see $(BUILD)/lint/yosys_synth_fourier.log)"; exit 1; }
	@! grep -i "warning" $(BUILD)/lint/yosys_synth.log | grep -v -i "network is combinational\|replacing memory\|is used but has no driver.*unused\|warnings: [0-9]* unique messages" \
	  || { echo "lint: yosys warnings (see $(BUILD)/lint/yosys_synth.log)"; exit 1; }
	@echo "lint: yosys read_verilog -sv + synth -top dtof_top OK"
