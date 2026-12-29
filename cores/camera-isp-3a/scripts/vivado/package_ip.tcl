# =============================================================================
#  NOT RUN — 尚未執行，需在 Vivado host (Vivado 2024.1) 上跑.
# =============================================================================
# Packages isp_top as a Vivado IP (AXI4-Stream video in/out + AXI4-Lite) and
# builds an example block design: Zynq PS7 -> AXI VDMA (MM2S) -> isp_top ->
# AXI VDMA (S2MM), with a VTC for timing and AXI interconnect for registers.
# Usage: vivado -mode batch -source scripts/vivado/package_ip.tcl
set part xc7z020clg400-1
set ipdir build/vivado/ip_repo/camera_isp_3a
file mkdir $ipdir
create_project -force pkg build/vivado/pkg -part $part
set_property include_dirs [list [file normalize rtl]] [current_fileset]
foreach f [glob rtl/*.sv rtl/*.svh] {
    if {[file tail $f] ne "pnr_wrapper.sv"} { add_files $f }
}
set_property top isp_top [current_fileset]
update_compile_order -fileset sources_1

ipx::package_project -root_dir $ipdir -vendor user.org -library isp -taxonomy /Video_&_Image_Processing -import_files
set core [ipx::current_core]
set_property name camera_isp_3a $core
set_property display_name "camera-isp-3a (RAW10/12 Bayer to YCbCr)" $core
set_property version 1.0 $core
# Bus interfaces are inferred from the s_axis_* / m_axis_* / s_axil_* prefixes.
ipx::infer_bus_interfaces xilinx.com:interface:axis_rtl:1.0 $core
ipx::infer_bus_interfaces xilinx.com:interface:aximm_rtl:1.0 $core
ipx::associate_bus_interfaces -busif s_axis -clock clk $core
ipx::associate_bus_interfaces -busif m_axis -clock clk $core
ipx::associate_bus_interfaces -busif s_axil -clock clk $core
ipx::create_xgui_files $core
ipx::update_checksums $core
ipx::save_core $core
close_project

# ---------------------------------------------------------------- example BD
create_project -force bd_example build/vivado/bd_example -part $part
set_property ip_repo_paths [file normalize build/vivado/ip_repo] [current_project]
update_ip_catalog
create_bd_design isp_bd
set ps [create_bd_cell -type ip -vlnv xilinx.com:ip:processing_system7:5.5 ps7]
apply_bd_automation -rule xilinx.com:bd_rule:processing_system7 -config {make_external "FIXED_IO, DDR"} $ps
set_property -dict [list CONFIG.PCW_USE_S_AXI_HP0 1 CONFIG.PCW_FPGA0_PERIPHERAL_FREQMHZ 148.5 CONFIG.PCW_USE_FABRIC_INTERRUPT 1 CONFIG.PCW_IRQ_F2P_INTR 1] $ps
set vdma [create_bd_cell -type ip -vlnv xilinx.com:ip:axi_vdma:6.3 vdma]
set_property -dict [list CONFIG.c_m_axis_mm2s_tdata_width 16 CONFIG.c_s2mm_tdata_width 24 CONFIG.c_include_s2mm 1 CONFIG.c_include_mm2s 1] $vdma
set vtc [create_bd_cell -type ip -vlnv xilinx.com:ip:v_tc:6.2 vtc]
set isp [create_bd_cell -type ip -vlnv user.org:isp:camera_isp_3a:1.0 isp]
connect_bd_intf_net [get_bd_intf_pins vdma/M_AXIS_MM2S] [get_bd_intf_pins isp/s_axis]
connect_bd_intf_net [get_bd_intf_pins isp/m_axis] [get_bd_intf_pins vdma/S_AXIS_S2MM]
apply_bd_automation -rule xilinx.com:bd_rule:axi4 -config {Master "/ps7/M_AXI_GP0" Clk "Auto"} [get_bd_intf_pins isp/s_axil]
apply_bd_automation -rule xilinx.com:bd_rule:axi4 -config {Master "/ps7/M_AXI_GP0" Clk "Auto"} [get_bd_intf_pins vdma/S_AXI_LITE]
apply_bd_automation -rule xilinx.com:bd_rule:axi4 -config {Master "/ps7/M_AXI_GP0" Clk "Auto"} [get_bd_intf_pins vtc/ctrl]
apply_bd_automation -rule xilinx.com:bd_rule:axi4 -config {Slave "/ps7/S_AXI_HP0" Clk "Auto"} [get_bd_intf_pins vdma/M_AXI_MM2S]
apply_bd_automation -rule xilinx.com:bd_rule:axi4 -config {Slave "/ps7/S_AXI_HP0" Clk "Auto"} [get_bd_intf_pins vdma/M_AXI_S2MM]
connect_bd_net [get_bd_pins isp/irq] [get_bd_pins ps7/IRQ_F2P]
connect_bd_net [get_bd_pins isp/rst] [get_bd_pins rst_ps7_*/peripheral_reset]
validate_bd_design
save_bd_design
make_wrapper -files [get_files isp_bd.bd] -top
puts "DONE: IP in $ipdir, example BD in build/vivado/bd_example (not implemented)"
