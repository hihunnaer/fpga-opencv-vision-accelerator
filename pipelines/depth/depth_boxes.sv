// Grayscale stereo pair -> rectification -> SGM -> near mask -> 8-connected blobs.
// Program both AXI-Lite banks before streaming, including CCL MASK_MODE=1.
// The tap outputs are passive observations of the internal AXI-Stream handshake.
module depth_boxes #(
    parameter integer D = 16,
    parameter [7:0] THRESHOLD = 8'd4
) (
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

    output wire [7:0]  tap_disp,
    output wire        tap_mask,
    output wire        tap_sof,
    output wire        tap_eol,
    output wire        tap_valid,
    output wire        tap_ready,

    input  wire [8:0]  st_awaddr,
    input  wire        st_awvalid,
    output wire        st_awready,
    input  wire [31:0] st_wdata,
    input  wire [3:0]  st_wstrb,
    input  wire        st_wvalid,
    output wire        st_wready,
    output wire [1:0]  st_bresp,
    output wire        st_bvalid,
    input  wire        st_bready,
    input  wire [8:0]  st_araddr,
    input  wire        st_arvalid,
    output wire        st_arready,
    output wire [31:0] st_rdata,
    output wire [1:0]  st_rresp,
    output wire        st_rvalid,
    input  wire        st_rready,

    input  wire [7:0]  cc_awaddr,
    input  wire        cc_awvalid,
    output wire        cc_awready,
    input  wire [31:0] cc_wdata,
    input  wire [3:0]  cc_wstrb,
    input  wire        cc_wvalid,
    output wire        cc_wready,
    output wire [1:0]  cc_bresp,
    output wire        cc_bvalid,
    input  wire        cc_bready,
    input  wire [7:0]  cc_araddr,
    input  wire        cc_arvalid,
    output wire        cc_arready,
    output wire [31:0] cc_rdata,
    output wire [1:0]  cc_rresp,
    output wire        cc_rvalid,
    input  wire        cc_rready
);
    stereo_top #(.D(D)) stereo (
        .clk(clk), .rst(rst),
        .s_axis_tdata(s_axis_tdata), .s_axis_tuser(s_axis_tuser), .s_axis_tlast(s_axis_tlast),
        .s_axis_tvalid(s_axis_tvalid), .s_axis_tready(s_axis_tready),
        .m_axis_tdata(tap_disp), .m_axis_tuser(tap_sof), .m_axis_tlast(tap_eol),
        .m_axis_tvalid(tap_valid), .m_axis_tready(tap_ready),
        .s_axil_awaddr(st_awaddr), .s_axil_awvalid(st_awvalid), .s_axil_awready(st_awready),
        .s_axil_wdata(st_wdata), .s_axil_wstrb(st_wstrb), .s_axil_wvalid(st_wvalid), .s_axil_wready(st_wready),
        .s_axil_bresp(st_bresp), .s_axil_bvalid(st_bvalid), .s_axil_bready(st_bready),
        .s_axil_araddr(st_araddr), .s_axil_arvalid(st_arvalid), .s_axil_arready(st_arready),
        .s_axil_rdata(st_rdata), .s_axil_rresp(st_rresp), .s_axil_rvalid(st_rvalid), .s_axil_rready(st_rready)
    );

    // 0xff denotes an invalid match. Keep *every* beat so (x,y) is unchanged.
    assign tap_mask = (tap_disp != 8'hff) && (tap_disp > THRESHOLD);

    ccl_top_rc #(.FIFO_DEPTH(4)) blobs (
        .clk(clk), .rst(rst),
        .s_axis_tdata({7'b0, tap_mask}), .s_axis_tuser(tap_sof), .s_axis_tlast(tap_eol),
        .s_axis_tvalid(tap_valid), .s_axis_tready(tap_ready),
        .m_axis_tdata(m_axis_tdata), .m_axis_tlast(m_axis_tlast),
        .m_axis_tvalid(m_axis_tvalid), .m_axis_tready(m_axis_tready),
        .s_axil_awaddr(cc_awaddr), .s_axil_awvalid(cc_awvalid), .s_axil_awready(cc_awready),
        .s_axil_wdata(cc_wdata), .s_axil_wstrb(cc_wstrb), .s_axil_wvalid(cc_wvalid), .s_axil_wready(cc_wready),
        .s_axil_bresp(cc_bresp), .s_axil_bvalid(cc_bvalid), .s_axil_bready(cc_bready),
        .s_axil_araddr(cc_araddr), .s_axil_arvalid(cc_arvalid), .s_axil_arready(cc_arready),
        .s_axil_rdata(cc_rdata), .s_axil_rresp(cc_rresp), .s_axil_rvalid(cc_rvalid), .s_axil_rready(cc_rready)
    );
endmodule
