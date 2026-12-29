################################################################################
##  NOT RUN - to be executed on a Vivado host (Vivado 2024.1); not executed in this project
##
##  Usage (from the repository root, Vivado 2024.1 settings64.sh sourced):
##    vivado -mode batch -source scripts/vivado/xsim_unit.tcl [-tclargs <out_dir>]
##
##  Second-simulator check: compiles rtl/*.sv plus the self-checking testbench
##  tb/sv/tb_top_smoke.sv with xvlog/xelab and runs it in xsim on every vector set in
##  tb/sv/vectors/ (smoke_c444: 17x23 4:4:4 q75, smoke_gray: 17x23 grayscale q75), each with
##  three back-pressure profiles. The expected bytes come from golden/jpeg_ref.py via
##  scripts/gen_sv_vectors.py; regenerate them with `python scripts/gen_sv_vectors.py` if
##  the golden model changes. The same testbench is verified under Icarus Verilog 12:
##    iverilog -g2012 -Irtl -Irtl/gen -s tb_top_smoke -o build/sv/tb.vvp tb/sv/tb_top_smoke.sv rtl/<all but pnr_wrapper>.sv
##    vvp -n build/sv/tb.vvp +VEC=tb/sv/vectors/smoke_c444
##  Pass criterion: every run prints "TB_RESULT: PASS" (a failure ends in $fatal).
################################################################################

set script_dir [file dirname [file normalize [info script]]]
set root       [file normalize [file join $script_dir .. ..]]
set out_dir    [file join $root build xsim]
if {[llength $argv] >= 1} { set out_dir [file normalize [lindex $argv 0]] }
file mkdir $out_dir
cd $out_dir

set rtl [file join $root rtl]
set srcs {}
foreach f [lsort [glob -directory $rtl *.sv]] {
  if {[file tail $f] ne "pnr_wrapper.sv"} { lappend srcs $f }
}
lappend srcs [file join $root tb sv tb_top_smoke.sv]

proc run_step {log args} {
  puts "+ [join $args { }]"
  if {[catch {exec {*}$args >& $log} err]} {
    puts "FAILED: [join $args { }] (see $log)"
    exit 1
  }
}

# compile + elaborate once
run_step xvlog.log xvlog -sv --include $rtl --include [file join $rtl gen] {*}$srcs
run_step xelab.log xelab -debug off -relax -timescale 1ns/1ps tb_top_smoke -s tb_top_smoke_sim

set vec_dir [file join $root tb sv vectors]
set vecs [lsort [glob -nocomplain -directory $vec_dir *.meta.hex]]
if {[llength $vecs] == 0} {
  puts "no vectors in $vec_dir: run `python scripts/gen_sv_vectors.py` first"
  exit 1
}

# seed  ready%  gap%
set profiles {
  {1 70 20}
  {2 10 50}
  {3 100 0}
}

set fails 0
set total 0
foreach m $vecs {
  set prefix [string range $m 0 end-[string length ".meta.hex"]]
  set tag [file tail $prefix]
  foreach p $profiles {
    lassign $p seed rdy gap
    set log [file join $out_dir "xsim_${tag}_s${seed}_r${rdy}.log"]
    incr total
    set rc [catch {exec xsim tb_top_smoke_sim -R \
                     -testplusarg VEC=$prefix -testplusarg SEED=$seed \
                     -testplusarg READY_PCT=$rdy -testplusarg GAP_PCT=$gap >& $log} err]
    set fh [open $log r]; set txt [read $fh]; close $fh
    if {[string first "TB_RESULT: PASS" $txt] >= 0 && [string first "TB_RESULT: FAIL" $txt] < 0} {
      puts "PASS $tag seed $seed ready $rdy% gap $gap%"
    } else {
      puts "FAIL $tag seed $seed ready $rdy% gap $gap% (see $log)"
      incr fails
    }
  }
}
puts "xsim_unit: [expr {$total - $fails}]/$total runs passed"
if {$fails > 0} { exit 1 }
exit 0
