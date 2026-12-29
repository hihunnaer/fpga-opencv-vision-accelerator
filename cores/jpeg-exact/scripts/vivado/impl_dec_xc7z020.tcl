################################################################################
##  NOT RUN - to be executed on a Vivado host (Vivado 2024.1); not executed in this project
##
##  Usage (from the repository root):
##    vivado -mode batch -source scripts/vivado/impl_dec_xc7z020.tcl [-tclargs <out_dir>]
##
##  Non-project, out-of-context implementation of the v3.0 decoder jpeg_dec_top on
##  xc7z020clg400-1 at 100 MHz (10 ns) and 74.25 MHz (13.468 ns). Reports per run go to
##  <out_dir>/<run>/ (default build/vivado_dec/).
##
##  What to look at in the results:
##    * utilization.rpt, RAMB36/RAMB18: the Y strips (3 x 16 lines x 2048 x 8 = 98304 x 8),
##      the Cb/Cr strips (2 x 65536 x 8) and the upsampler row buffer (4096 x 16) should
##      be BRAM, about 46 RAMB36 equivalents. HUFFVAL (1024 x 11) and the quantisation tables
##      (256 x 8) are written as asynchronous-read arrays and should become LUTRAM.
##    * utilization.rpt, DSP48E1: 2 x 12 islow IDCT constant multipliers (idct1d.sv,
##      40-bit products from 18- to 20-bit operands), the dequantiser (16 x 8) and the
##      colour-conversion products. If the 40-bit products are split into several DSPs or
##      built from LUTs, check the operand widths.
##    * timing_summary.rpt: WNS at each target; Fmax estimate = 1000 / (period - WNS) MHz.
##      On ECP5-85 (speed 6) the same RTL closes at 54-58 MHz (reports/dec/ppa.md); the
##      critical paths there are the Huffman phase-A table compare and the 4:2:0 filter.
################################################################################

set script_dir [file dirname [file normalize [info script]]]
set root       [file normalize [file join $script_dir .. ..]]
set out_dir    [file join $root build vivado_dec]
if {[llength $argv] >= 1} { set out_dir [file normalize [lindex $argv 0]] }

set part   xc7z020clg400-1
set top    jpeg_dec_top
set rtl    [file join $root rtl]

# RTL sources: rtl/dec/*.sv except the ECP5-only P&R harness, plus the shared skid buffer.
set srcs [list [file join $rtl skid_buf.sv]]
foreach f [lsort [glob -directory [file join $rtl dec] *.sv]] {
  if {[file tail $f] ne "dec_pnr_wrapper.sv"} { lappend srcs $f }
}
set incs [list $rtl [file join $rtl gen] [file join $rtl dec]]

# name  period_ns
set runs {
  {clk100 10.0}
  {clk74m25 13.468}
}

foreach run $runs {
  lassign $run name period
  set rdir [file join $out_dir $name]
  file mkdir $rdir
  puts "=== run $name: period $period ns ($rdir)"

  close_project -quiet
  create_project -in_memory -part $part
  set_property source_mgmt_mode None [current_project]

  read_verilog -sv $srcs
  set_property include_dirs $incs [current_fileset]

  synth_design -mode out_of_context -part $part -top $top -include_dirs $incs \
               -flatten_hierarchy rebuilt -directive Default

  create_clock -name clk -period $period [get_ports clk]
  set_property HD.CLK_SRC BUFGCTRL_X0Y0 [get_ports clk]

  report_utilization -file [file join $rdir post_synth_utilization.rpt]
  write_checkpoint -force [file join $rdir post_synth.dcp]

  opt_design
  place_design
  phys_opt_design
  route_design

  write_checkpoint -force [file join $rdir post_route.dcp]
  report_utilization                  -file [file join $rdir utilization.rpt]
  report_utilization -hierarchical    -file [file join $rdir utilization_hier.rpt]
  report_timing_summary -max_paths 20 -report_unconstrained \
                                      -file [file join $rdir timing_summary.rpt]
  report_timing -max_paths 20 -sort_by group -nworst 1 \
                                      -file [file join $rdir timing_worst.rpt]
  report_power                        -file [file join $rdir power.rpt]
  report_drc                          -file [file join $rdir drc.rpt]

  set wns [get_property SLACK [get_timing_paths -max_paths 1 -nworst 1 -setup]]
  set fmax [expr {1000.0 / ($period - $wns)}]
  set fh [open [file join $rdir summary.txt] w]
  puts $fh "run $name period_ns $period wns_ns $wns fmax_mhz [format %.2f $fmax]"
  close $fh
  puts "=== $name: WNS $wns ns, estimated Fmax [format %.2f $fmax] MHz"
}
close_project -quiet
puts "done: reports in $out_dir"
