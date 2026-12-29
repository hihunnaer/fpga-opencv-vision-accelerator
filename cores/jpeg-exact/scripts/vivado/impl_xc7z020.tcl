################################################################################
##  NOT RUN - to be executed on a Vivado host (Vivado 2024.1); not executed in this project
##
##  Usage (from the repository root):
##    vivado -mode batch -source scripts/vivado/impl_xc7z020.tcl [-tclargs <out_dir>]
##
##  Non-project, out-of-context implementation of jpeg_enc_top on xc7z020clg400-1 at two
##  clock targets: 148.5 MHz (6.734 ns, 1080p60 pixel clock) and 74.25 MHz (13.468 ns,
##  720p60 / 1080p30). Reports per run go to <out_dir>/<run>/ (default build/vivado/).
##
##  What to look at in the results:
##    * utilization.rpt: DSP48E1 count. The 2 x 12 islow DCT constant multipliers (dct1d.sv),
##      the 7 colour-conversion multipliers (rgb2ycc.sv) and the 16x16 reciprocal multiply in
##      the quantizer (quantizer.sv) should all map to DSP48E1 (expect ~32). If any of them
##      are built from LUTs, check the operand widths Vivado sees (dct1d declares 32-bit
##      operands and relies on width reduction).
##    * utilization.rpt: RAMB36/RAMB18 for the strip buffer (32768 x 24), the output FIFO
##      (2048 x 9), the header and reciprocal ROMs; LUTRAM for trow / zmem / fq.
##    * timing_summary.rpt: WNS/TNS at each target; the post-route Fmax estimate is
##      1000 / (period - WNS) MHz.
##    * power.rpt: vectorless estimate (default 12.5 % toggle) - indicative only.
################################################################################

set script_dir [file dirname [file normalize [info script]]]
set root       [file normalize [file join $script_dir .. ..]]
set out_dir    [file join $root build vivado]
if {[llength $argv] >= 1} { set out_dir [file normalize [lindex $argv 0]] }

set part   xc7z020clg400-1
set top    jpeg_enc_top
set rtl    [file join $root rtl]

# RTL sources: every rtl/*.sv except the ECP5-only P&R harness.
set srcs {}
foreach f [lsort [glob -directory $rtl *.sv]] {
  if {[file tail $f] ne "pnr_wrapper.sv"} { lappend srcs $f }
}

# name  period_ns
set runs {
  {clk148m5 6.734}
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
  set_property include_dirs [list $rtl [file join $rtl gen]] [current_fileset]

  synth_design -mode out_of_context -part $part -top $top \
               -include_dirs [list $rtl [file join $rtl gen]] \
               -flatten_hierarchy rebuilt -directive Default

  # Out-of-context: a single clock on port clk; I/O delays are left unconstrained so the
  # report covers the internal register-to-register paths only.
  create_clock -name clk -period $period [get_ports clk]
  set_property HD.CLK_SRC BUFGCTRL_X0Y0 [get_ports clk]

  report_utilization -file [file join $rdir post_synth_utilization.rpt]
  write_checkpoint -force [file join $rdir post_synth.dcp]

  opt_design
  place_design
  phys_opt_design
  route_design

  write_checkpoint -force [file join $rdir post_route.dcp]
  # Check that the DCT constant multipliers and the quantizer reciprocal multiply map to
  # DSP48E1 (section "DSP" of this report), and where the BRAM/LUTRAM went.
  report_utilization                  -file [file join $rdir utilization.rpt]
  report_utilization -hierarchical    -file [file join $rdir utilization_hier.rpt]
  report_timing_summary -max_paths 20 -report_unconstrained \
                                      -file [file join $rdir timing_summary.rpt]
  report_timing -max_paths 20 -sort_by group -nworst 1 \
                                      -file [file join $rdir timing_worst.rpt]
  report_clock_utilization            -file [file join $rdir clock_utilization.rpt]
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
