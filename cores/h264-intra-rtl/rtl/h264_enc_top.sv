// h264_enc_top.sv -- H.264 Baseline intra-only encoder (Intra16x16 + optional Intra4x4, CAVLC, deblocking).
//   s_axis_video : AXI4-Stream video 4:2:2 (UG934: [7:0]=Y, [15:8]=Cb/Cr), TUSER=SOF, TLAST=EOL
//   m_axis_bs    : Annex-B byte stream, TLAST on the last byte of every picture
//   m_axis_rec   : debug reconstruction, 32-bit words, per MB 64 Y + 16 Cb + 16 Cr words
//                  (raster inside the MB, MBs in raster order), TUSER on the first word of a
//                  picture, TLAST on the last word of every MB
//   s_axil       : CSR (see docs/rtl_interfaces.md)
module h264_enc_top #(
    parameter int MAX_W = 2048,
    parameter int MAX_H = 2048,
    parameter int P_MAX_W = 176,      // P pictures up to this size (on-chip reference store, Stretch 6)
    parameter int P_MAX_H = 144
) (
    input  logic        clk,
    input  logic        rst_n,
    input  logic [15:0] s_axis_video_tdata,
    input  logic        s_axis_video_tvalid,
    output logic        s_axis_video_tready,
    input  logic        s_axis_video_tuser,
    input  logic        s_axis_video_tlast,
    output logic [7:0]  m_axis_bs_tdata,
    output logic        m_axis_bs_tvalid,
    input  logic        m_axis_bs_tready,
    output logic        m_axis_bs_tlast,
    output logic [31:0] m_axis_rec_tdata,
    output logic        m_axis_rec_tvalid,
    input  logic        m_axis_rec_tready,
    output logic        m_axis_rec_tlast,
    output logic        m_axis_rec_tuser,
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
    // ---------------- CSR
    logic        cfg_enable, cfg_rec_en, cfg_dbk, cfg_i4, cfg_rc;
    logic [31:0] cfg_rc_target;
    logic [5:0]  cfg_qp_min, cfg_qp_max, rc_q_cur, rc_q_prev;
    logic [15:0] rc_fd;
    logic        row_rc, cfg_pen, row_pen, cfg_cab;
    logic [1:0]  cfg_cidc;
    logic [7:0]  cfg_slr;
    logic [10:0] row_cab;
    logic [7:0]  cfg_gop, row_gop;
    localparam int RAW = $clog2(P_MAX_W * P_MAX_H * 3 / 8);
    logic           ref_bank, dbk_pop;
    logic [RAW-1:0] ref_addr;
    logic [31:0]    ref_data;
    logic [15:0]    ref_dpc;
    logic [5:0]  cfg_qp;
    logic [11:0] cfg_width, cfg_height;
    logic [4:0]  err_flags, err_pulse;
    logic        frame_err, fe_busy, core_busy, bs_busy, dbk_busy;
    logic        frame_done, byte_pulse;

    assign byte_pulse = m_axis_bs_tvalid && m_axis_bs_tready;
    assign frame_done = byte_pulse && m_axis_bs_tlast;

    h264_axil_csr u_csr (
        .clk(clk), .rst_n(rst_n),
        .s_axil_awaddr(s_axil_awaddr), .s_axil_awvalid(s_axil_awvalid), .s_axil_awready(s_axil_awready),
        .s_axil_wdata(s_axil_wdata), .s_axil_wstrb(s_axil_wstrb), .s_axil_wvalid(s_axil_wvalid),
        .s_axil_wready(s_axil_wready), .s_axil_bresp(s_axil_bresp), .s_axil_bvalid(s_axil_bvalid),
        .s_axil_bready(s_axil_bready), .s_axil_araddr(s_axil_araddr), .s_axil_arvalid(s_axil_arvalid),
        .s_axil_arready(s_axil_arready), .s_axil_rdata(s_axil_rdata), .s_axil_rresp(s_axil_rresp),
        .s_axil_rvalid(s_axil_rvalid), .s_axil_rready(s_axil_rready),
        .frame_done(frame_done), .byte_pulse(byte_pulse), .err_pulse(err_pulse), .frame_err(frame_err),
        .busy(fe_busy | core_busy | bs_busy | dbk_busy),
        .cfg_enable(cfg_enable), .cfg_rec_en(cfg_rec_en), .cfg_dbk(cfg_dbk), .cfg_i4(cfg_i4), .cfg_rc(cfg_rc), .cfg_pen(cfg_pen), .cfg_cab(cfg_cab), .cfg_cidc(cfg_cidc), .cfg_slr(cfg_slr), .cfg_gop(cfg_gop), .cfg_rc_target(cfg_rc_target),
        .cfg_qp_min(cfg_qp_min), .cfg_qp_max(cfg_qp_max), .rc_qp(rc_q_cur),
        .cfg_qp(cfg_qp), .cfg_width(cfg_width), .cfg_height(cfg_height));

    // ---------------- frame-level rate control (Stretch 4)
    h264_rc u_rc (.clk(clk), .rst_n(rst_n), .rc_en(cfg_rc), .cfg_qp(cfg_qp), .target(cfg_rc_target),
                  .qp_min(cfg_qp_min), .qp_max(cfg_qp_max), .byte_pulse(byte_pulse), .frame_done(frame_done),
                  .q_cur(rc_q_cur), .q_prev(rc_q_prev), .fd(rc_fd));

    // ---------------- front-end (AXIS 4:2:2 -> MB-row buffers, 4:2:0)
    logic        fe_tready;
    logic        row_valid, row_bank, row_first, row_last, row_release;
    logic [7:0]  row_w_mbs, row_h_mbs, row_mby;
    logic [5:0]  row_qp;
    logic        row_dbk, row_i4;
    logic [5:0]  row_crop;
    logic        ly_bank, c_bank, c_comp;
    logic [3:0]  ly_y;
    logic [8:0]  ly_xw;
    logic [2:0]  c_y;
    logic [7:0]  c_xw;
    logic [31:0] ly_data, c_data;

    assign s_axis_video_tready = fe_tready & cfg_enable;
    h264_frontend #(.MAX_W(MAX_W), .MAX_H(MAX_H)) u_fe (
        .clk(clk), .rst_n(rst_n),
        .s_tdata(s_axis_video_tdata), .s_tuser(s_axis_video_tuser), .s_tlast(s_axis_video_tlast),
        .s_tvalid(s_axis_video_tvalid & cfg_enable), .s_tready(fe_tready),
        .cfg_width(cfg_width), .cfg_height(cfg_height), .cfg_qp(cfg_qp), .cfg_dbk(cfg_dbk), .cfg_i4(cfg_i4), .cfg_rc(cfg_rc), .cfg_pen(cfg_pen), .cfg_cab({cfg_slr, cfg_cidc, cfg_cab}), .cfg_gop(cfg_gop),
        .row_valid(row_valid), .row_bank(row_bank), .row_first(row_first), .row_last(row_last),
        .row_w_mbs(row_w_mbs), .row_h_mbs(row_h_mbs), .row_qp(row_qp), .row_dbk(row_dbk), .row_i4(row_i4), .row_rc(row_rc), .row_pen(row_pen), .row_cab(row_cab), .row_gop(row_gop), .row_crop(row_crop), .row_mby(row_mby),
        .row_release(row_release),
        .ly_bank(ly_bank), .ly_y(ly_y), .ly_xw(ly_xw), .ly_data(ly_data),
        .c_bank(c_bank), .c_comp(c_comp), .c_y(c_y), .c_xw(c_xw), .c_data(c_data),
        .err_flags(err_flags), .err_pulse(err_pulse), .frame_err(frame_err), .busy(fe_busy));

    // ---------------- stage A: prediction / transform / reconstruction
    logic [1:0]  pkt_full;
    logic [152:0] pkt_meta0, pkt_meta1;
    logic        pkt_release, pkt_rel_bank, lbb_bank;
    logic [6:0]  lbb_addr;
    logic [51:0] lbb_data;
    logic [31:0] r_tdata;
    logic        r_tvalid, r_tready, r_tlast, r_tuser;
    logic [71:0] r_tmeta;
    h264_mb_core #(.MAX_W(MAX_W), .P_MAX_W(P_MAX_W), .P_MAX_H(P_MAX_H)) u_core (
        .clk(clk), .rst_n(rst_n),
        .row_valid(row_valid), .row_bank(row_bank), .row_first(row_first), .row_last(row_last),
        .row_w_mbs(row_w_mbs), .row_h_mbs(row_h_mbs), .row_mby(row_mby), .row_qp(row_qp), .row_dbk(row_dbk),
        .row_i4(row_i4), .row_crop(row_crop), .row_rc(row_rc),
        .rc_q_cur(rc_q_cur), .rc_q_prev(rc_q_prev), .rc_fd(rc_fd), .row_pen(row_pen), .row_cab(row_cab), .row_gop(row_gop),
        .ref_bank(ref_bank), .ref_addr(ref_addr), .ref_data(ref_data), .ref_dpc(ref_dpc), .row_release(row_release),
        .ly_bank(ly_bank), .ly_y(ly_y), .ly_xw(ly_xw), .ly_data(ly_data),
        .c_bank(c_bank), .c_comp(c_comp), .c_y(c_y), .c_xw(c_xw), .c_data(c_data),
        .pkt_full(pkt_full), .pkt_meta0(pkt_meta0), .pkt_meta1(pkt_meta1),
        .pkt_release(pkt_release), .pkt_rel_bank(pkt_rel_bank),
        .lbb_bank(lbb_bank), .lbb_addr(lbb_addr), .lbb_data(lbb_data),
        .rec_tdata(r_tdata), .rec_tvalid(r_tvalid), .rec_tready(r_tready),
        .rec_tlast(r_tlast), .rec_tuser(r_tuser), .rec_tmeta(r_tmeta), .rec_en(1'b1),
        .busy(core_busy));

    // ---------------- in-loop deblocking of the reconstruction -> decoder-output picture
    h264_deblock #(.MAX_W(MAX_W)) u_dbk (
        .clk(clk), .rst_n(rst_n),
        .s_tdata(r_tdata), .s_tvalid(r_tvalid), .s_tready(r_tready), .s_tlast(r_tlast), .s_tuser(r_tuser),
        .s_tmeta(r_tmeta),
        .m_tdata(m_axis_rec_tdata), .m_tvalid(m_axis_rec_tvalid), .m_tready(m_axis_rec_tready),
        .m_tlast(m_axis_rec_tlast), .m_tuser(m_axis_rec_tuser), .out_en(cfg_rec_en), .m_tpop(dbk_pop),
        .busy(dbk_busy));

    // ---------------- reference picture store (P pictures): every decoder-output word
    h264_refstore #(.P_MAX_W(P_MAX_W), .P_MAX_H(P_MAX_H)) u_ref (
        .clk(clk), .rst_n(rst_n),
        .pic_in(r_tvalid && r_tready && r_tuser), .pic_w_mbs(r_tmeta[15:8]), .pic_h_mbs(r_tmeta[7:0]),
        .o_pop(dbk_pop), .o_data(m_axis_rec_tdata), .o_first(m_axis_rec_tuser), .o_last_mb(m_axis_rec_tlast),
        .rd_bank(ref_bank), .rd_addr(ref_addr), .rd_data(ref_data), .dpc(ref_dpc));

    // ---------------- stage B: syntax + CAVLC + bit packing + emulation prevention
    h264_bs_ctrl #(.MAX_W(MAX_W)) u_bs (
        .clk(clk), .rst_n(rst_n),
        .pkt_full(pkt_full), .pkt_meta0(pkt_meta0), .pkt_meta1(pkt_meta1),
        .pkt_release(pkt_release), .pkt_rel_bank(pkt_rel_bank),
        .lbb_bank(lbb_bank), .lbb_addr(lbb_addr), .lbb_data(lbb_data),
        .m_tdata(m_axis_bs_tdata), .m_tvalid(m_axis_bs_tvalid), .m_tready(m_axis_bs_tready),
        .m_tlast(m_axis_bs_tlast), .busy(bs_busy));

    logic unused;
    assign unused = ^err_flags;
endmodule
