// fbe_top_v2 -- multi-scale, rotation-aware (ORB-style) streaming feature engine
// (docs/spec_v2.md).  Same external ports as v1 fbe_top.
//
// ============================================================================ datapath
//   AXIS in -> fbe_ingress (v1, unchanged) -> level-0 raster skid (2 entries) -> level-0 pin bus
//   level l pin bus -> fbe_v2_level (fbe_fast_nms + fbe_orb_desc, MAX_W >> l)
//                   -> fbe_pyrdown (l < NLEV-1) -> fbe_lvl_raster -> level l+1 pin bus
//   per-level record streams -> round-robin arbiter -> output FIFO (322-bit entries)
//   -> fbe_v2_out (1 or 5 beats per entry, TLAST from the entry) -> AXIS out
//   footer sequencer: after every frame (normal or aborted) NLEV footers in level order,
//   TLAST on the last one; irq_frame_done pulses with the last footer.
//
// ============================================================================ stall network
// Every stall input below is a register or a small AND/OR of registers (no combinational
// path from one level's adv to another level's stall):
//   * every level: adv_l = go_l & adv_ok_l, where adv_ok_l is fbe_orb_desc's REGISTERED,
//               conservative permission (adv_ok = 1 guarantees stall_req = 0, asserted), and the
//               AND is replicated per consumer (fbe_v2_advbuf, keep_hierarchy) so that no single
//               LUT drives the whole level's enable fanout.
//   * level 0:  go0 = register: skid not empty next cycle && !stall_up1 && !out_af (the last two
//               seen one cycle late; stall_up1 = level-1 raster FIFO almost full, which tolerates
//               up to 3 cycles of lag; out_af = output FIFO almost full).
//               The ingress itself only sees `skid full` as its stall (ingress adv = skid push).
//   * level l>0 (fbe_lvl_raster): go_l = run && data && !stall_up_{l+1}; the raster's own adv_o
//               uses stall_dn_l = !adv_ok_l | stall_up_{l+1}   (stall_up_NLEV = 0).
//               stall_up_l is never fed back into raster l itself (deadlock rule of
//               fbe_lvl_raster).
//   * Records leave fbe_orb_desc through its 2-entry buffer (rec_valid/rec_ready); when the
//     output FIFO is almost full the arbiter stops granting, the orb buffer fills and
//     fbe_orb_desc raises stall_req at the next due pop -> the level stops.
//   No deadlock: the dependency graph is acyclic -- raster l+1 drains only through adv_{l+1},
//   which depends on level l+1's own back end and level l+2's FIFO, and every back end drains
//   through the arbiter into the output FIFO, which drains only through m_axis.  The footer
//   sequencer only runs between frames.
//
// ============================================================================ frame control
//   * clr0 = ingress clr (START / ABORT); the level-0 bus clr is clr0 delayed by one cycle
//     (clr0q); clr_{l+1} = raster START (one cycle after clr_l).
//   * frame_end0: registered pulse once the ingress is in DRAIN and the skid is empty (after
//     the last level-0 adv); frame_end_l (l > 0) = raster frame_done.
//   * drain_done (to the ingress) = every level has pulsed `done` since clr0 (all records of
//     every level are in the output FIFO).  So the next frame (next clr0) never starts while
//     a lower level is still running (fbe_lvl_raster rule).
//   * Abort (ingress ABORT: clr0 + skid flush): clr propagates level by level; then the
//     footer is held back (footer_room) until clr has reached the last level (settle counter)
//     and every orb output buffer is empty, so all records written before the abort are
//     emitted before the footers.  Footers are tagged E.
//   * ERR_CFG (bad W/H at SOF): no level runs, footers E with zero counts.
//
// ============================================================================ counters
//   Per level and frame: detected, drop_maxkp, drop_fifo = fbe_orb_desc counters (live for a
//   normal frame; for an aborted frame the values captured in the level's abort clr cycle);
//   emitted = records of that level actually written to the output FIFO (counted here, reset at
//   SOF) -- an aborted frame's per-level body is a prefix of the golden record list.
//   Footer: [63:60] F/E, [59:58] level, [57:40] drop_fifo sat18, [39:20] drop_maxkp sat20,
//           [19:0] emitted sat20.
//   AXI-Lite KP_DETECTED/KP_EMITTED/DROP_MAXKP/DROP_FIFO = sum over levels (24-bit values,
//   unsaturated); per-level copies at 0x40 + 16*l (see fbe_v2_regs).
`default_nettype none

module fbe_top_v2 #(
  parameter NLEV          = 3,
  parameter MAX_W         = 1280,
  parameter MAX_H         = 1024,
  parameter KP_FIFO_DEPTH = 1024,
  parameter RAST_DEPTH    = 1024     // fbe_lvl_raster FIFO depth (levels >= 1)
) (
  input  wire        clk,
  input  wire        rst_n,
  input  wire [7:0]  s_axis_tdata,
  input  wire        s_axis_tvalid,
  output wire        s_axis_tready,
  input  wire        s_axis_tuser,
  input  wire        s_axis_tlast,
  output wire [63:0] m_axis_tdata,
  output wire        m_axis_tvalid,
  input  wire        m_axis_tready,
  output wire        m_axis_tlast,
  input  wire [7:0]  s_axil_awaddr,
  input  wire        s_axil_awvalid,
  output wire        s_axil_awready,
  input  wire [31:0] s_axil_wdata,
  input  wire [3:0]  s_axil_wstrb,
  input  wire        s_axil_wvalid,
  output wire        s_axil_wready,
  output wire [1:0]  s_axil_bresp,
  output wire        s_axil_bvalid,
  input  wire        s_axil_bready,
  input  wire [7:0]  s_axil_araddr,
  input  wire        s_axil_arvalid,
  output wire        s_axil_arready,
  output wire [31:0] s_axil_rdata,
  output wire [1:0]  s_axil_rresp,
  output wire        s_axil_rvalid,
  input  wire        s_axil_rready,
  output wire        irq_frame_done
);

  localparam PADX      = 16;
  localparam PADY      = 1;
  localparam OUT_DEPTH = 512;
  localparam OUT_AF    = 4;
  localparam RECW      = 292;          // {x11, y11, score8, dv1, bin5, desc256}

`ifndef SYNTHESIS
  initial begin
    if (NLEV < 2 || NLEV > 3)
      $fatal(1, "fbe_top_v2: NLEV must be 2 or 3 (got %0d)", NLEV);
    if (MAX_W < 7 || MAX_W + PADX > 2047)
      $fatal(1, "fbe_top_v2: MAX_W=%0d out of range", MAX_W);
    if (MAX_H < 7 || MAX_H + PADY > 2047)
      $fatal(1, "fbe_top_v2: MAX_H=%0d out of range", MAX_H);
    if (KP_FIFO_DEPTH < 2 || KP_FIFO_DEPTH > 1024)
      $fatal(1, "fbe_top_v2: KP_FIFO_DEPTH=%0d must be in 2..1024", KP_FIFO_DEPTH);
  end
`endif

  // ------------------------------------------------------------ registers
  wire        live_cfg_ok;
  wire        cfg_nms;
  wire        cfg_desc_unused;
  wire [7:0]  cfg_t;
  wire [10:0] cfg_w, cfg_h;
  wire [20:0] cfg_max_kp;
  wire [10:0] cfg_limit;
  wire [4:0]  err_set;
  wire        sof, clr0, flush, in_drain, ing_footer_push, ing_footer_abort;
  wire        fs_last_wr;
  wire [23:0] st_det, st_em, st_dmax, st_dfifo;
  wire [NLEV*96-1:0] st_lvl;

  fbe_v2_regs #(
    .NLEV(NLEV), .MAX_W(MAX_W), .MAX_H(MAX_H), .PATCH(31), .KP_FIFO_DEPTH(KP_FIFO_DEPTH),
    .FAST_LAT(7), .BRIEF_LAT(7), .BRIEF_EN(1)
  ) u_regs (
    .clk(clk), .rst_n(rst_n),
    .s_axil_awaddr(s_axil_awaddr), .s_axil_awvalid(s_axil_awvalid), .s_axil_awready(s_axil_awready),
    .s_axil_wdata(s_axil_wdata), .s_axil_wstrb(s_axil_wstrb), .s_axil_wvalid(s_axil_wvalid),
    .s_axil_wready(s_axil_wready), .s_axil_bresp(s_axil_bresp), .s_axil_bvalid(s_axil_bvalid),
    .s_axil_bready(s_axil_bready),
    .s_axil_araddr(s_axil_araddr), .s_axil_arvalid(s_axil_arvalid), .s_axil_arready(s_axil_arready),
    .s_axil_rdata(s_axil_rdata), .s_axil_rresp(s_axil_rresp), .s_axil_rvalid(s_axil_rvalid),
    .s_axil_rready(s_axil_rready),
    .live_cfg_ok(live_cfg_ok),
    .sof(sof), .cfg_nms(cfg_nms), .cfg_desc(cfg_desc_unused), .cfg_t(cfg_t), .cfg_w(cfg_w),
    .cfg_h(cfg_h), .cfg_max_kp(cfg_max_kp), .cfg_limit(cfg_limit),
    .err_set(err_set), .frame_done(fs_last_wr),
    .st_detected(st_det), .st_emitted(st_em),
    .st_drop_maxkp(st_dmax), .st_drop_fifo(st_dfifo), .st_lvl(st_lvl)
  );

  // ------------------------------------------------------------ ingress (v1)
  wire        ing_adv;
  wire [7:0]  ing_pix;
  wire [10:0] ing_px, ing_py;
  reg  [1:0]  sk_cnt;
  wire        drain_done, footer_room;

  fbe_ingress #(.MAX_W(MAX_W), .MAX_H(MAX_H), .PADX(PADX), .PADY(PADY)) u_ingress (
    .clk(clk), .rst_n(rst_n),
    .s_axis_tdata(s_axis_tdata), .s_axis_tvalid(s_axis_tvalid), .s_axis_tready(s_axis_tready),
    .s_axis_tuser(s_axis_tuser), .s_axis_tlast(s_axis_tlast),
    .live_cfg_ok(live_cfg_ok), .cfg_w(cfg_w), .cfg_h(cfg_h),
    .stall(sk_cnt[1]), .drain_done(drain_done), .footer_room(footer_room),
    .adv(ing_adv), .pix(ing_pix), .px(ing_px), .py(ing_py),
    .sof(sof), .clr(clr0), .flush(flush), .in_drain(in_drain),
    .footer_push(ing_footer_push), .footer_abort(ing_footer_abort), .err_set(err_set)
  );

  // ------------------------------------------------------------ per-level flat buses
  wire [NLEV-1:0]      l_adv, l_clr, l_fe, l_sreq, l_rv, l_rr, l_done;
  wire [NLEV-1:0]      l_go, l_ok;     // adv_l = go_l & ok_l (replicated, see fbe_v2_advbuf)
  wire [NLEV-1:0]      l_apd;          // adv copy for level l's pyramid / next raster push
  wire [8*NLEV-1:0]    l_pix;
  wire [11*NLEV-1:0]   l_px, l_py, l_cw, l_ch;
  wire [RECW*NLEV-1:0] l_rec;
  wire [24*NLEV-1:0]   l_det, l_dmax, l_dfifo, l_sdet, l_sdmax, l_sdfifo;
  wire [NLEV:0]        l_sup;          // [l] = stall_up of raster l (l >= 1); [0], [NLEV] = 0
  wire [NLEV-1:0]      p_v;            // pyrdown outputs of level l (l < NLEV-1)
  wire [8*NLEV-1:0]    p_pix;
  wire [11*NLEV-1:0]   p_x, p_y;

  assign l_sup[0]    = 1'b0;
  assign l_sup[NLEV] = 1'b0;
  assign p_v[NLEV-1] = 1'b0;
  assign p_pix[8*(NLEV-1) +: 8]   = 8'd0;
  assign p_x[11*(NLEV-1) +: 11]   = 11'd0;
  assign p_y[11*(NLEV-1) +: 11]   = 11'd0;

  // ------------------------------------------------------------ level-0 raster skid
  wire out_af, out_full;
  reg  [29:0] sk0, sk1;               // {pix, py, px}; sk0 = head (reference copy, sim checks)
  wire [29:0] sk_in = {ing_pix, ing_py, ing_px};
  // level-0 adv = go0 & adv_ok0, both REGISTERS (timing): go0 is computed one cycle ahead from
  // the next skid count; stall_up1 / out_af are therefore seen one cycle late (fbe_lvl_raster
  // tolerates up to 3 cycles, the output FIFO has AF margin 4).  The level-0 bus clr is the
  // ingress clr delayed by one cycle (clr0q); go0 is 0 in that cycle, so adv0 and clr0q never
  // coincide.  (An adv0 in the ingress ABORT cycle itself only advances pins of the aborted
  // frame, which clr0q clears right after.)  This copy pops the skid, others drive the level /
  // pyramid.
  wire        adv0;
  reg         go0_r, clr0q;
  wire [1:0]  sk_nxt = sk_cnt + {1'b0, ing_adv} - {1'b0, adv0};
  always @(posedge clk) begin
    if (!rst_n || clr0) go0_r <= 1'b0;
    else                go0_r <= (sk_nxt != 2'd0) && !l_sup[1] && !out_af;
    if (!rst_n) clr0q <= 1'b0;
    else        clr0q <= clr0;
  end
  assign l_go[0] = go0_r;
  fbe_v2_advbuf u_ab_sk (.go(l_go[0]), .ok(l_ok[0]), .y(adv0));

  always @(posedge clk) begin
    if (!rst_n || clr0)
      sk_cnt <= 2'd0;
    else
      sk_cnt <= sk_nxt;
  end
  always @(posedge clk) begin
    // (ing_adv implies sk_cnt < 2)
    if (adv0) begin
      if (sk_cnt == 2'd2) sk0 <= sk1;
      else                sk0 <= {ing_pix, ing_py, ing_px};      // sk_cnt == 1 (used if ing_adv)
      if (sk_cnt == 2'd2 && ing_adv) sk1 <= {ing_pix, ing_py, ing_px};
    end else if (ing_adv) begin
      if (sk_cnt == 2'd0) sk0 <= {ing_pix, ing_py, ing_px};
      else                sk1 <= {ing_pix, ing_py, ing_px};
    end
  end

  // level-0 frame end: after the last pin has left the skid
  reg fe0, fe0_sent;
  always @(posedge clk) begin
    if (!rst_n || clr0q) begin
      fe0      <= 1'b0;
      fe0_sent <= 1'b0;
    end else begin
      fe0 <= 1'b0;
      if (in_drain && sk_cnt == 2'd0 && !fe0_sent) begin
        fe0      <= 1'b1;
        fe0_sent <= 1'b1;
      end
    end
  end

  assign l_adv[0]      = adv0;
  assign l_clr[0]      = clr0q;
  // per-consumer copies of the skid head (the level-0 pin bus): FAST, orb, pyramid
  wire [29:0] sk0_f, sk0_o, sk0_p;
  (* keep_hierarchy *) fbe_v2_skidhead u_sh_f (.clk(clk), .pop(adv0), .push(ing_adv), .cnt(sk_cnt),
                                               .din(sk_in), .e1(sk1), .q(sk0_f));
  (* keep_hierarchy *) fbe_v2_skidhead u_sh_o (.clk(clk), .pop(adv0), .push(ing_adv), .cnt(sk_cnt),
                                               .din(sk_in), .e1(sk1), .q(sk0_o));
  (* keep_hierarchy *) fbe_v2_skidhead u_sh_p (.clk(clk), .pop(adv0), .push(ing_adv), .cnt(sk_cnt),
                                               .din(sk_in), .e1(sk1), .q(sk0_p));
  // l_* (level 0) = pyramid copy; the level back end gets the FAST / orb copies
  assign l_pix[7:0]    = sk0_p[29:22];
  assign l_py[10:0]    = sk0_p[21:11];
  assign l_px[10:0]    = sk0_p[10:0];
  assign l_cw[10:0]    = cfg_w;
  assign l_ch[10:0]    = cfg_h;
  assign l_fe[0]       = fe0;

  // ------------------------------------------------------------ levels
  genvar l;
  generate
    for (l = 0; l < NLEV; l = l + 1) begin : g_lv
      localparam integer LW = (MAX_W + (1 << l) - 1) >> l;

      fbe_v2_advbuf u_ab_pd (.go(l_go[l]), .ok(l_ok[l]), .y(l_apd[l]));

      if (l > 0) begin : g_r
        wire r_go;
        assign l_go[l] = r_go && !l_sup[l+1];
        fbe_lvl_raster #(.MAX_W(LW), .FIFO_DEPTH(RAST_DEPTH), .AF_MARGIN(4), .PADX(PADX)) u_rast (
          .clk(clk), .rst_n(rst_n),
          .clr(l_clr[l-1]), .cfg_w(l_cw[11*(l-1) +: 11]), .cfg_h(l_ch[11*(l-1) +: 11]),
          .in_valid(l_apd[l-1] && p_v[l-1]), .in_pix(p_pix[8*(l-1) +: 8]),
          .in_x(p_x[11*(l-1) +: 11]), .in_y(p_y[11*(l-1) +: 11]),
          .stall_up(l_sup[l]),
          .stall_dn(!l_ok[l] || l_sup[l+1]),
          .cfg_w_o(l_cw[11*l +: 11]), .cfg_h_o(l_ch[11*l +: 11]),
          .adv_o(l_adv[l]), .go(r_go), .pix_o(l_pix[8*l +: 8]), .px_o(l_px[11*l +: 11]),
          .py_o(l_py[11*l +: 11]), .clr_o(l_clr[l]), .frame_done(l_fe[l])
        );
      end

      if (l < NLEV - 1) begin : g_pd
        fbe_pyrdown #(.MAX_W(LW), .PADX(PADX)) u_pd (
          .clk(clk), .rst_n(rst_n), .clr(l_clr[l]), .adv(l_apd[l]),
          .pix(l_pix[8*l +: 8]), .px(l_px[11*l +: 11]), .py(l_py[11*l +: 11]),
          .cfg_w(l_cw[11*l +: 11]), .cfg_h(l_ch[11*l +: 11]),
          .po_valid(p_v[l]), .po_pix(p_pix[8*l +: 8]), .po_x(p_x[11*l +: 11]),
          .po_y(p_y[11*l +: 11])
        );
      end

      /* verilator lint_off PINCONNECTEMPTY */
      fbe_v2_level #(.MAX_W(LW), .KP_FIFO_DEPTH(KP_FIFO_DEPTH)) u_lvl (
        .clk(clk), .rst_n(rst_n), .clr(l_clr[l]), .go(l_go[l]), .adv_ok(l_ok[l]),
        .pix_f(l == 0 ? sk0_f[29:22] : l_pix[8*l +: 8]),
        .px_f (l == 0 ? sk0_f[10:0]  : l_px[11*l +: 11]),
        .py_f (l == 0 ? sk0_f[21:11] : l_py[11*l +: 11]),
        .pix(l == 0 ? sk0_o[29:22] : l_pix[8*l +: 8]),
        .px (l == 0 ? sk0_o[10:0]  : l_px[11*l +: 11]),
        .py (l == 0 ? sk0_o[21:11] : l_py[11*l +: 11]),
        .cfg_w(l_cw[11*l +: 11]), .cfg_h(l_ch[11*l +: 11]),
        .cfg_t(cfg_t), .cfg_nms(cfg_nms), .cfg_max_kp(cfg_max_kp), .cfg_limit(cfg_limit),
        .frame_end(l_fe[l]), .stall_req(l_sreq[l]),
        .rec_valid(l_rv[l]), .rec_ready(l_rr[l]),
        .rec_x(l_rec[RECW*l + 281 +: 11]), .rec_y(l_rec[RECW*l + 270 +: 11]),
        .rec_score(l_rec[RECW*l + 262 +: 8]), .rec_dv(l_rec[RECW*l + 261]),
        .rec_bin(l_rec[RECW*l + 256 +: 5]), .rec_desc(l_rec[RECW*l +: 256]),
        .done(l_done[l]),
        .cnt_detected(l_det[24*l +: 24]), .cnt_drop_maxkp(l_dmax[24*l +: 24]),
        .cnt_drop_fifo(l_dfifo[24*l +: 24]),
        .sn_detected(l_sdet[24*l +: 24]), .sn_drop_maxkp(l_sdmax[24*l +: 24]),
        .sn_drop_fifo(l_sdfifo[24*l +: 24]), .busy()
      );
      /* verilator lint_on PINCONNECTEMPTY */
    end
  endgenerate

  // ------------------------------------------------------------ frame control
  reg [NLEV-1:0] done_lat;
  reg [2:0]      settle;
  reg            ran;          // the current frame started the levels (clr0 after its SOF)
  reg            fs_busy;
  always @(posedge clk) begin
    if (!rst_n) begin
      done_lat <= {NLEV{1'b0}};
      settle   <= 3'd0;
      ran      <= 1'b0;
    end else begin
      if (clr0) done_lat <= {NLEV{1'b0}};
      else      done_lat <= done_lat | l_done;
      if (clr0)                 settle <= 3'd7;
      else if (settle != 3'd0)  settle <= settle - 3'd1;
      if (sof)       ran <= 1'b0;
      else if (clr0) ran <= 1'b1;
    end
  end
  // ------------------------------------------------------------ record holding registers
  // One 292-bit holding register per level between fbe_orb_desc and the arbiter:
  // rec_ready = !hold_valid is a REGISTER, so the arbiter's grant logic never reaches the orb's
  // output-buffer load enables (timing closure).  A level can deliver one record every second
  // cycle, far above the 5-cycles-per-record output serializer.
  reg  [NLEV-1:0]      hv;
  reg  [RECW*NLEV-1:0] hd;
  wire [NLEV-1:0]      h_take;           // grant (arbiter below)
  integer hi;
  always @(posedge clk) begin
    if (!rst_n)
      hv <= {NLEV{1'b0}};
    else
      hv <= (hv & ~h_take) | (~hv & l_rv);
    for (hi = 0; hi < NLEV; hi = hi + 1)
      if (!hv[hi]) hd[RECW*hi +: RECW] <= l_rec[RECW*hi +: RECW];
  end
  assign l_rr = ~hv;

  assign drain_done  = (&done_lat) && (hv == {NLEV{1'b0}});
  assign footer_room = !fs_busy && (settle == 3'd0) && (l_rv == {NLEV{1'b0}}) &&
                       (hv == {NLEV{1'b0}});

  // ------------------------------------------------------------ arbiter (round robin)
  reg  [1:0] rr_ptr;
  reg        g_found;
  reg  [1:0] g_idx;
  integer    ai, aj;
  always @(*) begin
    g_found = 1'b0;
    g_idx   = 2'd0;
    for (ai = 0; ai < NLEV; ai = ai + 1) begin
      aj = {30'b0, rr_ptr} + ai;
      if (aj >= NLEV) aj = aj - NLEV;
      if (!g_found && hv[aj]) begin
        g_found = 1'b1;
        g_idx   = aj[1:0];
      end
    end
  end
  wire g_ok = g_found && !out_af && !fs_busy;

  genvar gi;
  generate
    for (gi = 0; gi < NLEV; gi = gi + 1) begin : g_rdy
      assign h_take[gi] = g_ok && (g_idx == gi);
    end
  endgenerate

  // AND-OR multiplexers with constant part-selects (a variable part-select would make Yosys
  // build a generic $shiftx barrel shifter over the whole NLEV*RECW bus)
  reg  [RECW-1:0] g_rec;
  integer mi;
  always @(*) begin
    g_rec = {RECW{1'b0}};
    for (mi = 0; mi < NLEV; mi = mi + 1)
      if ({30'b0, g_idx} == mi) g_rec = g_rec | hd[RECW*mi +: RECW];
  end
  wire [10:0]  g_x   = g_rec[281 +: 11];
  wire [10:0]  g_y   = g_rec[270 +: 11];
  wire [7:0]   g_s   = g_rec[262 +: 8];
  wire         g_dv  = g_rec[261];
  wire [4:0]   g_bin = g_rec[256 +: 5];
  wire [63:0]  g_hdr = {4'h2, g_dv, g_idx, g_bin, 22'd0, g_s, g_y, g_x};

  always @(posedge clk) begin
    if (!rst_n)
      rr_ptr <= 2'd0;
    else if (g_ok)
      rr_ptr <= (g_idx == NLEV - 1) ? 2'd0 : g_idx + 2'd1;
  end

  // per-level emitted counters (records written to the output FIFO since SOF)
  reg [24*NLEV-1:0] em;
  integer ei;
  always @(posedge clk) begin
    if (!rst_n || sof) begin
      em <= {(24*NLEV){1'b0}};
    end else if (g_ok) begin
      for (ei = 0; ei < NLEV; ei = ei + 1)
        if ({30'b0, g_idx} == ei) em[24*ei +: 24] <= em[24*ei +: 24] + 24'd1;
    end
  end

  // ------------------------------------------------------------ footer sequencer
  reg  [1:0] fs_idx;
  wire       fs_wr = fs_busy && !out_full;
  assign fs_last_wr = fs_wr && (fs_idx == NLEV - 1);

  always @(posedge clk) begin
    if (!rst_n) begin
      fs_busy  <= 1'b0;
      fs_idx   <= 2'd0;
    end else if (ing_footer_push) begin
      fs_busy  <= 1'b1;
      fs_idx   <= 2'd0;
    end else if (fs_wr) begin
      if (fs_idx == NLEV - 1) fs_busy <= 1'b0;
      fs_idx <= fs_idx + 2'd1;
    end
  end

  // footer values per level, computed in the ingress footer_push cycle (all counters final) and
  // latched there: the ingress returns to WAIT_SOF right after footer_push and the next SOF /
  // clr0 resets the counters while the footers may still be waiting for output-FIFO room.
  function [17:0] sat18;
    input [23:0] v;
    sat18 = (v > 24'h3FFFF) ? 18'h3FFFF : v[17:0];
  endfunction
  function [19:0] sat20;
    input [23:0] v;
    sat20 = (v > 24'hFFFFF) ? 20'hFFFFF : v[19:0];
  endfunction

  wire [24*NLEV-1:0] f_det, f_dmax, f_dfifo;
  wire [64*NLEV-1:0] f_word;
  wire [NLEV*96-1:0] f_lvl;
  reg  [23:0] s_det, s_em, s_dmax, s_dfifo;
  genvar fi;
  generate
    for (fi = 0; fi < NLEV; fi = fi + 1) begin : g_fv
      assign f_det[24*fi +: 24]   = !ran ? 24'd0 : ing_footer_abort ? l_sdet[24*fi +: 24]   : l_det[24*fi +: 24];
      assign f_dmax[24*fi +: 24]  = !ran ? 24'd0 : ing_footer_abort ? l_sdmax[24*fi +: 24]  : l_dmax[24*fi +: 24];
      assign f_dfifo[24*fi +: 24] = !ran ? 24'd0 : ing_footer_abort ? l_sdfifo[24*fi +: 24] : l_dfifo[24*fi +: 24];
      assign f_word[64*fi +: 64]  = {(ing_footer_abort ? 4'hE : 4'hF), fi[1:0],
                                     sat18(f_dfifo[24*fi +: 24]), sat20(f_dmax[24*fi +: 24]),
                                     sat20(em[24*fi +: 24])};
      assign f_lvl[96*fi +: 96]   = {f_dfifo[24*fi +: 24], f_dmax[24*fi +: 24], em[24*fi +: 24],
                                     f_det[24*fi +: 24]};
    end
  endgenerate

  integer si;
  always @(*) begin
    s_det = 24'd0; s_em = 24'd0; s_dmax = 24'd0; s_dfifo = 24'd0;
    for (si = 0; si < NLEV; si = si + 1) begin
      s_det   = s_det   + f_det[24*si +: 24];
      s_em    = s_em    + em[24*si +: 24];
      s_dmax  = s_dmax  + f_dmax[24*si +: 24];
      s_dfifo = s_dfifo + f_dfifo[24*si +: 24];
    end
  end

  reg [64*NLEV-1:0] fz_word;
  reg [NLEV*96-1:0] fz_lvl;
  reg [95:0]        fz_sum;
  always @(posedge clk) begin
    if (ing_footer_push) begin
      fz_word <= f_word;
      fz_lvl  <= f_lvl;
      fz_sum  <= {s_dfifo, s_dmax, s_em, s_det};
    end
  end
  assign st_lvl   = fz_lvl;
  assign st_det   = fz_sum[23:0];
  assign st_em    = fz_sum[47:24];
  assign st_dmax  = fz_sum[71:48];
  assign st_dfifo = fz_sum[95:72];

  // ------------------------------------------------------------ output FIFO + serializer
  wire         o_wr    = g_ok || fs_wr;
  reg  [63:0] fz_sel;
  integer fj;
  always @(*) begin
    fz_sel = 64'd0;
    for (fj = 0; fj < NLEV; fj = fj + 1)
      if ({30'b0, fs_idx} == fj) fz_sel = fz_sel | fz_word[64*fj +: 64];
  end
  wire [321:0] o_wdata = fs_busy ? {(fs_idx == NLEV - 1), 1'b0, fz_sel, 256'd0}
                                 : {1'b0, 1'b1, g_hdr, g_rec[255:0]};
  wire [321:0] o_rdata;
  wire         o_rvalid, o_pop;

  /* verilator lint_off PINCONNECTEMPTY */
  fbe_fifo #(.WIDTH(322), .DEPTH(OUT_DEPTH), .AF_MARGIN(OUT_AF)) u_oq (
    .clk(clk), .rst_n(rst_n), .flush(1'b0),
    .wr_en(o_wr), .wr_data(o_wdata),
    .rd_en(o_pop), .rd_data(o_rdata), .rd_valid(o_rvalid),
    .count(), .full(out_full), .almost_full(out_af)
  );
  /* verilator lint_on PINCONNECTEMPTY */

  fbe_v2_out u_out (
    .clk(clk), .rst_n(rst_n),
    .ent_data(o_rdata), .ent_valid(o_rvalid), .ent_pop(o_pop),
    .m_axis_tdata(m_axis_tdata), .m_axis_tvalid(m_axis_tvalid),
    .m_axis_tready(m_axis_tready), .m_axis_tlast(m_axis_tlast)
  );

  assign irq_frame_done = fs_last_wr;

  // flush is the kp-FIFO flush of v1; v2 levels flush on their own clr
  /* verilator lint_off UNUSEDSIGNAL */
  wire unused_ok = &{1'b0, flush, cfg_desc_unused};
  /* verilator lint_on UNUSEDSIGNAL */

`ifndef SYNTHESIS
  always @(posedge clk) begin
    if (rst_n) begin
      assert (!(o_wr && out_full)) else $error("fbe_top_v2: output FIFO overflow");
      assert (!(ing_adv && sk_cnt == 2'd2)) else $error("fbe_top_v2: level-0 skid overflow");
      assert (!(ing_footer_push && fs_busy)) else $error("fbe_top_v2: footer while footers busy");
      assert (!(adv0 && l_sreq[0])) else $error("fbe_top_v2: level-0 adv while stall_req");
      assert (sk0_f == sk0 && sk0_o == sk0 && sk0_p == sk0 || sk_cnt == 2'd0)
        else $error("fbe_top_v2: skid head copies differ");
    end
  end
`endif

endmodule

`default_nettype wire
