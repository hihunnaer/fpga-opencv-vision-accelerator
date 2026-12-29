// Test wrapper: sd_peak -> sd_det_fmt, with the frame-info FIFO (depth 8) fed by the test.
// NCH / WH_MAX / PKT: head channels, w/h clamp and packet version (v1: 12 / 1023 / 1; v2: 14 / 511 / 2;
// v2 top with a 12-channel model: 12 / 511 / 2).
// v2.3: NANO = 1 puts sd_nano_peak (iCE40 nano variant) in place of sd_peak; ODEPTH = the generated top's
// detection FIFO depth (F16/F4: 16, F4_320/F4_pcb: 32, nano: 2).
`default_nettype none
module tb_peak_fmt #(
    parameter int MAX_WG = 16,
    parameter int NCH    = 12,
    parameter int WH_MAX = 1023,
    parameter int PKT    = 1,
    parameter int NANO   = 0,           // 1: sd_nano_peak instead of sd_peak (v2.3)
    parameter int ODEPTH = 16           // sd_det_fmt output FIFO depth (generated tops: 16 / 32 / 2)
) (
    input  wire         clk,
    input  wire         rst_n,
    input  wire [7:0]   cfg_wg,
    input  wire [7:0]   cfg_hg,
    input  wire [15:0]  cfg_thresh,
    input  wire         s_valid,
    output wire         s_ready,
    input  wire [16*NCH-1:0] s_data,
    input  wire         s_sof,
    input  wire         s_eol,
    input  wire         fi_s_valid,
    output wire         fi_s_ready,
    input  wire         fi_s_dropped,
    output wire [63:0]  m_axis_tdata,
    output wire         m_axis_tvalid,
    input  wire         m_axis_tready,
    output wire         m_axis_tlast,
    output wire [31:0]  det_cnt,
    output wire [31:0]  footer_cnt
);
    wire p_valid, p_ready, p_eof;
    wire [5:0] p_y, p_x;
    wire [3:0] p_cls;
    wire [15:0] p_score;
    wire [9:0] p_w, p_h;
    wire [2:0] p_dx, p_dy;
    wire fi_valid, fi_ready, fi_dropped;
    wire [3:0] fi_level;
    wire [$clog2(ODEPTH + 1)-1:0] out_level;

    if (NANO != 0) begin : g_nano      // v2.3: iCE40 nano peak unit (same ports / record stream)
        sd_nano_peak #(.MAX_WG(MAX_WG), .NCH(NCH), .WH_MAX(WH_MAX)) u_peak (
            .clk(clk), .rst_n(rst_n), .cfg_wg(cfg_wg), .cfg_hg(cfg_hg), .cfg_thresh(cfg_thresh),
            .s_valid(s_valid), .s_ready(s_ready), .s_data(s_data), .s_sof(s_sof), .s_eol(s_eol),
            .m_valid(p_valid), .m_ready(p_ready), .m_eof(p_eof), .m_y(p_y), .m_x(p_x),
            .m_cls(p_cls), .m_score(p_score), .m_w(p_w), .m_h(p_h), .m_dx(p_dx), .m_dy(p_dy));
    end else begin : g_peak
        sd_peak #(.MAX_WG(MAX_WG), .NCH(NCH), .WH_MAX(WH_MAX)) u_peak (
            .clk(clk), .rst_n(rst_n), .cfg_wg(cfg_wg), .cfg_hg(cfg_hg), .cfg_thresh(cfg_thresh),
            .s_valid(s_valid), .s_ready(s_ready), .s_data(s_data), .s_sof(s_sof), .s_eol(s_eol),
            .m_valid(p_valid), .m_ready(p_ready), .m_eof(p_eof), .m_y(p_y), .m_x(p_x),
            .m_cls(p_cls), .m_score(p_score), .m_w(p_w), .m_h(p_h), .m_dx(p_dx), .m_dy(p_dy));
    end

    sd_fifo #(.WIDTH(1), .DEPTH(8)) u_fi (
        .clk(clk), .rst_n(rst_n), .s_valid(fi_s_valid), .s_ready(fi_s_ready), .s_data(fi_s_dropped),
        .m_valid(fi_valid), .m_ready(fi_ready), .m_data(fi_dropped), .level(fi_level));

    sd_det_fmt #(.PKT(PKT), .OUT_DEPTH(ODEPTH)) u_fmt (
        .clk(clk), .rst_n(rst_n),
        .s_valid(p_valid), .s_ready(p_ready), .s_eof(p_eof), .s_y(p_y), .s_x(p_x),
        .s_cls(p_cls), .s_score(p_score), .s_w(p_w), .s_h(p_h), .s_dx(p_dx), .s_dy(p_dy),
        .fi_valid(fi_valid), .fi_ready(fi_ready), .fi_dropped(fi_dropped),
        .m_axis_tdata(m_axis_tdata), .m_axis_tvalid(m_axis_tvalid),
        .m_axis_tready(m_axis_tready), .m_axis_tlast(m_axis_tlast),
        .det_cnt(det_cnt), .footer_cnt(footer_cnt), .out_level(out_level));
endmodule
`default_nettype wire
