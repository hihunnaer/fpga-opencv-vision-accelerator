// RAW12 to connected components via ISP luma and a streaming Sobel filter.
// Keep width and height equal to both cores' CSR settings throughout the frame.
`default_nettype none
module camera_inspection_top (
    input  wire [10:0] width, height,
    output wire        framing_error,
    // Passive monitor of Sobel to CCL traffic.
    output wire [7:0]  edge_data,
    output wire        edge_user, edge_last, edge_valid, edge_ready,

    input  wire        clk,
    input  wire        rst,

    input  wire [15:0] s_axis_tdata,
    input  wire        s_axis_tuser,
    input  wire        s_axis_tlast,
    input  wire        s_axis_tvalid,
    output wire        s_axis_tready,

    output wire [31:0] m_axis_tdata,
    output wire        m_axis_tlast,
    output wire        m_axis_tvalid,
    input  wire        m_axis_tready,

    // Passive monitor of the ISP to Sobel video link.
    output wire [23:0] tap_tdata,
    output wire        tap_tuser,
    output wire        tap_tlast,
    output wire        tap_tvalid,
    output wire        tap_tready,

    output wire        isp_irq,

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

    // AXI4-Lite CCL control
    input  wire [7:0]   ccl_awaddr,
    input  wire         ccl_awvalid,
    output wire         ccl_awready,
    input  wire [31:0]  ccl_wdata,
    input  wire [3:0]   ccl_wstrb,
    input  wire         ccl_wvalid,
    output wire         ccl_wready,
    output wire [1:0]   ccl_bresp,
    output wire         ccl_bvalid,
    input  wire         ccl_bready,
    input  wire [7:0]   ccl_araddr,
    input  wire         ccl_arvalid,
    output wire         ccl_arready,
    output wire [31:0]  ccl_rdata,
    output wire [1:0]   ccl_rresp,
    output wire         ccl_rvalid,
    input  wire         ccl_rready
);
    isp_top #(.MAX_W(1024), .MAX_H(1024)) camera (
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

    inspection_top inspection (
        .clk(clk), .rst(rst), .width(width), .height(height),
        .framing_error(framing_error),
        .s_axis_tdata(tap_tdata[7:0]), .s_axis_tuser(tap_tuser),
        .s_axis_tlast(tap_tlast), .s_axis_tvalid(tap_tvalid),
        .s_axis_tready(tap_tready),
        .tap_data(edge_data), .tap_user(edge_user), .tap_last(edge_last),
        .tap_valid(edge_valid), .tap_ready(edge_ready),
        .m_axis_tdata(m_axis_tdata), .m_axis_tlast(m_axis_tlast),
        .m_axis_tvalid(m_axis_tvalid), .m_axis_tready(m_axis_tready),
        .s_axil_awaddr(ccl_awaddr),
        .s_axil_awvalid(ccl_awvalid),
        .s_axil_awready(ccl_awready),
        .s_axil_wdata(ccl_wdata),
        .s_axil_wstrb(ccl_wstrb),
        .s_axil_wvalid(ccl_wvalid),
        .s_axil_wready(ccl_wready),
        .s_axil_bresp(ccl_bresp),
        .s_axil_bvalid(ccl_bvalid),
        .s_axil_bready(ccl_bready),
        .s_axil_araddr(ccl_araddr),
        .s_axil_arvalid(ccl_arvalid),
        .s_axil_arready(ccl_arready),
        .s_axil_rdata(ccl_rdata),
        .s_axil_rresp(ccl_rresp),
        .s_axil_rvalid(ccl_rvalid),
        .s_axil_rready(ccl_rready)
    );
endmodule
`default_nettype wire
