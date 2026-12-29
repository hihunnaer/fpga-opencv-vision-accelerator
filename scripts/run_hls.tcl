# Usage (from the repository root):  vitis_hls -f scripts/run_hls.tcl [csim|synth|cosim]
set mode "synth"
if {[llength $argv] > 0} { set mode [lindex $argv end] }

set root [file normalize [file join [file dirname [info script]] ..]]
file mkdir $root/build
cd $root/build

open_project -reset hls_prj
set_top sobel_accel
add_files $root/src/sobel.cpp
add_files -tb $root/tb/sobel_tb.cpp
foreach f [glob $root/data/*] { add_files -tb $f }

open_solution -reset sol1 -flow_target vivado
set_part {xc7z020clg400-1}
create_clock -period 10 -name default

csim_design
if {$mode ne "csim"} { csynth_design }
if {$mode eq "cosim"} { cosim_design }
exit
