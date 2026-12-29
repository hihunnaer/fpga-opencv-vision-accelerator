# =====================================================================================
#  NOT RUN — 尚未執行，需在 Vivado host (Vivado 2024.1) 上跑。 Optional sketch.
# =====================================================================================
# Zynq PS7 + AXI4-Lite (npu_top s_axil) + AXI DMA (MM2S -> s_axis_img via 32->8 width
# converter, m_axis_res -> S2MM). Usage: vivado -mode batch -source scripts/vivado/bd_zynq.tcl
create_project -force npu_zynq build/vivado/bd -part xc7z020clg400-1
add_files [lsearch -all -inline -not -glob [glob rtl/*.sv] *_bind*]
set_property file_type SystemVerilog [get_files *.sv]
create_bd_design npu_bd
create_bd_cell -type ip -vlnv xilinx.com:ip:processing_system7 ps7
apply_bd_automation -rule xilinx.com:bd_rule:processing_system7 -config {make_external "FIXED_IO, DDR"} [get_bd_cells ps7]
set_property CONFIG.PCW_USE_S_AXI_HP0 1 [get_bd_cells ps7]
create_bd_cell -type module -reference npu_top npu
create_bd_cell -type ip -vlnv xilinx.com:ip:axi_dma dma
set_property -dict [list CONFIG.c_include_sg 0 CONFIG.c_sg_include_stscntrl_strm 0] [get_bd_cells dma]
create_bd_cell -type ip -vlnv xilinx.com:ip:axis_dwidth_converter dw
set_property CONFIG.M_TDATA_NUM_BYTES 1 [get_bd_cells dw]
connect_bd_intf_net [get_bd_intf_pins dma/M_AXIS_MM2S] [get_bd_intf_pins dw/S_AXIS]
connect_bd_intf_net [get_bd_intf_pins dw/M_AXIS] [get_bd_intf_pins npu/s_axis_img]
connect_bd_intf_net [get_bd_intf_pins npu/m_axis_res] [get_bd_intf_pins dma/S_AXIS_S2MM]
apply_bd_automation -rule xilinx.com:bd_rule:axi4 -config {Master /ps7/M_AXI_GP0} [get_bd_intf_pins npu/s_axil]
apply_bd_automation -rule xilinx.com:bd_rule:axi4 -config {Master /ps7/M_AXI_GP0} [get_bd_intf_pins dma/S_AXI_LITE]
apply_bd_automation -rule xilinx.com:bd_rule:axi4 -config {Slave /ps7/S_AXI_HP0} [get_bd_intf_pins dma/M_AXI_MM2S]
apply_bd_automation -rule xilinx.com:bd_rule:axi4 -config {Slave /ps7/S_AXI_HP0} [get_bd_intf_pins dma/M_AXI_S2MM]
validate_bd_design
save_bd_design
