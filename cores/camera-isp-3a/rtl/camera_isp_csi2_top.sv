// Sensor-to-pixels top (v2.0): MIPI CSI-2 receiver -> camera ISP.
//   byte_clk : D-PHY byte clock (lane words, csi2_rx front end)
//   clk      : ISP clock (csi2_rx back end, both AXI4-Lite ports, ISP, m_axis)
// The receiver's AXI4-Stream video output is exactly the ISP's RAW input
// (TUSER = SOF, TLAST = EOL); rx_* mirror that internal stream for the
// verification harness (observation only).
// YUV422 8-bit (CSI-2 DT 0x1E, v2.2) bypasses the Bayer ISP: the receiver's
// {C, Y} beats go straight to m_axis as {8'h00, C, Y}, the ISP's own YCbCr 4:2:2
// output format (CSC_MODE 2, UG934), so a downstream consumer sees one format.
// The ISP input is idle then.  Switch DT only while the receiver is disabled
// and the ISP is idle.
module camera_isp_csi2_top #(
    parameter SYNC    = 0,                // 1: byte_clk == clk
    parameter MAX_W   = 2048,
    parameter MAX_H   = 2048,
    parameter FIFO_AW = 9
) (
    input  logic         clk,
    input  logic         rst,
    input  logic         byte_clk,
    input  logic [31:0]  lane_data,
    input  logic [3:0]   lane_hs,
    input  logic         lane_ce,
    // ISP output
    output logic [23:0]  m_axis_tdata,
    output logic         m_axis_tuser,
    output logic         m_axis_tlast,
    output logic         m_axis_tvalid,
    input  logic         m_axis_tready,
    // CSI-2 receiver CSR
    input  logic [7:0]   c_axil_awaddr,
    input  logic         c_axil_awvalid,
    output logic         c_axil_awready,
    input  logic [31:0]  c_axil_wdata,
    input  logic         c_axil_wvalid,
    output logic         c_axil_wready,
    output logic [1:0]   c_axil_bresp,
    output logic         c_axil_bvalid,
    input  logic         c_axil_bready,
    input  logic [7:0]   c_axil_araddr,
    input  logic         c_axil_arvalid,
    output logic         c_axil_arready,
    output logic [31:0]  c_axil_rdata,
    output logic [1:0]   c_axil_rresp,
    output logic         c_axil_rvalid,
    input  logic         c_axil_rready,
    // ISP CSR
    input  logic [7:0]   s_axil_awaddr,
    input  logic         s_axil_awvalid,
    output logic         s_axil_awready,
    input  logic [31:0]  s_axil_wdata,
    input  logic [3:0]   s_axil_wstrb,
    input  logic         s_axil_wvalid,
    output logic         s_axil_wready,
    output logic [1:0]   s_axil_bresp,
    output logic         s_axil_bvalid,
    input  logic         s_axil_bready,
    input  logic [7:0]   s_axil_araddr,
    input  logic         s_axil_arvalid,
    output logic         s_axil_arready,
    output logic [31:0]  s_axil_rdata,
    output logic [1:0]   s_axil_rresp,
    output logic         s_axil_rvalid,
    input  logic         s_axil_rready,
    output logic         irq,
    // observation of the receiver -> ISP stream
    output logic [15:0]  rx_tdata,
    output logic         rx_tuser,
    output logic         rx_tlast,
    output logic         rx_tvalid,
    output logic         rx_tready
);
    logic yuv;
    csi2_rx #(.SYNC(SYNC), .FIFO_AW(FIFO_AW)) u_rx (
        .clk, .rst, .byte_clk, .lane_data, .lane_hs, .lane_ce,
        .m_axis_tdata(rx_tdata), .m_axis_tuser(rx_tuser), .m_axis_tlast(rx_tlast), .m_axis_tvalid(rx_tvalid),
        .m_axis_tready(rx_tready),
        .s_axil_awaddr(c_axil_awaddr), .s_axil_awvalid(c_axil_awvalid), .s_axil_awready(c_axil_awready),
        .s_axil_wdata(c_axil_wdata), .s_axil_wvalid(c_axil_wvalid), .s_axil_wready(c_axil_wready),
        .s_axil_bresp(c_axil_bresp), .s_axil_bvalid(c_axil_bvalid), .s_axil_bready(c_axil_bready),
        .s_axil_araddr(c_axil_araddr), .s_axil_arvalid(c_axil_arvalid), .s_axil_arready(c_axil_arready),
        .s_axil_rdata(c_axil_rdata), .s_axil_rresp(c_axil_rresp), .s_axil_rvalid(c_axil_rvalid),
        .s_axil_rready(c_axil_rready), .o_yuv(yuv));

    logic        i_tready, i_tvalid, i_tuser, i_tlast;
    logic [23:0] i_tdata;
    assign rx_tready     = yuv ? m_axis_tready : i_tready;
    assign m_axis_tvalid = yuv ? rx_tvalid : i_tvalid;
    assign m_axis_tdata  = yuv ? {8'h00, rx_tdata} : i_tdata;
    assign m_axis_tuser  = yuv ? rx_tuser : i_tuser;
    assign m_axis_tlast  = yuv ? rx_tlast : i_tlast;

    /* verilator lint_off UNUSEDSIGNAL */
    logic        dbg_dv, dbg_gv;
    logic [35:0] dbg_dr;
    logic [23:0] dbg_gr;
    logic [11:0] wl;
    /* verilator lint_on UNUSEDSIGNAL */
    isp_top #(.MAX_W(MAX_W), .MAX_H(MAX_H)) u_isp (
        .clk, .rst,
        .s_axis_tdata(rx_tdata), .s_axis_tuser(rx_tuser), .s_axis_tlast(rx_tlast), .s_axis_tvalid(rx_tvalid && !yuv),
        .s_axis_tready(i_tready),
        .m_axis_tdata(i_tdata), .m_axis_tuser(i_tuser), .m_axis_tlast(i_tlast), .m_axis_tvalid(i_tvalid),
        .m_axis_tready(m_axis_tready && !yuv),
        .s_axil_awaddr, .s_axil_awvalid, .s_axil_awready, .s_axil_wdata, .s_axil_wstrb, .s_axil_wvalid,
        .s_axil_wready, .s_axil_bresp, .s_axil_bvalid, .s_axil_bready, .s_axil_araddr, .s_axil_arvalid,
        .s_axil_arready, .s_axil_rdata, .s_axil_rresp, .s_axil_rvalid, .s_axil_rready,
        .dbg_dem_valid(dbg_dv), .dbg_dem_rgb(dbg_dr), .dbg_gam_valid(dbg_gv), .dbg_gam_rgb(dbg_gr),
        .irq, .cfg_width_live(wl));
endmodule
