// fv_in_stage_lanes -- v2.3 proof P2 (docs/formal.md): sd_in_stage #(PXW = 16) (F4_pcb: TDATA = {test, ref})
// behaves exactly like two independent 8-bit input stages, one per byte lane, that see the same
// TVALID / TUSER / TLAST / m_ready / fi_ready / reset and the same frame size.
//
// Three DUT copies: w16 = sd_in_stage #(16) on {hi, lo}; l8 = sd_in_stage #(8) on lo; h8 = sd_in_stage #(8) on hi.
// Every input is free every clock (no protocol assumption at all; frame size anyconst, all 11 bits free).
// Asserted in every reachable state: all control / status outputs of the three copies are identical
// (TREADY, pixel valid / sof / eol, frame-info push and dropped flag, every counter, err_evt, in_busy) and
// w16.m_data == {h8.m_data, l8.m_data}. Unbounded (abc pdr): together with the 8-bit unit tests, the
// system regression and proof P1 (reference model, PXW 8 and 16) this transfers every result about the
// grey-scale input stage to the PCB configuration.
`default_nettype none
module fv_in_stage_lanes (
    input wire        clk,
    input wire        rst_n,
    input wire [15:0] s_axis_tdata,
    input wire        s_axis_tvalid,
    input wire        s_axis_tuser,
    input wire        s_axis_tlast,
    input wire        m_ready,
    input wire        fi_ready
);
    (* anyconst *) reg [10:0] cfg_w;
    (* anyconst *) reg [10:0] cfg_h;

    wire        w_rdy, w_v, w_sof, w_eol, w_fv, w_fd, w_ev, w_busy;
    wire [15:0] w_d;
    wire [31:0] w_fc, w_ec, w_dc, w_sc;
    wire        l_rdy, l_v, l_sof, l_eol, l_fv, l_fd, l_ev, l_busy;
    wire [7:0]  l_d;
    wire [31:0] l_fc, l_ec, l_dc, l_sc;
    wire        h_rdy, h_v, h_sof, h_eol, h_fv, h_fd, h_ev, h_busy;
    wire [7:0]  h_d;
    wire [31:0] h_fc, h_ec, h_dc, h_sc;

    sd_in_stage #(.PXW(16)) w16 (
        .clk(clk), .rst_n(rst_n), .cfg_w(cfg_w), .cfg_h(cfg_h),
        .s_axis_tdata(s_axis_tdata), .s_axis_tvalid(s_axis_tvalid), .s_axis_tready(w_rdy),
        .s_axis_tuser(s_axis_tuser), .s_axis_tlast(s_axis_tlast),
        .m_valid(w_v), .m_ready(m_ready), .m_data(w_d), .m_sof(w_sof), .m_eol(w_eol),
        .fi_valid(w_fv), .fi_ready(fi_ready), .fi_dropped(w_fd),
        .frame_cnt(w_fc), .err_cnt(w_ec), .drop_cnt(w_dc), .stall_cnt(w_sc), .err_evt(w_ev), .in_busy(w_busy));
    sd_in_stage #(.PXW(8)) l8 (
        .clk(clk), .rst_n(rst_n), .cfg_w(cfg_w), .cfg_h(cfg_h),
        .s_axis_tdata(s_axis_tdata[7:0]), .s_axis_tvalid(s_axis_tvalid), .s_axis_tready(l_rdy),
        .s_axis_tuser(s_axis_tuser), .s_axis_tlast(s_axis_tlast),
        .m_valid(l_v), .m_ready(m_ready), .m_data(l_d), .m_sof(l_sof), .m_eol(l_eol),
        .fi_valid(l_fv), .fi_ready(fi_ready), .fi_dropped(l_fd),
        .frame_cnt(l_fc), .err_cnt(l_ec), .drop_cnt(l_dc), .stall_cnt(l_sc), .err_evt(l_ev), .in_busy(l_busy));
    sd_in_stage #(.PXW(8)) h8 (
        .clk(clk), .rst_n(rst_n), .cfg_w(cfg_w), .cfg_h(cfg_h),
        .s_axis_tdata(s_axis_tdata[15:8]), .s_axis_tvalid(s_axis_tvalid), .s_axis_tready(h_rdy),
        .s_axis_tuser(s_axis_tuser), .s_axis_tlast(s_axis_tlast),
        .m_valid(h_v), .m_ready(m_ready), .m_data(h_d), .m_sof(h_sof), .m_eol(h_eol),
        .fi_valid(h_fv), .fi_ready(fi_ready), .fi_dropped(h_fd),
        .frame_cnt(h_fc), .err_cnt(h_ec), .drop_cnt(h_dc), .stall_cnt(h_sc), .err_evt(h_ev), .in_busy(h_busy));

`ifdef FORMAL
    reg f_past = 1'b0;
    always @(posedge clk) f_past <= 1'b1;
    always @* if (!f_past) assume (!rst_n);

    wire [135:0] w_ctl = {w_rdy, w_v, w_sof, w_eol, w_fv, w_fd, w_ev, w_busy, w_fc, w_ec, w_dc, w_sc};
    wire [135:0] l_ctl = {l_rdy, l_v, l_sof, l_eol, l_fv, l_fd, l_ev, l_busy, l_fc, l_ec, l_dc, l_sc};
    wire [135:0] h_ctl = {h_rdy, h_v, h_sof, h_eol, h_fv, h_fd, h_ev, h_busy, h_fc, h_ec, h_dc, h_sc};
    always @(posedge clk) begin
        if (f_past) begin
            assert (w_ctl == l_ctl);
            assert (w_ctl == h_ctl);
            assert (w_d == {h_d, l_d});
        end
    end
`endif
endmodule
`default_nettype wire
