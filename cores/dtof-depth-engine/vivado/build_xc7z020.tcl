# =============================================================================
#  NOT RUN — 尚未執行。This script has NOT been executed (no Vivado in the build
#  container). Run it on a machine with Vivado 2024.1 (not tested):
#     vivado -mode batch -source vivado/build_xc7z020.tcl
#  Results land in build/vivado/. Do not quote numbers from it until it has run.
# =============================================================================
set root   [file normalize [file dirname [info script]]/..]
set outdir $root/build/vivado
file mkdir $outdir
set part xc7z020clg400-1

foreach f [glob $root/rtl/*.sv] { read_verilog -sv $f }
# clock-only constraint (no board): 100 MHz target, also try 150 by editing PERIOD
set xdc $outdir/clock.xdc
set fh [open $xdc w]
puts $fh "create_clock -period 10.000 -name clk \[get_ports clk\]"
puts $fh "set_property HD.CLK_SRC BUFGCTRL_X0Y0 \[get_ports clk\]"
close $fh
read_xdc $xdc

# Out-of-context so the few wrapper pins need no LOC constraints
synth_design -top pnr_wrapper -part $part -mode out_of_context -flatten_hierarchy rebuilt
report_utilization    -file $outdir/post_synth_util.rpt
opt_design
place_design
phys_opt_design
route_design
report_utilization    -file $outdir/post_route_util.rpt
report_utilization -hierarchical -file $outdir/post_route_util_hier.rpt
report_timing_summary -max_paths 10 -file $outdir/post_route_timing.rpt
report_ram_utilization -file $outdir/post_route_ram.rpt
write_checkpoint -force $outdir/pnr_wrapper_routed.dcp
puts "DONE: see $outdir/*.rpt (compare BRAM18/DSP48 with ECP5 DP16KD/MULT18X18D in reports/ppa_ecp5.md)"
