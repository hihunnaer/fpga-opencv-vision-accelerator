# =============================================================================
#  streamdet — Vivado synth + impl for xc7z020clg400-1
#  *** 尚未執行 / NOT YET RUN — written in a container without Vivado. ***
#  *** Must be run on a Vivado host (Vivado 2024.1).                    ***
#
#  usage (from the repo root):
#     vivado -mode batch -source vivado/build.tcl -tclargs <F> <MUL>
#        F   : folding factor whose generated top exists in rtl/generated/F<F>/ (2, 4, 8, 16; F=1 unsupported: fold=1)
#              (F=2/F=8 are generated with: make gen GEN_FS=2)
#        MUL : lut  -> int4 x uint8 products as shift-add LUT logic (default RTL)
#              dsp  -> defines SD_MUL_DSP: products written as '*' with (* use_dsp = "yes" *)
#  outputs: build/vivado_F<F>_<MUL>/{utilization.rpt,timing.rpt,power.rpt,summary.csv}
# =============================================================================
set F   [lindex $argv 0]
set MUL [lindex $argv 1]
if {$F eq ""}   { set F 4 }
if {$MUL eq ""} { set MUL lut }
set PART xc7z020clg400-1
set CLK_NS 10.0 ;# 100 MHz target; report WNS and the achieved Fmax
set ROOT [file normalize [file dirname [info script]]/..]
cd $ROOT
set OUT build/vivado_F${F}_${MUL}
file mkdir $OUT

create_project -in_memory -part $PART
set_property target_language Verilog [current_project]
foreach f [glob rtl/*.sv] { read_verilog -sv $f }
read_verilog -sv rtl/generated/F${F}/streamdet_top.sv
set defs {SYNTHESIS}
if {$MUL eq "dsp"} { lappend defs SD_MUL_DSP }

set xdc $OUT/clk.xdc
set fh [open $xdc w]
puts $fh "create_clock -period $CLK_NS -name clk \[get_ports clk\]"
close $fh
read_xdc $xdc

synth_design -top streamdet_top -part $PART -verilog_define $defs -flatten_hierarchy rebuilt
report_utilization -file $OUT/utilization_synth.rpt
opt_design
place_design
phys_opt_design
route_design
report_utilization -file $OUT/utilization.rpt
report_utilization -hierarchical -file $OUT/utilization_hier.rpt
report_timing_summary -max_paths 20 -file $OUT/timing.rpt
report_power -file $OUT/power.rpt

set wns [get_property SLACK [get_timing_paths -max_paths 1 -nworst 1 -setup]]
set fmax [expr {1000.0 / ($CLK_NS - $wns)}]
set lut  [llength [get_cells -hier -filter {PRIMITIVE_GROUP == LUT}]]
set ff   [llength [get_cells -hier -filter {PRIMITIVE_GROUP == REGISTER}]]
set dsp  [llength [get_cells -hier -filter {PRIMITIVE_GROUP == ARITHMETIC && REF_NAME =~ DSP48*}]]
set bram [llength [get_cells -hier -filter {PRIMITIVE_GROUP == BLOCKRAM}]]
set fps  [expr {$fmax * 1.0e6 / ($F * 128.0 * 128.0)}]
set fh [open $OUT/summary.csv w]
puts $fh "F,mul,lut,ff,dsp,bram_prims,wns_ns,fmax_mhz,fps_128x128"
puts $fh "$F,$MUL,$lut,$ff,$dsp,$bram,$wns,[format %.1f $fmax],[format %.0f $fps]"
close $fh
puts "streamdet: F=$F MUL=$MUL LUT=$lut FF=$ff DSP=$dsp BRAM=$bram WNS=$wns Fmax=[format %.1f $fmax] MHz"
