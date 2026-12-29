# From the repository root: vitis_hls -f scripts/run_hls.tcl [csim|synth|cosim|export]
# Vitis may include "-f <script>" in argv. Plain Tcl passes only user arguments.
set hls_args $argv
set option [lsearch -exact $argv -f]
if {$option >= 0} {
    set hls_args [lrange $argv [expr {$option + 2}] end]
} elseif {[file tail [lindex $argv 0]] eq [file tail [info script]]} {
    set hls_args [lrange $argv 1 end]
}
set mode synth
if {[llength $hls_args]} { set mode [lindex $hls_args 0] }
if {[llength $hls_args] > 1 || $mode ni {csim synth cosim export}} {
    error "Expected a single HLS mode: csim, synth, cosim or export"
}

set root [file normalize [file join [file dirname [info script]] ..]]

# Validate the entire test set before resetting a previous HLS project.
proc check_vector_file {path} {
    if {![file isfile $path] || ![file readable $path] || [file size $path] == 0} {
        error "Missing or empty test data: $path. Run python python/golden.py"
    }
}
set manifest [file join $root data vectors.txt]
check_vector_file $manifest
set handle [open $manifest r]
set names [regexp -all -inline {\S+} [read $handle]]
close $handle
if {![llength $names]} { error "No test vectors in $manifest" }
set data_files [list $manifest]
foreach name $names {
    if {![regexp {^[A-Za-z0-9_-]{1,127}$} $name]} {
        error "Invalid test vector name in $manifest: $name"
    }
    foreach suffix {_in.pgm _gold.pgm} {
        set path [file join $root data $name$suffix]
        check_vector_file $path
        lappend data_files $path
    }
}

file mkdir $root/build
cd $root/build

open_project -reset hls_prj
set_top sobel_accel
add_files $root/src/sobel.cpp
add_files -tb $root/tb/sobel_tb.cpp
foreach f $data_files { add_files -tb $f }

open_solution -reset sol1 -flow_target vivado
set_part {xc7z020clg400-1}
create_clock -period 10 -name default

csim_design
if {$mode ne "csim"} { csynth_design }
if {$mode in {cosim export}} { cosim_design }
if {$mode eq "export"} {
    # Publish only a package produced by the freshly reset solution.
    set package_path [file join $root build hls_prj sol1 sobel_accel.zip]
    export_design -format ip_catalog -rtl verilog -output $package_path
    if {![file isfile $package_path] || [file size $package_path] == 0} {
        error "HLS did not produce the expected Vivado IP archive: $package_path"
    }
    set ip_archive [file join $root build sobel_accel.zip]
    file rename -force $package_path $ip_archive
    puts "Vivado IP archive: $ip_archive"
}
exit
