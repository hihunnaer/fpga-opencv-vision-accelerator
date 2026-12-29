# Verilator builds of ccl_top + the C++ harness, and the stand-alone BFS gate tool.
#
#   make -C tb/verilator product            # build/vl_product/harness  (MAX_LABELS=4096, MAX_W=1024)
#   make -C tb/verilator cov                # build/vl_cov/harness      (MAX_LABELS=256, MAX_W=1024, line+toggle cov)
#   make -C tb/verilator bfs_gate           # build/bfs_gate
#   make -C tb/verilator custom MDIR=build/vl_x HMAX_LABELS=16 HMAX_W=8   # any MAX_LABELS/MAX_W (MDIR rel. to repo root)
# Knobs:
#   COVERAGE=1   add --coverage-line --coverage-toggle (harness writes coverage.dat at exit, see --cov-file)
#                (product build then goes to build/vl_product_cov)
#   ASSERT=1     add --assert and tb/sva/ccl_sva.sv (if it exists)
#   EXTRA_V=...  extra verilog files; EXTRA_G=... extra -G parameters; EXTRA_VFLAGS=... extra verilator flags
#   RTL_FILES=.. override the RTL source list (default rtl/*.sv)
#   JOBS=4       parallel C++ compile jobs

ROOT      := $(abspath $(dir $(lastword $(MAKEFILE_LIST)))/../..)
TBDIR     := $(ROOT)/tb/verilator
BUILD     := $(ROOT)/build
RTL_FILES ?= $(sort $(wildcard $(ROOT)/rtl/*.sv) $(wildcard $(ROOT)/rtl/*.v))
SVA_FILE  := $(ROOT)/tb/sva/ccl_sva.sv
JOBS      ?= 4
TOP       ?= ccl_top
CXX       ?= g++

HARNESS_SRC := $(TBDIR)/harness.cpp $(TBDIR)/bfs_oracle.cpp
HARNESS_HDR := $(TBDIR)/bfs_oracle.h $(TBDIR)/pixproc.h $(TBDIR)/frameio.h

VFLAGS := --cc --exe --build -O3 --x-assign fast --x-initial fast -Wno-fatal \
          --top-module $(TOP) -j $(JOBS) $(EXTRA_VFLAGS)
ifeq ($(COVERAGE),1)
  VFLAGS += --coverage-line --coverage-toggle
  COVSUF := _cov
endif
ifeq ($(ASSERT),1)
  VFLAGS += --assert
  EXTRA_V += $(wildcard $(SVA_FILE))
endif

# $(1)=mdir $(2)=MAX_LABELS $(3)=MAX_W $(4)=extra verilator flags
define VL_BUILD
	@mkdir -p $(1)
	verilator $(VFLAGS) $(4) -Mdir $(1) -GMAX_LABELS=$(2) -GMAX_W=$(3) $(EXTRA_G) \
	  $(RTL_FILES) $(EXTRA_V) $(HARNESS_SRC) -o harness \
	  -CFLAGS "-std=c++17 -O2 -I$(TBDIR) -DHARNESS_MAX_LABELS=$(2) -DHARNESS_MAX_W=$(3)"
	@echo "built $(1)/harness"
endef

.PHONY: all product cov custom bfs_gate clean rc rle
all: bfs_gate product

product: $(HARNESS_SRC) $(HARNESS_HDR)
	$(call VL_BUILD,$(BUILD)/vl_product$(COVSUF),4096,1024,)

cov: $(HARNESS_SRC) $(HARNESS_HDR)
	$(call VL_BUILD,$(BUILD)/vl_cov,256,1024,$(if $(filter 1,$(COVERAGE)),,--coverage-line --coverage-toggle))

MDIR        ?= $(BUILD)/vl_custom
HMAX_LABELS ?= 4096
HMAX_W      ?= 1024
custom: $(HARNESS_SRC) $(HARNESS_HDR)
	$(call VL_BUILD,$(abspath $(if $(filter /%,$(MDIR)),$(MDIR),$(ROOT)/$(MDIR))),$(HMAX_LABELS),$(HMAX_W),$(GPARAMS))

# ---- label-recycling variant: ccl_top_rc + harness_rc.cpp (+ tb/sva/ccl_sva_rc.sv with ASSERT=1)
#   make -C tb/verilator rc MDIR=build/vl_rc HMAX_LABELS=1024 HMAX_W=1024 [HCAP=n] [ASSERT=1] [COVERAGE=1]
RC_RTL   := $(addprefix $(ROOT)/rtl/,sdp_ram.sv axis_skid.sv frame_guard.sv morph_open3.sv record_fifo.sv \
              axil_regs_rc.sv cca_core_rc.sv ccl_top_rc.sv)
RC_SRC   := $(TBDIR)/harness_rc.cpp $(TBDIR)/bfs_oracle.cpp
HCAP     ?= $(shell echo $$(($(HMAX_LABELS) - 1)))
RC_FLAGS := --cc --exe --build -O3 --x-assign fast --x-initial fast -Wno-fatal --top-module ccl_top_rc -j $(JOBS) \
            $(if $(filter 1,$(ASSERT)),--assert $(ROOT)/tb/sva/ccl_sva_rc.sv) \
            $(if $(filter 1,$(COVERAGE)),--coverage-line --coverage-toggle --coverage-user) $(EXTRA_VFLAGS)
rc: $(RC_SRC) $(HARNESS_HDR)
	@mkdir -p $(abspath $(if $(filter /%,$(MDIR)),$(MDIR),$(ROOT)/$(MDIR)))
	verilator $(RC_FLAGS) -Mdir $(abspath $(if $(filter /%,$(MDIR)),$(MDIR),$(ROOT)/$(MDIR))) \
	  -GMAX_LABELS=$(HMAX_LABELS) -GMAX_W=$(HMAX_W) -GLABEL_CAP=$(HCAP) $(RC_RTL) $(RC_SRC) -o harness \
	  -CFLAGS "-std=c++17 -O2 -I$(TBDIR) -DHARNESS_MAX_LABELS=$(HMAX_LABELS) -DHARNESS_MAX_W=$(HMAX_W) -DHARNESS_LABEL_CAP=$(HCAP)"
	@echo "built $(MDIR)/harness"

# ---- 2 px/clk run-length variant: rle_top + harness_rle.cpp (+ tb/sva/rle_sva.sv with ASSERT=1)
#   make -C tb/verilator rle MDIR=build/vl_rle HMAX_LABELS=4096 HMAX_W=1024 [RUN_AW=9] [ASSERT=1] [COVERAGE=1]
RLE_RTL   := $(addprefix $(ROOT)/rtl/,sdp_ram.sv axis_skid.sv record_fifo.sv fwft_fifo.sv eof_scanner.sv axil_regs.sv \
               rle/rle_guard.sv rle/rle_runs.sv rle/cca_rle_core.sv rle/rle_top.sv)
RLE_SRC   := $(TBDIR)/harness_rle.cpp $(TBDIR)/bfs_oracle.cpp
RUN_AW    ?= 9
RLE_FLAGS := --cc --exe --build -O3 --x-assign fast --x-initial fast -Wno-fatal --top-module rle_top -j $(JOBS) \
             $(if $(filter 1,$(ASSERT)),--assert $(ROOT)/tb/sva/rle_sva.sv) \
             $(if $(filter 1,$(COVERAGE)),--coverage-line --coverage-toggle --coverage-user) $(EXTRA_VFLAGS)
RLE_MDIR   = $(abspath $(if $(filter /%,$(MDIR)),$(MDIR),$(ROOT)/$(MDIR)))
rle: $(RLE_SRC) $(HARNESS_HDR)
	@mkdir -p $(RLE_MDIR)
	verilator $(RLE_FLAGS) -Mdir $(RLE_MDIR) -GMAX_LABELS=$(HMAX_LABELS) -GMAX_W=$(HMAX_W) -GRUN_AW=$(RUN_AW) \
	  $(RLE_RTL) $(RLE_SRC) -o harness \
	  -CFLAGS "-std=c++17 -O2 -I$(TBDIR) -DHARNESS_MAX_LABELS=$(HMAX_LABELS) -DHARNESS_MAX_W=$(HMAX_W)"
	@echo "built $(MDIR)/harness"

bfs_gate: $(BUILD)/bfs_gate
$(BUILD)/bfs_gate: $(TBDIR)/bfs_gate.cpp $(TBDIR)/bfs_oracle.cpp $(HARNESS_HDR)
	@mkdir -p $(BUILD)
	$(CXX) -std=c++17 -O2 -Wall -o $@ $(TBDIR)/bfs_gate.cpp $(TBDIR)/bfs_oracle.cpp

clean:
	rm -rf $(BUILD)/vl_product $(BUILD)/vl_product_cov $(BUILD)/vl_cov $(BUILD)/vl_custom $(BUILD)/bfs_gate
