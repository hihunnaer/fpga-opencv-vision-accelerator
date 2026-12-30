// RAW Bayer to JPEG, one synchronous clock domain, no frame store in the bridge.
// Program both register banks before feeding pixels (see README.md).
module isp_jpeg_top (
    input  logic        clk,
    input  logic        rst,

    input  logic [15:0] s_axis_tdata,
    input  logic        s_axis_tuser,  // first pixel in frame
    input  logic        s_axis_tlast,  // last pixel in line
    input  logic        s_axis_tvalid,
    output logic        s_axis_tready,

    output logic [7:0]  m_axis_tdata,
    output logic        m_axis_tlast,  // final EOI byte
    output logic        m_axis_tvalid,
    input  logic        m_axis_tready,

    output logic        isp_irq,
    input  logic [7:0]  isp_axil_awaddr,
    input  logic        isp_axil_awvalid,
    output logic        isp_axil_awready,
    input  logic [31:0] isp_axil_wdata,
    input  logic [3:0]  isp_axil_wstrb,
    input  logic        isp_axil_wvalid,
    output logic        isp_axil_wready,
    output logic [1:0]  isp_axil_bresp,
    output logic        isp_axil_bvalid,
    input  logic        isp_axil_bready,
    input  logic [7:0]  isp_axil_araddr,
    input  logic        isp_axil_arvalid,
    output logic        isp_axil_arready,
    output logic [31:0] isp_axil_rdata,
    output logic [1:0]  isp_axil_rresp,
    output logic        isp_axil_rvalid,
    input  logic        isp_axil_rready,

    input  logic [7:0]  jpeg_axil_awaddr,
    input  logic        jpeg_axil_awvalid,
    output logic        jpeg_axil_awready,
    input  logic [31:0] jpeg_axil_wdata,
    input  logic [3:0]  jpeg_axil_wstrb,
    input  logic        jpeg_axil_wvalid,
    output logic        jpeg_axil_wready,
    output logic [1:0]  jpeg_axil_bresp,
    output logic        jpeg_axil_bvalid,
    input  logic        jpeg_axil_bready,
    input  logic [7:0]  jpeg_axil_araddr,
    input  logic        jpeg_axil_arvalid,
    output logic        jpeg_axil_arready,
    output logic [31:0] jpeg_axil_rdata,
    output logic [1:0]  jpeg_axil_rresp,
    output logic        jpeg_axil_rvalid,
    input  logic        jpeg_axil_rready
);
    // Both cores use UG934 {R, B, G} (MSB first) in RGB mode. The ISP's
    // output skid buffer holds the entire beat while the encoder is busy.
    logic [23:0] rgb_data;
    logic        rgb_sof, rgb_eol, rgb_valid, rgb_ready;

    isp_top u_isp (
        .clk, .rst,
        .s_axis_tdata, .s_axis_tuser, .s_axis_tlast, .s_axis_tvalid, .s_axis_tready,
        .m_axis_tdata(rgb_data), .m_axis_tuser(rgb_sof), .m_axis_tlast(rgb_eol),
        .m_axis_tvalid(rgb_valid), .m_axis_tready(rgb_ready),
        .s_axil_awaddr(isp_axil_awaddr), .s_axil_awvalid(isp_axil_awvalid),
        .s_axil_awready(isp_axil_awready), .s_axil_wdata(isp_axil_wdata),
        .s_axil_wstrb(isp_axil_wstrb), .s_axil_wvalid(isp_axil_wvalid),
        .s_axil_wready(isp_axil_wready), .s_axil_bresp(isp_axil_bresp),
        .s_axil_bvalid(isp_axil_bvalid), .s_axil_bready(isp_axil_bready),
        .s_axil_araddr(isp_axil_araddr), .s_axil_arvalid(isp_axil_arvalid),
        .s_axil_arready(isp_axil_arready), .s_axil_rdata(isp_axil_rdata),
        .s_axil_rresp(isp_axil_rresp), .s_axil_rvalid(isp_axil_rvalid),
        .s_axil_rready(isp_axil_rready),
        .irq(isp_irq), .cfg_width_live(), .dbg_dem_valid(), .dbg_dem_rgb(),
        .dbg_gam_valid(), .dbg_gam_rgb()
    );

    jpeg_enc_top u_jpeg (
        .clk, .rst,
        .s_axis_tdata(rgb_data), .s_axis_tuser(rgb_sof), .s_axis_tlast(rgb_eol),
        .s_axis_tvalid(rgb_valid), .s_axis_tready(rgb_ready),
        .m_axis_tdata, .m_axis_tlast, .m_axis_tvalid, .m_axis_tready,
        .s_axil_awaddr(jpeg_axil_awaddr), .s_axil_awvalid(jpeg_axil_awvalid),
        .s_axil_awready(jpeg_axil_awready), .s_axil_wdata(jpeg_axil_wdata),
        .s_axil_wstrb(jpeg_axil_wstrb), .s_axil_wvalid(jpeg_axil_wvalid),
        .s_axil_wready(jpeg_axil_wready), .s_axil_bresp(jpeg_axil_bresp),
        .s_axil_bvalid(jpeg_axil_bvalid), .s_axil_bready(jpeg_axil_bready),
        .s_axil_araddr(jpeg_axil_araddr), .s_axil_arvalid(jpeg_axil_arvalid),
        .s_axil_arready(jpeg_axil_arready), .s_axil_rdata(jpeg_axil_rdata),
        .s_axil_rresp(jpeg_axil_rresp), .s_axil_rvalid(jpeg_axil_rvalid),
        .s_axil_rready(jpeg_axil_rready)
    );
endmodule
