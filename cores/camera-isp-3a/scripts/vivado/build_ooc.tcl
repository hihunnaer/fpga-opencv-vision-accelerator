# =============================================================================
#  NOT RUN — 尚未執行，需在 Vivado host (Vivado 2024.1) 上跑.
#  This script has never been executed; no number in this repository comes
#  from it. All PPA numbers in reports/ are from Yosys + nextpnr-ecp5.
# =============================================================================
# Out-of-context synthesis + implementation of isp_top on xc7z020clg400-1.
# Usage (from the repo root):
#   vivado -mode batch -source scripts/vivado/build_ooc.tcl -tclargs 148.5
#   vivado -mode batch -source scripts/vivado/build_ooc.tcl -tclargs 74.25
set freq_mhz [expr {[llength $argv] > 0 ? [lindex $argv 0] : 148.5}]
set part xc7z020clg400-1
set top  isp_top
set out  build/vivado/ooc_${freq_mhz}MHz
file mkdir $out

create_project -in_memory -part $part
set_property include_dirs [list [file normalize rtl]] [current_fileset]
foreach f [glob rtl/*.sv] {
    if {[file tail $f] ne "pnr_wrapper.sv"} { read_verilog -sv $f }
}
synth_design -top $top -part $part -mode out_of_context -flatten_hierarchy rebuilt \
             -include_dirs [file normalize rtl]

set period [expr {1000.0 / $freq_mhz}]
create_clock -name clk -period $period [get_ports clk]
# OOC: constrain I/O relative to clk with 20 % budget each side
set_input_delay  -clock clk [expr {0.2 * $period}] [get_ports -filter {DIRECTION == IN && NAME != clk}]
set_output_delay -clock clk [expr {0.2 * $period}] [get_ports -filter {DIRECTION == OUT}]

opt_design
place_design
phys_opt_design
route_design

report_utilization    -file $out/utilization.rpt
report_utilization    -hierarchical -file $out/utilization_hier.rpt
report_timing_summary -max_paths 20 -file $out/timing_summary.rpt
report_power          -file $out/power.rpt
report_ram_utilization -file $out/ram.rpt
write_checkpoint -force $out/${top}_routed.dcp
puts "DONE: reports in $out (WNS: [get_property SLACK [get_timing_paths -max_paths 1 -nworst 1 -setup]])"
