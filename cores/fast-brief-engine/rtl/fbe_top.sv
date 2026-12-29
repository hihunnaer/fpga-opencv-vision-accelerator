// fbe_top -- FAST-9/16 + BRIEF-256 streaming feature engine (docs/spec.md section 5).
//
// Datapath (all pixel-clocked on adv_q):
//   ingress -> [raster register] -pix/px/py-> fbe_fast_nms --kp--> [DK delay] --> admission --> kp FIFO
//                                         \-> fbe_brief ---desc--> [DB delay] --> capture at FIFO head
//
// * Raster register: the ingress outputs (adv, pix, px, py, clr) are registered once
//   (adv_q, ...) before they reach the submodules and the admission logic.  This only
//   shifts everything by one clock cycle; pin-domain latencies are unchanged.
// * Latency equalisation (spec 5.2): both paths are padded to L = max(FAST_LAT,
//   BRIEF_LAT) pins, so keypoint k is pushed at pin lin_k + 4*Wp + 4 + L and its
//   descriptor is captured (FIFO pop) at pin lin_k + (R+2)*(Wp+1) + L.
// * The pop compares the FIFO head (x,y) with the raster position (cx,cy) of pin p - D,
//   D = (R+2)*Wp + (R+2) + L: a small counter starts (cx,cy) at (0,0) once R+2+L pins of
//   row >= R+2 have passed (no multiplier).
// * Output FIFO almost-full is registered (1 cycle lag) and writes lag adv by one cycle
//   (raster register): OUT_AF = 4 >= 3 required (see fbe_fifo).
// * BRIEF_EN = 0: FAST-only build -- no fbe_brief, kp FIFO or descriptor path; DESC_EN
//   reads 0, INFO[24] = 0, every keypoint record is 1 beat.
`default_nettype none

module fbe_top #(
  parameter MAX_W         = 1280,
  parameter MAX_H         = 1024,
  parameter PATCH         = 25,
  parameter KP_FIFO_DEPTH = 1024,
  parameter BRIEF_EN      = 1
) (
  input  wire        clk,
  input  wire        rst_n,
  // AXI4-Stream video in (8-bit gray): tuser[0]=SOF, tlast=EOL
  input  wire [7:0]  s_axis_tdata,
  input  wire        s_axis_tvalid,
  output wire        s_axis_tready,
  input  wire        s_axis_tuser,
  input  wire        s_axis_tlast,
  // AXI4-Stream keypoint/descriptor out (64-bit), tlast on per-frame footer
  output wire [63:0] m_axis_tdata,
  output wire        m_axis_tvalid,
  input  wire        m_axis_tready,
  output wire        m_axis_tlast,
  // AXI4-Lite slave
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

  // ------------------------------------------------------------ constants
  localparam PADX      = 16;
  localparam PADY      = 1;
  localparam R         = (PATCH - 1) / 2;
  // Pipeline latencies of the submodules, in pins.  MUST equal fbe_fast_nms.LAT and
  // fbe_brief.LAT (checked at elaboration in simulation, see below).
  localparam FAST_LAT  = 7;
  localparam BRIEF_LAT = 5;
  localparam L         = (FAST_LAT > BRIEF_LAT) ? FAST_LAT : BRIEF_LAT;
  localparam DK        = (BRIEF_EN != 0) ? L - FAST_LAT : 0;   // extra pins, keypoint path
  localparam DB        = L - BRIEF_LAT;                         // extra pins, descriptor path
  localparam OUT_DEPTH = 512;
  localparam OUT_AF    = 4;
  localparam OW        = (BRIEF_EN != 0) ? 321 : 64;            // output FIFO entry width
  localparam KCW       = $clog2(KP_FIFO_DEPTH + 1);
  localparam PRE0      = R + 2 + L;                             // pins of row R+2 before centre (0,0)

`ifndef SYNTHESIS
  // Elaboration-time parameter checks (Icarus + Verilator)
  initial begin
    if (PATCH != 25 && PATCH != 31)
      $fatal(1, "fbe_top: PATCH must be 25 or 31 (got %0d)", PATCH);
    if (MAX_W < 7 || MAX_W + PADX > 2047)
      $fatal(1, "fbe_top: MAX_W=%0d: need 7 <= MAX_W and MAX_W+PADX <= 2047 (11-bit coords)", MAX_W);
    if (MAX_H < 7 || MAX_H + PADY > 2047)
      $fatal(1, "fbe_top: MAX_H=%0d: need 7 <= MAX_H and MAX_H+PADY <= 2047 (11-bit coords)", MAX_H);
    if (KP_FIFO_DEPTH < 2 || KP_FIFO_DEPTH > 1024)
      $fatal(1, "fbe_top: KP_FIFO_DEPTH=%0d must be in 2..1024 (KP_FIFO_LIMIT is 11 bits)",
             KP_FIFO_DEPTH);
    if (BRIEF_EN != 0 && BRIEF_EN != 1)
      $fatal(1, "fbe_top: BRIEF_EN must be 0 or 1");
  end
`endif

  // ------------------------------------------------------------ registers
  wire        live_cfg_ok;
  wire        cfg_nms, cfg_desc_r;
  wire [7:0]  cfg_t;
  wire [10:0] cfg_w, cfg_h;
  wire [20:0] cfg_max_kp;
  wire [10:0] cfg_limit;
  wire [4:0]  err_set;
  wire        sof, clr, flush, in_drain, footer_push, footer_abort;
  reg  [23:0] c_detected, c_accepted, c_emitted, c_dmax, c_dfifo;
  wire        cfg_desc = cfg_desc_r && (BRIEF_EN != 0);

  fbe_regs #(
    .MAX_W(MAX_W), .MAX_H(MAX_H), .PATCH(PATCH), .KP_FIFO_DEPTH(KP_FIFO_DEPTH),
    .FAST_LAT(FAST_LAT), .BRIEF_LAT(BRIEF_LAT), .BRIEF_EN(BRIEF_EN)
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
    .sof(sof), .cfg_nms(cfg_nms), .cfg_desc(cfg_desc_r), .cfg_t(cfg_t), .cfg_w(cfg_w),
    .cfg_h(cfg_h), .cfg_max_kp(cfg_max_kp), .cfg_limit(cfg_limit),
    .err_set(err_set), .frame_done(footer_push),
    .st_detected(c_detected), .st_emitted(c_emitted),
    .st_drop_maxkp(c_dmax), .st_drop_fifo(c_dfifo)
  );

  // ------------------------------------------------------------ ingress
  wire        adv;
  wire [7:0]  pix;
  wire [10:0] px, py;
  wire        out_af, out_full;
  wire        drain_done;

  fbe_ingress #(.MAX_W(MAX_W), .MAX_H(MAX_H), .PADX(PADX), .PADY(PADY)) u_ingress (
    .clk(clk), .rst_n(rst_n),
    .s_axis_tdata(s_axis_tdata), .s_axis_tvalid(s_axis_tvalid), .s_axis_tready(s_axis_tready),
    .s_axis_tuser(s_axis_tuser), .s_axis_tlast(s_axis_tlast),
    .live_cfg_ok(live_cfg_ok), .cfg_w(cfg_w), .cfg_h(cfg_h),
    .stall(out_af), .drain_done(drain_done), .footer_room(!out_full),
    .adv(adv), .pix(pix), .px(px), .py(py),
    .sof(sof), .clr(clr), .flush(flush), .in_drain(in_drain),
    .footer_push(footer_push), .footer_abort(footer_abort), .err_set(err_set)
  );

  // ------------------------------------------------------------ raster register
  reg         adv_q, clr_q;
  reg  [7:0]  pix_q;
  reg  [10:0] px_q, py_q;
  always @(posedge clk) begin
    if (!rst_n) begin
      adv_q <= 1'b0;
      clr_q <= 1'b0;
    end else begin
      adv_q <= adv;
      clr_q <= clr;
    end
    pix_q <= pix;
    px_q  <= px;
    py_q  <= py;
  end

  // per-frame constants (cfg_* only change at SOF; one cycle of lag is harmless:
  // they are first used >= 2 cycles after the shadow update)
  reg [10:0] k_wpm1;                // Wp - 1
  reg [11:0] k_xhi, k_yhi;          // W-3-R, H-3-R (signed 12 bit)
  always @(posedge clk) begin
    k_wpm1 <= cfg_w + PADX - 1;
    k_xhi  <= {1'b0, cfg_w} - (R + 3);
    k_yhi  <= {1'b0, cfg_h} - (R + 3);
  end

  // ------------------------------------------------------------ FAST + NMS
  wire        f_valid;
  wire [10:0] f_x, f_y;
  wire [7:0]  f_score;

  fbe_fast_nms #(.MAX_W(MAX_W)) u_fast (
    .clk(clk), .rst_n(rst_n), .clr(clr_q), .adv(adv_q),
    .pix(pix_q), .px(px_q), .py(py_q),
    .cfg_w(cfg_w), .cfg_h(cfg_h), .cfg_t(cfg_t), .cfg_nms(cfg_nms),
    .kp_valid(f_valid), .kp_x(f_x), .kp_y(f_y), .kp_score(f_score)
  );

`ifndef SYNTHESIS
  initial begin
    if (u_fast.LAT != FAST_LAT)
      $fatal(1, "fbe_top: FAST_LAT=%0d but fbe_fast_nms.LAT=%0d", FAST_LAT, u_fast.LAT);
  end
`endif

  // ------------------------------------------------------------ keypoint delay (DK pins)
  wire        k_valid;
  wire [10:0] k_x, k_y;
  wire [7:0]  k_score;
  generate
    if (DK == 0) begin : g_kd0
      assign k_valid = f_valid;
      assign k_x     = f_x;
      assign k_y     = f_y;
      assign k_score = f_score;
    end else begin : g_kd
      // stage i of the chain at [31*i +: 31] = {valid, score, y, x}; stage 0 = input
      wire [31*(DK+1)-1:0] kc;
      assign kc[30:0] = {f_valid, f_score, f_y, f_x};
      genvar i;
      for (i = 1; i <= DK; i = i + 1) begin : g_st
        reg [30:0] st;
        always @(posedge clk) begin
          if (!rst_n || clr_q)
            st[30] <= 1'b0;
          else if (adv_q)
            st[30] <= kc[31*(i-1) + 30];
        end
        always @(posedge clk) begin
          if (adv_q)
            st[29:0] <= kc[31*(i-1) +: 30];
        end
        assign kc[31*i +: 31] = st;
      end
      assign k_x     = kc[31*DK      +: 11];
      assign k_y     = kc[31*DK + 11 +: 11];
      assign k_score = kc[31*DK + 22 +: 8];
      assign k_valid = kc[31*DK + 30];
    end
  endgenerate

  // ------------------------------------------------------------ admission
  wire [KCW-1:0] kq_count;
  wire           kq_valid;
  wire [29:0]    kq_data;
  wire           kq_pop, pop_frame, pop_drain;
  wire [255:0]   d_desc;

  wire det       = adv_q && k_valid;
  wire rej_max   = (c_accepted >= {3'd0, cfg_max_kp});
  wire rej_fifo  = cfg_desc && ({{(24-KCW){1'b0}}, kq_count} >= {13'd0, cfg_limit});
  wire accept    = det && !rej_max && !rej_fifo;
  wire kq_push   = accept && cfg_desc;
  wire direct_wr = accept && !cfg_desc;

  wire [10:0] h_x = kq_data[10:0];
  wire [10:0] h_y = kq_data[21:11];
  wire [7:0]  h_s = kq_data[29:22];

  // descriptor-valid region (spec 4 / brief_golden.desc_valid)
  wire h_dv = (h_x >= R + 2) && !k_xhi[11] && ({1'b0, h_x} <= k_xhi) &&
              (h_y >= R + 2) && !k_yhi[11] && ({1'b0, h_y} <= k_yhi);

  generate
    if (BRIEF_EN != 0) begin : g_brief
      // ---------------------------------------------------------- BRIEF
      wire [255:0] b_desc;
      fbe_brief #(.MAX_W(MAX_W), .PATCH(PATCH)) u_brief (
        .clk(clk), .rst_n(rst_n), .clr(clr_q), .adv(adv_q),
        .pix(pix_q), .px(px_q), .py(py_q), .cfg_w(cfg_w),
        .desc(b_desc)
      );
`ifndef SYNTHESIS
      initial begin
        if (u_brief.LAT != BRIEF_LAT)
          $fatal(1, "fbe_top: BRIEF_LAT=%0d but fbe_brief.LAT=%0d", BRIEF_LAT, u_brief.LAT);
      end
`endif

      // descriptor delay (DB pins)
      if (DB == 0) begin : g_dd0
        assign d_desc = b_desc;
      end else begin : g_dd
        wire [256*(DB+1)-1:0] dc;   // stage i at [256*i +: 256]; stage 0 = input
        assign dc[255:0] = b_desc;
        genvar j;
        for (j = 1; j <= DB; j = j + 1) begin : g_st
          reg [255:0] st;
          always @(posedge clk) begin
            if (adv_q)
              st <= dc[256*(j-1) +: 256];
          end
          assign dc[256*j +: 256] = st;
        end
        assign d_desc = dc[256*DB +: 256];
      end

      // descriptor centre tracker: centre (cx,cy) = raster position of pin p - D
      reg  [5:0]  pre;
      reg  [10:0] cx, cy;
      wire        c_on = (pre == 6'd0);
      always @(posedge clk) begin
        if (!rst_n || clr_q) begin
          pre <= PRE0;
          cx  <= 11'd0;
          cy  <= 11'd0;
        end else if (adv_q) begin
          if (!c_on) begin
            if (py_q >= R + 2)
              pre <= pre - 6'd1;
          end else if (cx == k_wpm1) begin
            cx <= 11'd0;
            cy <= cy + 11'd1;
          end else begin
            cx <= cx + 11'd1;
          end
        end
      end

      wire hit = c_on && (h_x == cx) && (h_y == cy);
      assign pop_frame = adv_q && cfg_desc && kq_valid && hit;
      assign pop_drain = in_drain && kq_valid && !out_af;
      assign kq_pop    = pop_frame || pop_drain;

      fbe_fifo #(.WIDTH(30), .DEPTH(KP_FIFO_DEPTH), .AF_MARGIN(1)) u_kq (
        .clk(clk), .rst_n(rst_n), .flush(flush),
        .wr_en(kq_push), .wr_data({k_score, k_y, k_x}),
        .rd_en(kq_pop), .rd_data(kq_data), .rd_valid(kq_valid),
        .count(kq_count), .full(), .almost_full()
      );

`ifndef SYNTHESIS
      // The FIFO head must be captured exactly when the centre reaches it: a head
      // that the centre has already passed means a missed pop (latency mismatch).
      always @(posedge clk) begin
        if (rst_n && adv_q && cfg_desc && kq_valid && c_on)
          assert ((h_y > cy) || (h_y == cy && h_x >= cx))
            else $error("fbe_top: missed descriptor capture for kp (%0d,%0d) at centre (%0d,%0d)",
                        h_x, h_y, cx, cy);
      end
`endif
    end else begin : g_nobrief
      assign d_desc    = 256'd0;
      assign kq_count  = {KCW{1'b0}};
      assign kq_valid  = 1'b0;
      assign kq_data   = 30'd0;
      assign pop_frame = 1'b0;
      assign pop_drain = 1'b0;
      assign kq_pop    = 1'b0;
    end
  endgenerate

  // the datapath is idle once the last pin has left the raster register and the kp FIFO
  // is empty (a push from the last adv_q is visible in kq_count one cycle later)
  assign drain_done = (kq_count == {KCW{1'b0}}) && !adv_q;

  // ------------------------------------------------------------ output FIFO
  // entry = {has_desc, word0[63:0], desc[255:0]} (BRIEF_EN=0: word0 only)
  function [19:0] sat20;
    input [23:0] v;
    sat20 = (v > 24'hFFFFF) ? 20'hFFFFF : v[19:0];
  endfunction

  wire [63:0] hdr_direct = {4'h1, 1'b0, 29'd0, k_score, k_y, k_x};
  wire [63:0] hdr_pop    = {4'h1, h_dv, 29'd0, h_s, h_y, h_x};
  wire [63:0] footer     = {(footer_abort ? 4'hE : 4'hF), sat20(c_dfifo), sat20(c_dmax),
                            sat20(c_emitted)};
  wire        dv_frame   = pop_frame && h_dv;

  reg  [320:0] o_wfull;
  wire         o_wr = direct_wr || kq_pop || footer_push;
  always @(*) begin
    if (footer_push)
      o_wfull = {1'b0, footer, 256'd0};
    else if (kq_pop)
      o_wfull = {1'b1, hdr_pop, (dv_frame ? d_desc : 256'd0)};
    else
      o_wfull = {1'b0, hdr_direct, 256'd0};
  end

  wire [OW-1:0] o_rdata, o_wdata;
  wire          o_rvalid, o_pop;
  wire [320:0]  o_rfull;

  fbe_fifo #(.WIDTH(OW), .DEPTH(OUT_DEPTH), .AF_MARGIN(OUT_AF)) u_oq (
    .clk(clk), .rst_n(rst_n), .flush(1'b0),
    .wr_en(o_wr), .wr_data(o_wdata),
    .rd_en(o_pop), .rd_data(o_rdata), .rd_valid(o_rvalid),
    .count(), .full(out_full), .almost_full(out_af)
  );

  generate
    if (BRIEF_EN != 0) begin : g_ofull
      assign o_wdata = o_wfull;
      assign o_rfull = o_rdata;
    end else begin : g_ohdr
      assign o_wdata = o_wfull[319:256];
      assign o_rfull = {1'b0, o_rdata, 256'd0};
    end
  endgenerate

  fbe_out u_out (
    .clk(clk), .rst_n(rst_n),
    .ent_data(o_rfull), .ent_valid(o_rvalid), .ent_pop(o_pop),
    .m_axis_tdata(m_axis_tdata), .m_axis_tvalid(m_axis_tvalid),
    .m_axis_tready(m_axis_tready), .m_axis_tlast(m_axis_tlast)
  );

  assign irq_frame_done = footer_push;

  // ------------------------------------------------------------ frame counters
  always @(posedge clk) begin
    if (!rst_n || sof) begin
      c_detected <= 24'd0;
      c_accepted <= 24'd0;
      c_emitted  <= 24'd0;
      c_dmax     <= 24'd0;
      c_dfifo    <= 24'd0;
    end else begin
      if (det)                   c_detected <= c_detected + 24'd1;
      if (accept)                c_accepted <= c_accepted + 24'd1;
      if (direct_wr || kq_pop)   c_emitted  <= c_emitted + 24'd1;
      if (det && rej_max)        c_dmax     <= c_dmax + 24'd1;
      if (det && !rej_max && rej_fifo) c_dfifo <= c_dfifo + 24'd1;
    end
  end

`ifndef SYNTHESIS
  always @(posedge clk) begin
    if (rst_n && o_wr)
      assert (!out_full) else $error("fbe_top: output FIFO overflow");
  end
`endif

`ifdef FBE_DEBUG
  always @(posedge clk) begin
    if (sof) $display("%0t SOF", $time);
    if (clr_q) $display("%0t CLR", $time);
    if (det) $display("%0t DET (%0d,%0d) s=%0d push=%0d cnt=%0d px=%0d py=%0d", $time, k_x, k_y,
                      k_score, kq_push, kq_count, px_q, py_q);
    if (kq_pop) $display("%0t POP (%0d,%0d) drain=%0d", $time, h_x, h_y, pop_drain);
    if (footer_push) $display("%0t FOOTER abort=%0d", $time, footer_abort);
  end
`endif

endmodule

`default_nettype wire
