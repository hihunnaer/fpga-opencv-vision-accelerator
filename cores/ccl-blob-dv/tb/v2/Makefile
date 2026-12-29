# Verilator builds of rimg_top (v2.0) + tb/v2/harness_rimg.cpp.
#   make -C tb/v2 build MDIR=build/vl_rimg [ASSERT=1] [COVERAGE=1] [RINGS=32 COLS=1024 MAXL=1024 ROMDIR=rom_32x1024]
#        [CORE_SRC=path/to/cca_link_core.sv] [FE_SRC=path/to/rimg_fe.sv] [TOP_SRC=path/to/rimg_top.sv]
#        [REGS_SRC=path/to/rimg_regs.sv]   (mutation campaign)
# One build job (-j 1): the machine is shared (see STATUS.md).
ROOT     := $(abspath $(dir $(lastword $(MAKEFILE_LIST)))/../..)
RINGS    ?= 32
COLS     ?= 1024
MAXL     ?= 1024
ROMDIR   ?= rom_$(RINGS)x$(COLS)
CORE_SRC ?= $(ROOT)/rtl/v2/cca_link_core.sv
FE_SRC   ?= $(ROOT)/rtl/v2/rimg_fe.sv
TOP_SRC  ?= $(ROOT)/rtl/v2/rimg_top.sv
REGS_SRC ?= $(ROOT)/rtl/v2/rimg_regs.sv
JOBS     ?= 1
MDIR     ?= build/vl_rimg
OUT      := $(abspath $(if $(filter /%,$(MDIR)),$(MDIR),$(ROOT)/$(MDIR)))
V2_RTL   := $(ROOT)/rtl/sdp_ram.sv $(ROOT)/rtl/axis_skid.sv $(ROOT)/rtl/v2/$(ROMDIR)/rimg_ring_rom.sv \
            $(ROOT)/rtl/v2/$(ROMDIR)/rimg_az_rom.sv $(ROOT)/rtl/v2/$(ROMDIR)/rimg_aup_rom.sv $(FE_SRC) $(CORE_SRC) $(REGS_SRC) \
            $(TOP_SRC)
VFLAGS   := --cc --exe --build -O3 --x-assign fast --x-initial fast -Wno-fatal --top-module rimg_top -j $(JOBS) \
            $(if $(filter 1,$(ASSERT)),--assert $(ROOT)/tb/sva/rimg_core_sva.sv $(ROOT)/tb/sva/rimg_sva.sv) \
            $(if $(filter 1,$(COVERAGE)),--coverage-line --coverage-toggle --coverage-user) $(EXTRA_VFLAGS)
.PHONY: build
build:
	@mkdir -p $(OUT)
	verilator $(VFLAGS) -Mdir $(OUT) -GRINGS=$(RINGS) -GCOLS=$(COLS) -GMAX_LABELS=$(MAXL) $(EXTRA_G) $(V2_RTL) \
	  $(ROOT)/tb/v2/harness_rimg.cpp -o harness -CFLAGS "-std=c++17 -O2" >$(OUT)/build.log 2>&1 || (tail -30 $(OUT)/build.log; exit 1)
	@echo "built $(OUT)/harness"
