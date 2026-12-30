// Grayscale video to Sobel edges and recycling connected components.
// Set width/height equal to the CCL registers before accepting a frame.
module inspection_top (
    input wire [10:0] width, height,
    output wire framing_error,
    output wire [7:0] tap_data,
    output wire tap_valid, tap_ready, tap_last, tap_user,
    input  logic        clk,
    input  logic        rst,
    input  logic [7:0]  s_axis_tdata,
    input  logic        s_axis_tuser,
    input  logic        s_axis_tlast,
    input  logic        s_axis_tvalid,
    output logic        s_axis_tready,
    output logic [31:0] m_axis_tdata,
    output logic        m_axis_tlast,
    output logic        m_axis_tvalid,
    input  logic        m_axis_tready,
    input  logic [7:0]  s_axil_awaddr,
    input  logic        s_axil_awvalid,
    output logic        s_axil_awready,
    input  logic [31:0] s_axil_wdata,
    input  logic [3:0]  s_axil_wstrb,
    input  logic        s_axil_wvalid,
    output logic        s_axil_wready,
    output logic [1:0]  s_axil_bresp,
    output logic        s_axil_bvalid,
    input  logic        s_axil_bready,
    input  logic [7:0]  s_axil_araddr,
    input  logic        s_axil_arvalid,
    output logic        s_axil_arready,
    output logic [31:0] s_axil_rdata,
    output logic [1:0]  s_axil_rresp,
    output logic        s_axil_rvalid,
    input  logic        s_axil_rready
);

    wire [7:0] mag;
    wire valid, ready, sof, eol;
    sobel_axis edge_filter (
        .clk, .rst, .width, .height, .s_data(s_axis_tdata),
        .s_valid(s_axis_tvalid), .s_user(s_axis_tuser), .s_last(s_axis_tlast),
        .s_ready(s_axis_tready), .m_data(mag), .m_valid(valid), .m_user(sof),
        .m_last(eol), .m_ready(ready), .framing_error
    );
    axis_skid #(.DW(10)) skid (
        .clk, .rst, .s_valid(valid), .s_ready(ready), .s_data({sof,eol,mag}),
        .m_valid(tap_valid), .m_ready(tap_ready), .m_data({tap_user,tap_last,tap_data})
    );
    ccl_top_rc ccl (
        .s_axis_tdata(tap_data), .s_axis_tuser(tap_user), .s_axis_tlast(tap_last),
        .s_axis_tvalid(tap_valid), .s_axis_tready(tap_ready), .*
    );
endmodule
