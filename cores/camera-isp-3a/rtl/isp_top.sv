// isp_top -- 1 pixel/clock camera ISP (docs/spec.md).
//
// s_axis -> frame_guard -> blc -> win5#1 -> dpc -> (awb_stats) -> wb -> win5#2
//        -> demosaic -> ccm -> gamma -> csc -> skid_buffer -> m_axis
//
// Flow control (spec §2): one global clock enable `ce` = the output skid
// buffer's registered in_ready (forced to 1 during the datapath reset).  Every datapath register advances only on
// ce; valid bits travel with the data.  s_axis_tready = ce & guard_ready.
// frame_guard accepts an SOF only when the pipeline is empty:
//   pipe_empty = (no pixel in flight between the guard output and the csc
//                 output: exact counter) & !win5#1.busy & !win5#2.busy.
// At that moment (start strobe) all RW registers are copied to the shadow set.
// Pixel sideband: drop flag (fill pixels of an aborted frame); beats whose
// centre has drop=1 are not pushed into the skid buffer.
//
// Datapath reset = rst | CTRL.soft_reset, stretched to 32 cycles so every
// pipeline register (including ones without reset) is flushed with ce=1.
// The output skid buffer (the m_axis interface state) is reset by the hard
// reset only: a soft reset never withdraws a beat that is already offered on
// m_axis (AXI4-Stream), and nothing is pushed into it during the stretch.
// A soft reset that hits a frame in flight (started, and its last pixel not
// yet in the skid buffer) counts as an aborted frame: FRAMES_DROPPED++ and
// the sticky STATUS.soft_abort (spec §3.1).
module isp_top #(
    parameter MAX_W = 2048,
    parameter MAX_H = 2048,
    // RST_REG = 1 (2 px/clk wrapper): `rst` arrives one clock early and is registered here into two
    // copies, control (register file, shadow latch, frame_guard, skid buffer, ce, soft-reset
    // counter) and datapath, so each can be placed next to its loads.  Both leave reset in the same
    // cycle, i.e. the behaviour equals RST_REG = 0 fed with the registered reset (bug_log #41).
    parameter RST_REG = 0
) (
    input  logic         clk,
    input  logic         rst,
    // AXI4-Stream in (RAW)
    /* verilator lint_off UNUSEDSIGNAL */
    input  logic [15:0]  s_axis_tdata,     // only [11:0] used (RAW_BITS <= 12)
    /* verilator lint_on UNUSEDSIGNAL */
    input  logic         s_axis_tuser,
    input  logic         s_axis_tlast,
    input  logic         s_axis_tvalid,
    output logic         s_axis_tready,
    // AXI4-Stream out (YCbCr / RGB 4:4:4, UG934)
    output logic [23:0]  m_axis_tdata,
    output logic         m_axis_tuser,
    output logic         m_axis_tlast,
    output logic         m_axis_tvalid,
    input  logic         m_axis_tready,
    // AXI4-Lite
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
    // debug taps
    output logic         dbg_dem_valid,
    output logic [35:0]  dbg_dem_rgb,
    output logic         dbg_gam_valid,
    output logic [23:0]  dbg_gam_rgb,
    output logic         irq,
    output logic [11:0]  cfg_width_live      // live (clamped) WIDTH register, for the 2 px/clk stripe wrapper
);
    // reset copies (RST_REG, see the parameter)
    logic rst_c, rst_d;
    generate
        if (RST_REG) begin : rr
            (* keep *) logic rc_q, rd_q;
            (* keep *) always_ff @(posedge clk) rc_q <= rst;
            (* keep *) always_ff @(posedge clk) rd_q <= rst;
            assign rst_c = rc_q;
            assign rst_d = rd_q;
        end else begin : rw
            assign rst_c = rst;
            assign rst_d = rst;
        end
    endgenerate

// isp_regs.svh holds module-scoped localparams and has no include guard, so
// every including module gets its own copy (docs/bug_log.md #2).
/* verilator lint_off UNUSEDPARAM */
`include "isp_regs.svh"
/* verilator lint_on UNUSEDPARAM */

    // ------------------------------------------------------------------
    // datapath reset (hard reset or CTRL.soft_reset, stretched)
    // ------------------------------------------------------------------
    logic       soft_reset;
    logic [4:0] rst_cnt;
    logic       dp_rst, dp_rst_c;          // datapath / control copies (equal in time)
    logic       flush_next;              // rst_cnt != 0 in the next cycle
    assign flush_next = rst_c || soft_reset || (rst_cnt > 5'd1);
    always_ff @(posedge clk) begin
        if (rst_c || soft_reset) rst_cnt <= 5'd31;
        else if (rst_cnt != 5'd0) rst_cnt <= rst_cnt - 5'd1;
    end
    // rst_cnt is only meaningful once rst_c has been asserted (power-on reset)
    assign dp_rst   = rst_d || (rst_cnt != 5'd0);
    assign dp_rst_c = rst_c || (rst_cnt != 5'd0);

    // ------------------------------------------------------------------
    // registers
    // ------------------------------------------------------------------
    logic         l_enable;
    logic [7:0]   l_bypass;
    logic [11:0]  l_lsc_cx, l_lsc_cy;
    logic [47:0]  l_lsc_k;
    logic [1:0]   l_csc_mode;
    logic [11:0]  l_xoff, l_sx0, l_sx1;
    logic [27:0]  l_af_win;
    logic [31:0]  l_af_zone;
    logic [11:0]  l_width, l_height, l_dpc_t, l_dark, l_sat;
    logic [3:0]   l_raw_bits;
    logic [1:0]   l_phase;
    logic [47:0]  l_bl;
    logic [35:0]  l_wb;
    logic         l_dem_mode;
    logic [143:0] l_ccm;
    logic [1:0]   lut_sel;
    logic [11:0]  lut_addr;
    logic         lut_we;
    logic [7:0]   lut_wdata, lut_rdata;
    logic [3:0]   err_sticky, err_clr, g_err;
    logic         g_start, g_abort, g_in_frame;
    logic         ev_frame_out, st_done, st_accept, ev_soft_abort;
    logic [107:0] st_sum;
    logic [65:0]  st_cnt;
    logic [5:0]   hist_idx;
    logic [6:0]   af_idx;
    logic [31:0]  af_data;
    logic [22:0]  hist_data;

    axil_regs u_regs (
        .clk, .rst(rst_c),
        .s_axil_awaddr, .s_axil_awvalid, .s_axil_awready,
        .s_axil_wdata, .s_axil_wstrb, .s_axil_wvalid, .s_axil_wready,
        .s_axil_bresp, .s_axil_bvalid, .s_axil_bready,
        .s_axil_araddr, .s_axil_arvalid, .s_axil_arready,
        .s_axil_rdata, .s_axil_rresp, .s_axil_rvalid, .s_axil_rready,
        .cfg_enable(l_enable), .cfg_bypass(l_bypass), .cfg_width(l_width), .cfg_height(l_height),
        .cfg_raw_bits(l_raw_bits), .cfg_cfa_phase(l_phase), .cfg_dpc_t(l_dpc_t), .cfg_bl(l_bl),
        .cfg_wb_gain(l_wb), .cfg_dem_mode(l_dem_mode), .cfg_ccm(l_ccm), .cfg_csc_mode(l_csc_mode),
        .cfg_lsc_cx(l_lsc_cx), .cfg_lsc_cy(l_lsc_cy), .cfg_lsc_k(l_lsc_k),
        .cfg_xoff(l_xoff), .cfg_sx0(l_sx0), .cfg_sx1(l_sx1),
        .cfg_af_win(l_af_win), .cfg_af_zone(l_af_zone), .af_idx, .af_data,
        .cfg_dark_thr(l_dark), .cfg_sat_thr(l_sat), .soft_reset(soft_reset),
        .lut_sel, .lut_addr, .lut_we, .lut_wdata, .lut_rdata,
        .err_sticky, .err_clr, .ev_error(|g_err), .ev_frame_in(g_start), .ev_frame_drop(g_abort),
        .ev_soft_abort, .ev_frame_out, .ev_stats_done(st_done), .stats_accept(st_accept), .in_frame(g_in_frame),
        .stats_sum(st_sum), .stats_cnt(st_cnt), .hist_idx, .hist_data, .irq
    );

    // ------------------------------------------------------------------
    // shadow set (latched at the frame-start strobe)
    // ------------------------------------------------------------------
    localparam integer SHW = 8 + 12 + 12 + 4 + 2 + 12 + 48 + 36 + 1 + 144 + 2 + 12 + 12 + 12 + 12 + 48 + 36 + 28 + 32;   // 473
    localparam [SHW-1:0] SH_RST = {
        R_CTRL[15:8], R_WIDTH[11:0], R_HEIGHT[11:0], R_RAW_BITS[3:0], R_CFA_PHASE[1:0], R_DPC_T[11:0],
        R_BL3[11:0], R_BL2[11:0], R_BL1[11:0], R_BL0[11:0],
        R_WB_GAIN_B[11:0], R_WB_GAIN_G[11:0], R_WB_GAIN_R[11:0],
        R_DEMOSAIC_MODE[0],
        R_CCM8[15:0], R_CCM7[15:0], R_CCM6[15:0], R_CCM5[15:0], R_CCM4[15:0],
        R_CCM3[15:0], R_CCM2[15:0], R_CCM1[15:0], R_CCM0[15:0],
        R_CSC_MODE[1:0], R_AWB_DARK_THR[11:0], R_AWB_SAT_THR[11:0],
        R_LSC_CX[11:0], R_LSC_CY[11:0], R_LSC_K3[11:0], R_LSC_K2[11:0], R_LSC_K1[11:0], R_LSC_K0[11:0],
        R_X_OFFSET[11:0], R_STATS_X0[11:0], R_STATS_X1[11:0], R_AF_WIN[27:0], R_AF_ZONE};

    logic [7:0]   s_bypass;
    logic [11:0]  s_lsc_cx, s_lsc_cy;
    logic [47:0]  s_lsc_k;
    logic [1:0]   s_csc_mode;
    logic [11:0]  s_xoff, s_sx0, s_sx1;
    /* verilator lint_off UNUSEDSIGNAL */
    logic [27:0]  s_af_win;              // [15:12] always 0 (unused field)
    /* verilator lint_on UNUSEDSIGNAL */
    logic [31:0]  s_af_zone;
    logic [11:0]  s_width, s_height, s_dpc_t, s_dark, s_sat;
    logic [3:0]   s_raw_bits;
    logic [1:0]   s_phase;
    logic [47:0]  s_bl;
    logic [35:0]  s_wb;
    logic         s_dem_mode;
    logic [143:0] s_ccm;

    // WIDTH/HEIGHT clamped to 2..MAX before the shadow latch (same clamp as
    // inside frame_guard), so the window generators never see an out-of-range size.
    localparam [11:0] MAXW12 = MAX_W;
    localparam [11:0] MAXH12 = MAX_H;
    logic [11:0] l_width_c, l_height_c;
    assign l_width_c  = (l_width  < 12'd2) ? 12'd2 : (l_width  > MAXW12) ? MAXW12 : l_width;
    assign l_height_c = (l_height < 12'd2) ? 12'd2 : (l_height > MAXH12) ? MAXH12 : l_height;
    assign cfg_width_live = l_width_c;

    shadow_regs #(.W(SHW), .RST(SH_RST)) u_shadow (
        .clk, .rst(rst_c), .latch(g_start),
        .live  ({l_bypass, l_width_c, l_height_c, l_raw_bits, l_phase, l_dpc_t, l_bl, l_wb,
                 l_dem_mode, l_ccm, l_csc_mode, l_dark, l_sat, l_lsc_cx, l_lsc_cy, l_lsc_k, l_xoff, l_sx0, l_sx1, l_af_win, l_af_zone}),
        .shadow({s_bypass, s_width, s_height, s_raw_bits, s_phase, s_dpc_t, s_bl, s_wb,
                 s_dem_mode, s_ccm, s_csc_mode, s_dark, s_sat, s_lsc_cx, s_lsc_cy, s_lsc_k, s_xoff, s_sx0, s_sx1, s_af_win, s_af_zone})
    );

    // bypass bits: {lsc, csc, gamma, ccm, demosaic, wb, dpc, blc}
    wire byp_blc = s_bypass[0], byp_dpc = s_bypass[1], byp_wb = s_bypass[2], byp_dem = s_bypass[3],
         byp_ccm = s_bypass[4], byp_gam = s_bypass[5], byp_csc = s_bypass[6], byp_lsc = s_bypass[7];

    // ------------------------------------------------------------------
    // global clock enable and pipeline-empty tracking
    // ------------------------------------------------------------------
    logic ce;
    logic pipe_empty;
    logic g_emit;
    logic f_valid;
    logic w1_busy, w2_busy;
    localparam integer IFW = $clog2(5 * MAX_W + 256) + 1;
    logic [IFW-1:0] inflight;

    pipe_track #(.IFW(IFW)) u_track (
        .clk, .rst(dp_rst), .ce, .emit(g_emit), .out_valid(f_valid), .w1_busy, .w2_busy,
        .inflight, .pipe_empty
    );

    // ------------------------------------------------------------------
    // frame guard
    // ------------------------------------------------------------------
    logic        g_valid, g_drop, g_xodd, g_yodd, g_ready;
    logic [11:0] g_data;

    frame_guard #(.MAX_W(MAX_W), .MAX_H(MAX_H)) u_guard (
        .clk, .rst(dp_rst_c), .sticky_rst(rst_c), .ce, .enable(l_enable), .pipe_empty,
        .cfg_width(l_width), .cfg_height(l_height),
        .s_valid(s_axis_tvalid), .s_data(s_axis_tdata[11:0]), .s_sof(s_axis_tuser), .s_eol(s_axis_tlast),
        .s_ready(g_ready),
        .emit(g_emit), .o_valid(g_valid), .o_data(g_data), .o_drop(g_drop), .o_xodd(g_xodd), .o_yodd(g_yodd),
        .start(g_start), .abort(g_abort), .err(g_err), .err_sticky, .err_clr, .in_frame(g_in_frame)
    );
    assign s_axis_tready = g_ready;     // already qualified by ce inside the guard

    // ------------------------------------------------------------------
    // BLC
    // ------------------------------------------------------------------
    logic        b_valid, b_drop;
    logic [11:0] b_data;
    blc u_blc (
        .clk, .rst(dp_rst), .ce,
        .in_valid(g_valid), .in_data(g_data), .in_drop(g_drop), .in_xodd(g_xodd), .in_yodd(g_yodd),
        .raw_bits(s_raw_bits), .bl(s_bl), .bypass(byp_blc),
        .out_valid(b_valid), .out_data(b_data), .out_drop(b_drop)
    );

    // ------------------------------------------------------------------
    // lens-shading correction (stretch goal; identity at reset: K = 0)
    // ------------------------------------------------------------------
    logic        ls_valid, ls_drop;
    logic [11:0] ls_data;
    lsc u_lsc (
        .clk, .rst(dp_rst), .ce, .width(s_width), .height(s_height),
        .cx(s_lsc_cx), .cy(s_lsc_cy), .k(s_lsc_k), .bypass(byp_lsc), .xoff(s_xoff),
        .in_valid(b_valid), .in_data(b_data), .in_drop(b_drop),
        .out_valid(ls_valid), .out_data(ls_data), .out_drop(ls_drop)
    );

    // ------------------------------------------------------------------
    // window #1 + DPC
    // ------------------------------------------------------------------
    logic         w1_valid, w1_sb, w1_sof, w1_eol, w1_eof;
    logic [299:0] w1_win;
    logic [10:0]  w1_x, w1_y;
    win5 #(.DW(12), .SBW(1), .MAXW(MAX_W)) u_win1 (
        .clk, .rst(dp_rst), .ce, .width(s_width), .height(s_height),
        .in_valid(ls_valid), .in_data(ls_data), .in_sb(ls_drop),
        .out_valid(w1_valid), .out_win(w1_win), .out_sb(w1_sb), .out_x(w1_x), .out_y(w1_y),
        .out_sof(w1_sof), .out_eol(w1_eol), .out_eof(w1_eof), .busy(w1_busy)
    );

    logic        d_valid, d_fire, d_sb, d_sof, d_eof;
    logic [11:0] d_pix;
    /* verilator lint_off UNUSEDSIGNAL */
    logic        d_eol;                 // not needed after DPC (win5#2 regenerates framing)
    logic [10:0] d_x, d_y;              // only the parities are used
    /* verilator lint_on UNUSEDSIGNAL */
    dpc #(.SBW(1)) u_dpc (
        .clk, .rst(dp_rst), .ce,
        .in_valid(w1_valid), .in_win(w1_win), .in_sb(w1_sb), .in_x(w1_x), .in_y(w1_y),
        .in_sof(w1_sof), .in_eol(w1_eol), .in_eof(w1_eof), .dpc_t(s_dpc_t), .bypass(byp_dpc),
        .out_valid(d_valid), .out_pix(d_pix), .out_fire(d_fire), .out_sb(d_sb), .out_x(d_x), .out_y(d_y),
        .out_sof(d_sof), .out_eol(d_eol), .out_eof(d_eof)
    );

    logic eof_push;                      // a frame's last pixel enters the output buffer (below)

    // ------------------------------------------------------------------
    // AWB statistics (post-DPC, pre-WB)
    // ------------------------------------------------------------------
    // statistics are published when the frame's last pixel enters the output
    // buffer (eof_push, below): a frame counted as soft-aborted never publishes
    // statistics; the visible bank is reset by the hard reset only (spec §3.4)
    // statistics column window (global x = local x + X_OFFSET), used by the 2 px/clk stripes
    logic        st_xin;
    logic [12:0] st_gx;
    assign st_gx  = {2'b00, d_x} + {1'b0, s_xoff};
    assign st_xin = (st_gx >= {1'b0, s_sx0}) && (st_gx < {1'b0, s_sx1});

    awb_stats u_stats (
        .clk, .rst(dp_rst), .vis_rst(rst_d), .ce, .commit(eof_push),
        .in_valid(d_valid), .in_pix(d_pix), .in_drop(d_sb), .in_xodd(d_x[0]), .in_yodd(d_y[0]),
        .in_xin(st_xin),
        .in_sof(d_sof), .in_eof(d_eof), .cfa_phase(s_phase), .dark_thr(s_dark), .sat_thr(s_sat),
        .done(st_done), .accept(st_accept), .sum_vis(st_sum), .cnt_vis(st_cnt)
    );

    // ------------------------------------------------------------------
    // WB
    // ------------------------------------------------------------------
    logic        wb_valid, wb_sb;
    logic [11:0] wb_data;
    wb u_wb (
        .clk, .rst(dp_rst), .ce,
        .in_valid(d_valid), .in_data(d_pix), .in_sb(d_sb), .in_xodd(d_x[0]), .in_yodd(d_y[0]),
        .cfa_phase(s_phase), .gains(s_wb), .bypass(byp_wb),
        .out_valid(wb_valid), .out_data(wb_data), .out_sb(wb_sb)
    );

    // ------------------------------------------------------------------
    // window #2 + demosaic
    // ------------------------------------------------------------------
    logic         w2_valid, w2_sb, w2_sof, w2_eol, w2_eof;
    logic [299:0] w2_win;
    logic [10:0]  w2_x, w2_y;
    win5 #(.DW(12), .SBW(1), .MAXW(MAX_W)) u_win2 (
        .clk, .rst(dp_rst), .ce, .width(s_width), .height(s_height),
        .in_valid(wb_valid), .in_data(wb_data), .in_sb(wb_sb),
        .out_valid(w2_valid), .out_win(w2_win), .out_sb(w2_sb), .out_x(w2_x), .out_y(w2_y),
        .out_sof(w2_sof), .out_eol(w2_eol), .out_eof(w2_eof), .busy(w2_busy)
    );

    logic        dm_valid, dm_sb, dm_sof, dm_eol, dm_eof;
    logic [35:0] dm_rgb;
    /* verilator lint_off UNUSEDSIGNAL */
    logic [10:0] dm_x, dm_y;
    logic        d_fire_unused;
    assign d_fire_unused = d_fire;
    /* verilator lint_on UNUSEDSIGNAL */
    demosaic #(.SBW(1)) u_dem (
        .clk, .rst(dp_rst), .ce,
        .in_valid(w2_valid), .in_win(w2_win), .in_sb(w2_sb), .in_x(w2_x), .in_y(w2_y),
        .in_sof(w2_sof), .in_eol(w2_eol), .in_eof(w2_eof),
        .cfa_phase(s_phase), .mode(s_dem_mode), .bypass(byp_dem),
        .out_valid(dm_valid), .out_rgb(dm_rgb), .out_sb(dm_sb), .out_x(dm_x), .out_y(dm_y),
        .out_sof(dm_sof), .out_eol(dm_eol), .out_eof(dm_eof)
    );

    assign dbg_dem_valid = ce && dm_valid && !dm_sb;
    assign dbg_dem_rgb   = dm_rgb;

    // ------------------------------------------------------------------
    // CCM -> gamma -> CSC   (sideband {eof, eol, sof, drop})
    // ------------------------------------------------------------------
    logic        c_valid;
    logic [35:0] c_rgb;
    logic [3:0]  c_sb;
    ccm #(.SBW(4)) u_ccm (
        .clk, .rst(dp_rst), .ce,
        .in_valid(dm_valid), .in_rgb(dm_rgb), .in_sb({dm_eof, dm_eol, dm_sof, dm_sb}),
        .coef(s_ccm), .bypass(byp_ccm),
        .out_valid(c_valid), .out_rgb(c_rgb), .out_sb(c_sb)
    );

    logic        ga_valid;
    logic [23:0] ga_rgb;
    logic [3:0]  ga_sb;
    gamma #(.SBW(4)) u_gamma (
        .clk, .rst(dp_rst), .ce,
        .in_valid(c_valid), .in_rgb(c_rgb), .in_sb(c_sb), .bypass(byp_gam),
        .out_valid(ga_valid), .out_rgb(ga_rgb), .out_sb(ga_sb),
        .lut_sel, .lut_addr, .lut_we, .lut_wdata, .lut_rdata
    );

    assign dbg_gam_valid = ce && ga_valid && !ga_sb[0];
    assign dbg_gam_rgb   = ga_rgb;

    logic [23:0] f_tdata;
    logic [3:0]  f_sb;
    logic        y_valid;
    logic [7:0]  y_luma;
    logic [3:0]  y_sb;                   // {eof, eol, sof, drop}
    csc #(.SBW(4)) u_csc (
        .clk, .rst(dp_rst), .ce,
        .in_valid(ga_valid), .in_rgb(ga_rgb), .in_sb(ga_sb), .rgb_mode((s_csc_mode == 2'd1) || byp_csc),
        .ycc422((s_csc_mode == 2'd2) && !byp_csc),
        .out_valid(f_valid), .out_tdata(f_tdata), .out_sb(f_sb),
        .luma_valid(y_valid), .luma(y_luma), .luma_sb(y_sb)
    );

    // ------------------------------------------------------------------
    // AE statistics: 64-bin luma histogram, published with the AWB
    // statistics hand-shake (same stats_ready / freeze / overrun semantics)
    // ------------------------------------------------------------------
    // ------------------------------------------------------------------
    // AF statistics (v1.7): [-1 2 -1] contrast per 8 x 6 zones on the luma tap,
    // published with the AWB / AE statistics
    // ------------------------------------------------------------------
    af_stats u_af (
        .clk, .rst(dp_rst), .vis_rst(rst_d), .ce,
        .in_valid(y_valid), .in_y(y_luma), .in_drop(y_sb[0]), .in_sof(y_sb[1]), .in_eol(y_sb[2]), .in_eof(y_sb[3]),
        .xoff(s_xoff), .sx0(s_sx0), .sx1(s_sx1),
        .win_x0(s_af_win[11:0]), .win_y0(s_af_win[27:16]), .zw(s_af_zone[11:0]), .zh(s_af_zone[23:12]),
        .core(s_af_zone[31:24]), .publish(st_done && st_accept), .rd_idx(af_idx), .rd_data(af_data)
    );

    // column of the CSC luma tap (from SOF/EOL), for the statistics column window
    logic [11:0] h_x, h_xc;
    logic [12:0] h_gx;
    logic        h_xin;
    assign h_xc  = y_sb[1] ? 12'd0 : h_x;
    assign h_gx  = {1'b0, h_xc} + {1'b0, s_xoff};
    assign h_xin = (h_gx >= {1'b0, s_sx0}) && (h_gx < {1'b0, s_sx1});
    always_ff @(posedge clk) begin
        if (dp_rst)                 h_x <= '0;
        else if (ce && y_valid)     h_x <= y_sb[2] ? 12'd0 : h_xc + 12'd1;
    end

    ae_hist u_hist (
        .clk, .rst(dp_rst), .vis_rst(rst_d), .ce,
        .in_valid(y_valid), .in_y(y_luma), .in_drop(y_sb[0] || !h_xin), .in_sof(y_sb[1]),
        .publish(st_done && st_accept),
        .rd_idx(hist_idx), .rd_data(hist_data)
    );

    // ------------------------------------------------------------------
    // output skid buffer (hard reset only).  The global ce is a flop equal to
    // its registered in_ready OR the datapath reset (flush with ce = 1; pushes
    // are blocked then, so the buffer keeps and delivers what it holds).  ce
    // is registered (from in_ready_next / flush_next) rather than an OR gate:
    // it drives every pipeline enable (P&R: the OR cost 4-5 MHz).
    // ------------------------------------------------------------------
    logic [26:0] m_data;
    logic        sk_ready, sk_ready_next, sk_push, ce_r;
    assign sk_push = f_valid && !f_sb[0] && !dp_rst_c;
    skid_buffer #(.W(27)) u_skid (
        .clk, .rst(rst_c),
        .in_valid(sk_push),
        .in_data({f_sb[3], f_sb[2], f_sb[1], f_tdata}),
        .in_ready(sk_ready), .in_ready_next(sk_ready_next),
        .out_valid(m_axis_tvalid), .out_data(m_data), .out_ready(m_axis_tready)
    );
    always_ff @(posedge clk) ce_r <= rst_c || flush_next || sk_ready_next;
    assign ce = ce_r;

    // ------------------------------------------------------------------
    // soft reset of a frame in flight -> aborted frame (spec §3.1)
    // fr_open: from the frame start until its last pixel enters the skid
    // buffer (it is then delivered) or the guard aborts it (already counted).
    // At most one frame is open: a start needs an empty pipeline.  In the
    // soft_reset cycle itself the datapath still runs (dp_rst rises one
    // cycle later), so a start, an abort or the eof push of that cycle are
    // taken into account.
    // ------------------------------------------------------------------
    logic fr_open;
    assign eof_push = sk_push && sk_ready && f_sb[3];
    always_ff @(posedge clk) begin
        if (rst_c || soft_reset)     fr_open <= 1'b0;
        else if (g_start)          fr_open <= 1'b1;
        else if (g_abort || eof_push) fr_open <= 1'b0;
    end
    assign ev_soft_abort = soft_reset && (g_start || (fr_open && !g_abort && !eof_push));
    assign m_axis_tdata = m_data[23:0];
    assign m_axis_tuser = m_data[24];
    assign m_axis_tlast = m_data[25];
    assign ev_frame_out = m_axis_tvalid && m_axis_tready && m_data[26];

`ifndef SYNTHESIS
    // m_axis: AXI4-Stream stability while stalled (masked by the hard reset
    // only: a soft reset must not withdraw a beat); pipeline accounting
    logic        p_stall;
    logic [26:0] p_data;
    always_ff @(posedge clk) begin
        p_stall <= m_axis_tvalid && !m_axis_tready && !rst_c;
        p_data  <= m_data;
        if (!rst_c && p_stall) assert (m_axis_tvalid && m_data == p_data);
        if (!rst_c) assert (!(g_start && g_abort));                       // soft-abort accounting
        if (!rst_c) assert (ce == (sk_ready || dp_rst));                  // registered ce == in_ready | flush
        if (!dp_rst) begin
            assert (!(inflight == '0 && !g_emit && ce && f_valid));     // no underflow
            if (g_start) assert (inflight == '0);
        end
    end

    // frame-counter invariant (spec §3.1, review round 2 N8), every cycle outside the hard reset:
    //   FRAMES_IN == FRAMES_OUT + FRAMES_DROPPED + fr_open + eof_wait
    // fr_open : a frame in flight (started, its last pixel not yet in the output buffer);
    // eof_wait: a delivered frame whose last beat is still in the output buffer (not yet handshaken).
    // Both are 0 at quiescence.  Counted here from the same events as axil_regs.
    integer a_in, a_out, a_drop, a_eofw;
    always_ff @(posedge clk) begin
        if (rst_c) begin
            a_in <= 0; a_out <= 0; a_drop <= 0; a_eofw <= 0;
        end else begin
            a_in   <= a_in + (g_start ? 1 : 0);
            a_out  <= a_out + (ev_frame_out ? 1 : 0);
            a_drop <= a_drop + ((g_abort || ev_soft_abort) ? 1 : 0);
            a_eofw <= a_eofw + (eof_push ? 1 : 0) - (ev_frame_out ? 1 : 0);
            assert (a_in == a_out + a_drop + (fr_open ? 1 : 0) + a_eofw);
            assert (a_eofw == 0 || a_eofw == 1);
        end
    end
`endif
endmodule
