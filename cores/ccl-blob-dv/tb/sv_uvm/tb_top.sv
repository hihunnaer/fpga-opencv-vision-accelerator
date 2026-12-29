// NOT RUN — 尚未執行，需在 Vivado 主機 (Vivado xsim) 上跑。Top for the SV-UVM replay environment.
`timescale 1ns/1ps
`include "uvm_macros.svh"
interface ccl_if(input logic clk);
  logic [7:0] tdata; logic tuser, tlast, tvalid, tready;
  logic [31:0] m_tdata; logic m_tlast, m_tvalid, m_tready;
  logic [7:0] awaddr, araddr; logic awvalid, awready, wvalid, wready, bvalid, bready, arvalid, arready, rvalid, rready;
  logic [31:0] wdata, rdata; logic [3:0] wstrb; logic [1:0] bresp, rresp;
endinterface
module tb_top;
  import uvm_pkg::*;
  import ccl_uvm_pkg::*;
  parameter int MAX_LABELS = 256;
  logic clk = 0, rst = 1;
  always #5 clk = ~clk;
  ccl_if vif(clk);
  ccl_top #(.MAX_W(1024), .MAX_LABELS(MAX_LABELS)) dut (
    .clk(clk), .rst(rst), .s_axis_tdata(vif.tdata), .s_axis_tuser(vif.tuser), .s_axis_tlast(vif.tlast),
    .s_axis_tvalid(vif.tvalid), .s_axis_tready(vif.tready), .m_axis_tdata(vif.m_tdata), .m_axis_tlast(vif.m_tlast),
    .m_axis_tvalid(vif.m_tvalid), .m_axis_tready(vif.m_tready),
    .s_axil_awaddr(vif.awaddr), .s_axil_awvalid(vif.awvalid), .s_axil_awready(vif.awready),
    .s_axil_wdata(vif.wdata), .s_axil_wstrb(vif.wstrb), .s_axil_wvalid(vif.wvalid), .s_axil_wready(vif.wready),
    .s_axil_bresp(vif.bresp), .s_axil_bvalid(vif.bvalid), .s_axil_bready(vif.bready),
    .s_axil_araddr(vif.araddr), .s_axil_arvalid(vif.arvalid), .s_axil_arready(vif.arready),
    .s_axil_rdata(vif.rdata), .s_axil_rresp(vif.rresp), .s_axil_rvalid(vif.rvalid), .s_axil_rready(vif.rready));
  initial begin
    vif.awvalid = 0; vif.wvalid = 0; vif.bready = 0; vif.arvalid = 0; vif.rready = 0; vif.tvalid = 0; vif.m_tready = 1;
    repeat (8) @(posedge clk); rst = 0;
  end
  initial begin
    uvm_config_db#(virtual ccl_if)::set(null, "*", "vif", vif);
    run_test("ccl_replay_test");
  end
endmodule
