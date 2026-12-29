################################################################################
##  NOT RUN - to be executed on a Vivado host (Vivado 2024.1); not executed in this project
##
##  Usage (from the repository root, Vitis HLS 2024.1):
##    python scripts/gen_sv_vectors.py --hls        # writes scripts/vitis_hls/dct_quant_vectors.txt
##    vitis_hls -f scripts/vitis_hls/run_hls.tcl
##
##  HLS version of the islow DCT + reciprocal quantizer (dct_quant.cpp) for a later
##  HLS-vs-RTL comparison against rtl/dct2d.sv + rtl/quantizer.sv: csim against the golden
##  vectors, csynth at 148.5 MHz (6.734 ns) on xc7z020clg400-1, RTL cosim, and an
##  out-of-context Vivado implementation via export_design for post-route numbers.
##  Compare: latency/II per 8x8 block (RTL: 1 coefficient/clock, 64 clocks/block), DSP48E1,
##  LUT, FF, BRAM and post-route Fmax with reports/xc7z020_estimate.md and the Vivado run of
##  scripts/vivado/impl_xc7z020.tcl.
##
##  The C++ (not the HLS flow) was checked locally with g++:
##    g++ -O2 -Wall -Wno-unknown-pragmas -Wno-unused-label -Iscripts/vitis_hls scripts/vitis_hls/dct_quant.cpp scripts/vitis_hls/dct_quant_tb.cpp -o build/hls_tb
##    build/hls_tb scripts/vitis_hls/dct_quant_vectors.txt
################################################################################

set here [file dirname [file normalize [info script]]]
set root [file normalize [file join $here .. ..]]
set vec  [file join $here dct_quant_vectors.txt]

open_project -reset [file join $root build vitis_hls dct_quant_prj]
set_top dct_quant
add_files [file join $here dct_quant.cpp] -cflags "-I$here"
add_files -tb [file join $here dct_quant_tb.cpp] -cflags "-I$here"
add_files -tb $vec

open_solution -reset sol_148m5 -flow_target vivado
set_part xc7z020clg400-1
create_clock -period 6.734 -name default
config_compile -pipeline_loops 64

csim_design -argv [file tail $vec]
csynth_design
cosim_design -argv [file tail $vec] -rtl verilog
export_design -flow impl -rtl verilog -format ip_catalog

# second solution at 74.25 MHz
open_solution -reset sol_74m25 -flow_target vivado
set_part xc7z020clg400-1
create_clock -period 13.468 -name default
csynth_design
export_design -flow impl -rtl verilog -format ip_catalog

exit
