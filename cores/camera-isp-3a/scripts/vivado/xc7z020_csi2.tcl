# =============================================================================================
#  NOT RUN.  Written for a later run on a Vivado host; never executed here,
#  so there are no Vivado numbers anywhere in this repository.  Open tools only were used for
#  every result in the repo (Yosys / nextpnr-ecp5).
# =============================================================================================
# Out-of-context implementation of the CSI-2 receiver + ISP (rtl/pnr_csi2.sv: LFSR stimulus,
# two clocks, the same wrapper the ECP5 gate csi2_pnr uses) on a Zynq-7020 (xc7z020clg484-1,
# the ZC702 part), to compare Fmax / utilization with the ECP5 results in reports/csi2_ppa.md.
#
#   vivado -mode batch -source scripts/vivado/xc7z020_csi2.tcl -tclargs <repo root>
#
# Outputs (build/vivado/): utilization.rpt, timing_summary.rpt, clock_interaction.rpt, post_route.dcp
#
# What it does NOT cover: the D-PHY front end.  7-series devices have no MIPI IOB (AMD PG232 /
# PG202: target HR / HP bank I/O); a real Zynq-7000 receiver needs the external resistor network of
# Xilinx XAPP894 ("D-PHY Solutions", rev 1.0.1) so that the LP (1.2 V single-ended) and HS
# (200 mV differential) signals reach separate FPGA inputs, plus ISERDESE2 1:8 deserializers (or the
# AMD MIPI D-PHY IP, PG202).  See docs/vivado_xc7z020.md.
# =============================================================================================
set root [expr {[llength $argv] > 0 ? [lindex $argv 0] : [pwd]}]
set out  [file join $root build vivado]
file mkdir $out

set part xc7z020clg484-1
set srcs [lsort [glob -nocomplain [file join $root rtl *.sv]]]
# board tops / other wrappers are not part of this build
set srcs [lsearch -all -inline -not -regexp $srcs {pnr_wrapper2?\.sv$|isp2_top\.sv$}]

read_verilog -sv $srcs
set_property include_dirs [list [file join $root rtl]] [current_fileset]
read_xdc [file join $root scripts vivado xc7z020_csi2.xdc]

synth_design -top pnr_csi2 -part $part -mode out_of_context -flatten_hierarchy rebuilt \
    -generic SYNC=0 -generic PHY=0
opt_design
place_design
phys_opt_design
route_design

report_utilization       -file [file join $out utilization.rpt]
report_timing_summary    -max_paths 20 -file [file join $out timing_summary.rpt]
report_clock_interaction -file [file join $out clock_interaction.rpt]
report_cdc               -details -file [file join $out cdc.rpt]
write_checkpoint -force  [file join $out post_route.dcp]

# one-line result for the log
set wns_b [get_property SLACK [get_timing_paths -group byte_clk -max_paths 1]]
set wns_c [get_property SLACK [get_timing_paths -group clk -max_paths 1]]
puts "RESULT part=$part byte_clk_wns=$wns_b clk_wns=$wns_c"
