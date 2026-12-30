// RAW12 camera pixels to multi-scale FAST, rotated BRIEF and Hamming matches.
// Set CSC_MODE = 0 and program the same frame dimensions in both cores.
`default_nettype none
module localization_top #(
    parameter MAX_W = 1280,
    parameter MAX_H = 1024
) (
    input  wire        clk,
    input  wire        rst,

    input  wire [15:0] s_axis_tdata,
    input  wire        s_axis_tuser,
    input  wire        s_axis_tlast,
    input  wire        s_axis_tvalid,
    output wire        s_axis_tready,

    output wire [63:0] m_axis_tdata,
    output wire        m_axis_tlast,
    output wire        m_axis_tvalid,
    input  wire        m_axis_tready,

    // Passive monitor of the ISP to feature-engine video link.
    output wire [23:0] tap_tdata,
    output wire        tap_tuser,
    output wire        tap_tlast,
    output wire        tap_tvalid,
    output wire        tap_tready,

    output wire        isp_irq,
    output wire        fbe_irq,

    // AXI4-Lite ISP control
    input  wire [7:0]   isp_awaddr,
    input  wire         isp_awvalid,
    output wire         isp_awready,
    input  wire [31:0]  isp_wdata,
    input  wire [3:0]   isp_wstrb,
    input  wire         isp_wvalid,
    output wire         isp_wready,
    output wire [1:0]   isp_bresp,
    output wire         isp_bvalid,
    input  wire         isp_bready,
    input  wire [7:0]   isp_araddr,
    input  wire         isp_arvalid,
    output wire         isp_arready,
    output wire [31:0]  isp_rdata,
    output wire [1:0]   isp_rresp,
    output wire         isp_rvalid,
    input  wire         isp_rready,

    // AXI4-Lite FBE control
    input  wire [7:0]   fbe_awaddr,
    input  wire         fbe_awvalid,
    output wire         fbe_awready,
    input  wire [31:0]  fbe_wdata,
    input  wire [3:0]   fbe_wstrb,
    input  wire         fbe_wvalid,
    output wire         fbe_wready,
    output wire [1:0]   fbe_bresp,
    output wire         fbe_bvalid,
    input  wire         fbe_bready,
    input  wire [7:0]   fbe_araddr,
    input  wire         fbe_arvalid,
    output wire         fbe_arready,
    output wire [31:0]  fbe_rdata,
    output wire [1:0]   fbe_rresp,
    output wire         fbe_rvalid,
    input  wire         fbe_rready
);
    isp_top #(.MAX_W(MAX_W), .MAX_H(MAX_H)) camera (
        .clk(clk), .rst(rst),
        .s_axis_tdata(s_axis_tdata), .s_axis_tuser(s_axis_tuser),
        .s_axis_tlast(s_axis_tlast), .s_axis_tvalid(s_axis_tvalid),
        .s_axis_tready(s_axis_tready),
        .m_axis_tdata(tap_tdata), .m_axis_tuser(tap_tuser),
        .m_axis_tlast(tap_tlast), .m_axis_tvalid(tap_tvalid),
        .m_axis_tready(tap_tready),
        .irq(isp_irq), .cfg_width_live(),
        .dbg_dem_valid(), .dbg_dem_rgb(), .dbg_gam_valid(), .dbg_gam_rgb(),
        .s_axil_awaddr(isp_awaddr),
        .s_axil_awvalid(isp_awvalid),
        .s_axil_awready(isp_awready),
        .s_axil_wdata(isp_wdata),
        .s_axil_wstrb(isp_wstrb),
        .s_axil_wvalid(isp_wvalid),
        .s_axil_wready(isp_wready),
        .s_axil_bresp(isp_bresp),
        .s_axil_bvalid(isp_bvalid),
        .s_axil_bready(isp_bready),
        .s_axil_araddr(isp_araddr),
        .s_axil_arvalid(isp_arvalid),
        .s_axil_arready(isp_arready),
        .s_axil_rdata(isp_rdata),
        .s_axil_rresp(isp_rresp),
        .s_axil_rvalid(isp_rvalid),
        .s_axil_rready(isp_rready)
    );

    // Both sides use TUSER for start of frame and TLAST for end of line.
    // The luma byte and sidebands advance only on the shared handshake.
    fbe_top_v3 #(.MAX_W(MAX_W), .MAX_H(MAX_H), .NLEV(2), .LANES(4)) features (
        .clk(clk), .rst_n(!rst),
        .s_axis_tdata(tap_tdata[7:0]), .s_axis_tuser(tap_tuser),
        .s_axis_tlast(tap_tlast), .s_axis_tvalid(tap_tvalid),
        .s_axis_tready(tap_tready),
        .m_axis_tdata(m_axis_tdata), .m_axis_tlast(m_axis_tlast),
        .m_axis_tvalid(m_axis_tvalid), .m_axis_tready(m_axis_tready),
        .irq_frame_done(fbe_irq),
        .s_axil_awaddr(fbe_awaddr),
        .s_axil_awvalid(fbe_awvalid),
        .s_axil_awready(fbe_awready),
        .s_axil_wdata(fbe_wdata),
        .s_axil_wstrb(fbe_wstrb),
        .s_axil_wvalid(fbe_wvalid),
        .s_axil_wready(fbe_wready),
        .s_axil_bresp(fbe_bresp),
        .s_axil_bvalid(fbe_bvalid),
        .s_axil_bready(fbe_bready),
        .s_axil_araddr(fbe_araddr),
        .s_axil_arvalid(fbe_arvalid),
        .s_axil_arready(fbe_arready),
        .s_axil_rdata(fbe_rdata),
        .s_axil_rresp(fbe_rresp),
        .s_axil_rvalid(fbe_rvalid),
        .s_axil_rready(fbe_rready)
    );
endmodule
`default_nettype wire
