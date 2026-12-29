# Builds the file-driven Verilator harness for jpeg_enc_top.
#   make -C tb/verilator            -> build/verilator/Vjpeg_enc_top
#   make -C tb/verilator coverage   -> build/verilator_cov/Vjpeg_enc_top (--coverage)
#   make -C tb/verilator RTL_DIR=/path/to/stub   (build against another RTL directory)
# Decoder (docs/dec_spec.md), harness tb/verilator/dec_harness.cpp:
#   make -C tb/verilator dec        -> build/verilator_dec/Vjpeg_dec_top
#   make -C tb/verilator dec_cov    -> build/verilator_dec_cov/Vjpeg_dec_top (--coverage-line)
#   make -C tb/verilator dec RTL_DEC="/path/stub/*.sv"   (build against other decoder sources)
# Modules the decoder instantiates from shared rtl/ files are found through -y (file name = module).
ROOT      := $(abspath $(dir $(lastword $(MAKEFILE_LIST)))/../..)
RTL_DIR   ?= $(ROOT)/rtl
RTL       := $(wildcard $(RTL_DIR)/*.sv)
HARNESS   := $(ROOT)/tb/verilator/harness.cpp
JOBS      ?= 4
VFLAGS    := --cc --exe --build -O3 --x-assign fast -Wno-fatal \
             --top-module jpeg_enc_top -I$(RTL_DIR) -I$(RTL_DIR)/gen -j $(JOBS) \
             -CFLAGS -O2

BUILD     := $(ROOT)/build/verilator
BUILD_COV := $(ROOT)/build/verilator_cov
DEPS      := $(RTL) $(wildcard $(RTL_DIR)/gen/*.svh) $(HARNESS)

all: $(BUILD)/Vjpeg_enc_top
coverage: $(BUILD_COV)/Vjpeg_enc_top

$(BUILD)/Vjpeg_enc_top: $(DEPS)
	@test -n "$(RTL)" || (echo "no RTL in $(RTL_DIR)"; exit 1)
	@mkdir -p $(BUILD)/obj
	verilator $(VFLAGS) -Mdir $(BUILD)/obj $(RTL) $(HARNESS) -o $@

$(BUILD_COV)/Vjpeg_enc_top: $(DEPS)
	@test -n "$(RTL)" || (echo "no RTL in $(RTL_DIR)"; exit 1)
	@mkdir -p $(BUILD_COV)/obj
	verilator $(VFLAGS) --coverage-line -Mdir $(BUILD_COV)/obj $(RTL) $(HARNESS) -o $@

clean:
	rm -rf $(BUILD) $(BUILD_COV) $(BUILD_DEC) $(BUILD_DEC_COV)

# ---------------------------------------------------------------------------
# decoder
RTL_DEC     ?= $(wildcard $(ROOT)/rtl/dec/*.sv)
RTL_DEC_EXTRA ?=
DEC_HARNESS := $(ROOT)/tb/verilator/dec_harness.cpp
DEC_VFLAGS  := --cc --exe --build -O3 --x-assign fast -Wno-fatal \
               --top-module jpeg_dec_top -I$(ROOT)/rtl -I$(ROOT)/rtl/dec -I$(ROOT)/rtl/gen \
               -y $(ROOT)/rtl/dec -y $(ROOT)/rtl -j $(JOBS) -CFLAGS -O2
BUILD_DEC     := $(ROOT)/build/verilator_dec
BUILD_DEC_COV := $(ROOT)/build/verilator_dec_cov
DEC_SRCS    := $(RTL_DEC) $(RTL_DEC_EXTRA)
DEC_DEPS    := $(DEC_SRCS) $(wildcard $(ROOT)/rtl/dec/*.svh $(ROOT)/rtl/gen/*.svh $(ROOT)/rtl/*.sv) $(DEC_HARNESS)

dec: $(BUILD_DEC)/Vjpeg_dec_top
dec_cov: $(BUILD_DEC_COV)/Vjpeg_dec_top

$(BUILD_DEC)/Vjpeg_dec_top: $(DEC_DEPS)
	@test -n "$(strip $(DEC_SRCS))" || (echo "no decoder RTL (rtl/dec/*.sv)"; exit 1)
	@mkdir -p $(BUILD_DEC)/obj
	verilator $(DEC_VFLAGS) -Mdir $(BUILD_DEC)/obj $(DEC_SRCS) $(DEC_HARNESS) -o $@

$(BUILD_DEC_COV)/Vjpeg_dec_top: $(DEC_DEPS)
	@test -n "$(strip $(DEC_SRCS))" || (echo "no decoder RTL (rtl/dec/*.sv)"; exit 1)
	@mkdir -p $(BUILD_DEC_COV)/obj
	verilator $(DEC_VFLAGS) --coverage-line -Mdir $(BUILD_DEC_COV)/obj $(DEC_SRCS) $(DEC_HARNESS) -o $@

.PHONY: all coverage clean dec dec_cov

# ---------------------------------------------------------------------------
# v4.0 optimized-Huffman table generator alone (gate G2): build/verilator_opt/Vhuff_opt
OPT_HARNESS := $(ROOT)/tb/verilator/opt_harness.cpp
BUILD_OPT   := $(ROOT)/build/verilator_opt
opt: $(BUILD_OPT)/Vhuff_opt
$(BUILD_OPT)/Vhuff_opt: $(ROOT)/rtl/huff_opt.sv $(OPT_HARNESS)
	@mkdir -p $(BUILD_OPT)/obj
	verilator --cc --exe --build -O3 --x-assign fast -Wno-fatal --top-module huff_opt -j $(JOBS) \
	  -CFLAGS -O2 -Mdir $(BUILD_OPT)/obj $(ROOT)/rtl/huff_opt.sv $(OPT_HARNESS) -o $@
.PHONY: opt

# ---------------------------------------------------------------------------
# v4.1: encoder with a large progressive coefficient buffer (simulation only, for the EOBRUN
# 0x7FFF stress frames): build/verilator_pbig/Vjpeg_enc_top
BUILD_PBIG := $(ROOT)/build/verilator_pbig
pbig: $(BUILD_PBIG)/Vjpeg_enc_top
$(BUILD_PBIG)/Vjpeg_enc_top: $(DEPS)
	@mkdir -p $(BUILD_PBIG)/obj
	verilator $(VFLAGS) -GPROG_CAPB=40000 -GPROG_AW=22 -Mdir $(BUILD_PBIG)/obj $(RTL) $(HARNESS) -o $@
.PHONY: pbig
