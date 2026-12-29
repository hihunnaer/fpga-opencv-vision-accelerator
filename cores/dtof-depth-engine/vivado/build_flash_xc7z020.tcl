# =============================================================================
#  NOT RUN — 尚未執行。This script has NOT been executed (no Vivado in the build
#  container). Run it on a machine with Vivado 2024.1 (not tested):
#     vivado -mode batch -source vivado/build_flash_xc7z020.tcl -tclargs 4
#  Results land in build/vivado_flash<P>/. Do not quote numbers from it until it has run.
#  The xc7z020 numbers in reports/ppa_flash.md are an analytical ESTIMATE (scripts/pnr_flash.py),
#  this script is how to check them (compare report_ram_utilization with "RAMB18 = 3 x P").
# =============================================================================
set P [expr {[llength $argv] > 0 ? [lindex $argv 0] : 4}]
set root   [file normalize [file dirname [info script]]/..]
set outdir $root/build/vivado_flash$P
file mkdir $outdir
set part xc7z020clg400-1

foreach f [glob $root/rtl/*.sv] { read_verilog -sv $f }
set xdc $outdir/clock.xdc
set fh [open $xdc w]
puts $fh "create_clock -period 10.000 -name clk \[get_ports clk\]"
close $fh
read_xdc $xdc

synth_design -top pnr_flash_wrapper -part $part -mode out_of_context -flatten_hierarchy rebuilt \
  -generic FLASH_P=$P
report_utilization    -file $outdir/post_synth_util.rpt
opt_design
place_design
route_design
report_utilization    -file $outdir/post_route_util.rpt
report_ram_utilization -file $outdir/post_route_ram.rpt
report_timing_summary -max_paths 10 -file $outdir/post_route_timing.rpt
puts "DONE: see $outdir/*.rpt (RAMB18/RAMB36 vs the estimate in reports/ppa_flash.md)"
