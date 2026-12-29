// fbe_top_v3 -- multi-scale ORB feature engine + cv2.BFMatcher-exact frame-to-frame matcher
// (docs/spec_v3.md section 2) = fbe_top_v2 (unchanged) + fbe_v3_adapter + fbe_bfm.
//
// ============================================================================ ports
// Same external ports as fbe_top_v2 / fbe_top: AXI4-Stream video in (8-bit, tuser = SOF, tlast = EOL),
// AXI4-Stream out (64-bit), AXI4-Lite (8-bit addresses; v2 map at 0x00..0x7F unchanged, matcher
// registers at 0x80..0x9C, see fbe_v3_regs), irq_frame_done.
//
// ============================================================================ output stream (per frame)
//   1. the fbe_top_v2 beats of the frame, unchanged except TLAST = 0: keypoint records (header +
//      4 descriptor words, all levels, both valid and invalid records), then NLEV footers (F, or E if
//      the frame was aborted) in level order;
//   2. the matcher records of the frame (tag 3, fbe_bfm format, in increasing query index i);
//   3. the matcher footer (tag F, fbe_bfm format), TLAST = 1 -- the only TLAST of the frame.
//   A parser splits at the NLEV-th v2 footer (level NLEV-1); everything after it up to TLAST is the
//   matcher part. Query index i = rank of a VALID v2 record of this frame in stream order; train index
//   j = the same rank in the previous frame (of this sequence), so the host maps i / j back to
//   (level, x, y) from the v2 records it received.
//   irq_frame_done: one-clock pulse, one clock after the TLAST beat is accepted on m_axis.
//
// ============================================================================ datapath
//   s_axis -> fbe_top_v2 -> fork: every v2 beat goes to the output (state V2) AND to the adapter
//   (descriptor words of valid records + an END marker per frame) -> lockstep into both fbe_bfm
//   inputs (sequence mode: frame k = query set against frame k-1 and train set for frame k+1)
//   -> fbe_bfm records -> match FIFO (MQ_DEPTH x 65) -> output (state M, after the frame's v2 TLAST,
//   until the matcher footer; both the v2 output and the match FIFO output pass a 2-entry register stage
//   fbe_v3_skid first). A v2 beat is taken only when the output skid has room AND the adapter
//   FIFO has room; in state M the v2 stream is held.
//   Deadlock freedom: in state V2 the matcher's output for the current frame (<= min(N, MAX_Q) records
//   + 1 footer <= 1025 beats) always fits into the match FIFO (MQ_DEPTH - 2) plus fbe_bfm's own
//   16-entry FIFO, so fbe_bfm never stalls the adapter on output credits while the v2 frame is still
//   being forwarded; in state M the matcher only needs descriptors that have already left fbe_top_v2.
//
// ============================================================================ frame configuration
//   The matcher CSRs (mode, ratio_en, num, den, RESTART, ABORT_FLUSH) are captured into a 4-entry
//   config FIFO when a SOF beat (tuser = 1) is accepted on s_axis (fbe_top_v2's ingress turns every
//   accepted tuser beat into exactly one frame with NLEV footers, normal, aborted or ERR_CFG), and
//   popped by the adapter at that frame's END. While the FIFO is full (4 frames between SOF and the
//   end of their matcher set) s_axis_tready is held low.
//
// ============================================================================ errors / abort / reset
//   * Aborted v2 frame (protocol error, E footers): its body is a prefix of the golden records; the
//     VALID records of that prefix are the frame's query set (matched against the previous frame) and,
//     by default, the train set of the next frame. With MCTRL.ABORT_FLUSH = 1 the next frame is
//     matched against an empty train set instead.
//   * ERR_CFG frame (E footers only): empty query set (footer only), empty train set for the next one.
//   * rst_n: everything (fbe_top_v2, adapter, both fbe_bfm banks, FIFOs, registers) is cleared; the
//     next frame is matched against an empty train set (like frame 0).
//   * MCTRL.RESTART: the next frame (next SOF) is matched against an empty train set.
`default_nettype none

module fbe_top_v3 #(
  parameter NLEV          = 2,
  parameter LANES         = 4,      // integrated build: 4 (8 fails timing; 4 meets 75 MHz at -8, 50 MHz at -6; see synth_v3.md)
  parameter MAX_W         = 1280,
  parameter MAX_H         = 1024,
  parameter KP_FIFO_DEPTH = 1024,
  parameter RAST_DEPTH    = 1024,
  parameter MAX_T         = 1024,
  parameter MAX_Q         = 1024,
  parameter MQ_DEPTH      = 1024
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
  output reg         irq_frame_done
);

`ifndef SYNTHESIS
  initial begin
    if (MQ_DEPTH < MAX_Q + 2 - 16 || (1 << $clog2(MQ_DEPTH)) != MQ_DEPTH)
      $fatal(1, "fbe_top_v3: MQ_DEPTH=%0d must be a power of 2 >= MAX_Q - 14", MQ_DEPTH);
  end
`endif

  // ------------------------------------------------------------ registers (splitter + v3 CSRs)
  wire [7:0]  v_awaddr, v_araddr;
  wire [31:0] v_wdata, v_rdata;
  wire [3:0]  v_wstrb;
  wire        v_awvalid, v_awready, v_wvalid, v_wready, v_bvalid, v_bready;
  wire        v_arvalid, v_arready, v_rvalid, v_rready;
  wire [1:0]  v_bresp, v_rresp;
  wire [1:0]  c_mode;
  wire        c_ratio_en, c_restart, c_abort_flush;
  wire [7:0]  c_num, c_den;
  wire        sof_acc;
  wire        ftr_out;
  wire [63:0] ftr_word;
  wire        bfm_wbank, bfm_spend, bfm_busy;
  reg  [2:0]  cq_cnt;

  fbe_v3_regs #(.LANES(LANES), .MAX_T(MAX_T), .MAX_Q(MAX_Q)) u_regs (
    .clk(clk), .rst_n(rst_n),
    .s_axil_awaddr(s_axil_awaddr), .s_axil_awvalid(s_axil_awvalid), .s_axil_awready(s_axil_awready),
    .s_axil_wdata(s_axil_wdata), .s_axil_wstrb(s_axil_wstrb), .s_axil_wvalid(s_axil_wvalid),
    .s_axil_wready(s_axil_wready), .s_axil_bresp(s_axil_bresp), .s_axil_bvalid(s_axil_bvalid),
    .s_axil_bready(s_axil_bready),
    .s_axil_araddr(s_axil_araddr), .s_axil_arvalid(s_axil_arvalid), .s_axil_arready(s_axil_arready),
    .s_axil_rdata(s_axil_rdata), .s_axil_rresp(s_axil_rresp), .s_axil_rvalid(s_axil_rvalid),
    .s_axil_rready(s_axil_rready),
    .v_awaddr(v_awaddr), .v_awvalid(v_awvalid), .v_awready(v_awready),
    .v_wdata(v_wdata), .v_wstrb(v_wstrb), .v_wvalid(v_wvalid), .v_wready(v_wready),
    .v_bvalid(v_bvalid), .v_bready(v_bready),
    .v_araddr(v_araddr), .v_arvalid(v_arvalid), .v_arready(v_arready),
    .v_rdata(v_rdata), .v_rvalid(v_rvalid), .v_rready(v_rready),
    .m_mode(c_mode), .m_ratio_en(c_ratio_en), .m_num(c_num), .m_den(c_den),
    .m_restart(c_restart), .m_abort_flush(c_abort_flush), .restart_ack(sof_acc),
    .ftr_valid(ftr_out), .ftr(ftr_word),
    .mstat({cq_cnt, 1'b0, bfm_busy, bfm_spend, bfm_wbank})
  );

  // ------------------------------------------------------------ per-frame config FIFO (4 entries)
  // entry {abort_flush, restart, ratio_en, mode[1:0], den[7:0], num[7:0]}
  localparam CQW = 21;
  wire       cq_full = cq_cnt[2];
  wire       v2_s_tready;
  assign s_axis_tready = v2_s_tready && !cq_full;
  assign sof_acc       = s_axis_tvalid && s_axis_tready && s_axis_tuser;
  reg  [CQW-1:0] cq_mem [0:3];
  reg  [1:0]     cq_wp, cq_rp;
  wire           cq_pop;
  wire [CQW-1:0] cq_h = cq_mem[cq_rp];
  wire           cq_valid = (cq_cnt != 3'd0);
  always @(posedge clk) begin
    if (sof_acc) cq_mem[cq_wp] <= {c_abort_flush, c_restart, c_ratio_en, c_mode, c_den, c_num};
    if (!rst_n) begin
      cq_wp <= 2'd0; cq_rp <= 2'd0; cq_cnt <= 3'd0;
    end else begin
      if (sof_acc) cq_wp <= cq_wp + 2'd1;
      if (cq_pop)  cq_rp <= cq_rp + 2'd1;
      cq_cnt <= cq_cnt + {2'd0, sof_acc} - {2'd0, cq_pop};
    end
  end

  // ------------------------------------------------------------ v2 engine (unchanged)
  wire [63:0] v2o_tdata, v2_tdata;
  wire        v2o_tvalid, v2o_tready, v2o_tlast, v2_tvalid, v2_tlast;
  // v2 frame-done pulse (its last footer written into its output FIFO; v2 status registers updated).
  // Not a port of fbe_top_v3 (irq_frame_done is the end of the whole v3 frame); public for the testbench.
  wire        v2_irq /* verilator public_flat_rd */;
  fbe_top_v2 #(.NLEV(NLEV), .MAX_W(MAX_W), .MAX_H(MAX_H), .KP_FIFO_DEPTH(KP_FIFO_DEPTH),
               .RAST_DEPTH(RAST_DEPTH)) u_v2 (
    .clk(clk), .rst_n(rst_n),
    .s_axis_tdata(s_axis_tdata), .s_axis_tvalid(s_axis_tvalid && !cq_full),
    .s_axis_tready(v2_s_tready), .s_axis_tuser(s_axis_tuser), .s_axis_tlast(s_axis_tlast),
    .m_axis_tdata(v2o_tdata), .m_axis_tvalid(v2o_tvalid), .m_axis_tready(v2o_tready),
    .m_axis_tlast(v2o_tlast),
    .s_axil_awaddr(v_awaddr), .s_axil_awvalid(v_awvalid), .s_axil_awready(v_awready),
    .s_axil_wdata(v_wdata), .s_axil_wstrb(v_wstrb), .s_axil_wvalid(v_wvalid),
    .s_axil_wready(v_wready), .s_axil_bresp(v_bresp), .s_axil_bvalid(v_bvalid),
    .s_axil_bready(v_bready),
    .s_axil_araddr(v_araddr), .s_axil_arvalid(v_arvalid), .s_axil_arready(v_arready),
    .s_axil_rdata(v_rdata), .s_axil_rresp(v_rresp), .s_axil_rvalid(v_rvalid),
    .s_axil_rready(v_rready),
    .irq_frame_done(v2_irq)
  );

  // ------------------------------------------------------------ register stages (timing)
  // v2 output and match FIFO output each pass a 2-entry skid with a registered ready, so the mux /
  // fork decisions below never reach a block-RAM read enable combinationally.
  wire        v2_take, mf_take;
  wire [64:0] mf_data, mfo_data;
  wire        mf_valid, mfo_valid, mfo_pop;
  fbe_v3_skid #(.W(65)) u_sk_v2 (
    .clk(clk), .rst_n(rst_n), .in_valid(v2o_tvalid), .in_data({v2o_tlast, v2o_tdata}),
    .in_ready(v2o_tready), .out_valid(v2_tvalid), .out_data({v2_tlast, v2_tdata}), .out_pop(v2_take));
  fbe_v3_skid #(.W(65)) u_sk_mf (
    .clk(clk), .rst_n(rst_n), .in_valid(mfo_valid), .in_data(mfo_data),
    .in_ready(mfo_pop), .out_valid(mf_valid), .out_data(mf_data), .out_pop(mf_take));

  // ------------------------------------------------------------ output skid + fork / mux
  reg         st_m;               // 0 = forwarding v2 beats, 1 = forwarding matcher beats
  reg  [64:0] q0, q1;             // {tlast, tdata}
  reg  [1:0]  qn;
  wire        room   = !qn[1];
  wire        adp_rdy;
  wire        o_hs   = m_axis_tvalid && m_axis_tready;
  assign      v2_take   = !st_m && v2_tvalid && room && adp_rdy;
  assign      mf_take   = st_m && mf_valid && room;
  wire        s_take    = v2_take || mf_take;
  wire [64:0] s_beat    = st_m ? mf_data : {1'b0, v2_tdata};
  assign ftr_out  = mf_take && mf_data[64];
  assign ftr_word = mf_data[63:0];

  always @(posedge clk) begin
    if (!rst_n) begin
      st_m <= 1'b0;
      qn   <= 2'd0;
      irq_frame_done <= 1'b0;
    end else begin
      if (v2_take && v2_tlast) st_m <= 1'b1;
      if (mf_take && mf_data[64]) st_m <= 1'b0;
      qn <= qn + {1'b0, s_take} - {1'b0, o_hs};
      irq_frame_done <= o_hs && m_axis_tlast;
    end
  end
  always @(posedge clk) begin
    if (o_hs) begin
      if (qn == 2'd2) q0 <= q1;
      else            q0 <= s_beat;
    end else if (s_take) begin
      if (qn == 2'd0) q0 <= s_beat;
      else            q1 <= s_beat;
    end
  end
  assign m_axis_tvalid = (qn != 2'd0);
  assign m_axis_tdata  = q0[63:0];
  assign m_axis_tlast  = q0[64];

  // ------------------------------------------------------------ adapter
  wire [63:0] t_d, q_d;
  wire        t_v, t_l, t_r, q_v, q_l, q_r;
  fbe_v3_adapter u_adp (
    .clk(clk), .rst_n(rst_n),
    .in_push(v2_take), .in_data(v2_tdata), .in_last(v2_tlast), .in_ready(adp_rdy),
    .cq_valid(cq_valid), .cq_restart(cq_h[19]), .cq_abort_flush(cq_h[20]), .cq_pop(cq_pop),
    .t_data(t_d), .t_valid(t_v), .t_last(t_l), .t_ready(t_r),
    .q_data(q_d), .q_valid(q_v), .q_last(q_l), .q_ready(q_r)
  );

  // ------------------------------------------------------------ matcher
  wire [63:0] b_tdata;
  wire        b_tvalid, b_tready, b_tlast;
  fbe_bfm #(.LANES(LANES), .MAX_T(MAX_T), .MAX_Q(MAX_Q)) u_bfm (
    .clk(clk), .rst_n(rst_n),
    .s_t_axis_tdata(t_d), .s_t_axis_tvalid(t_v), .s_t_axis_tready(t_r), .s_t_axis_tlast(t_l),
    .s_q_axis_tdata(q_d), .s_q_axis_tvalid(q_v), .s_q_axis_tready(q_r), .s_q_axis_tlast(q_l),
    .m_axis_tdata(b_tdata), .m_axis_tvalid(b_tvalid), .m_axis_tready(b_tready),
    .m_axis_tlast(b_tlast),
    .cfg_mode(cq_h[17:16]), .cfg_ratio_en(cq_h[18]), .cfg_num(cq_h[7:0]), .cfg_den(cq_h[15:8]),
    .cfg_auto_swap(1'b1), .swap_req(1'b0),
    .st_wbank(bfm_wbank), .st_swap_pend(bfm_spend), .st_busy(bfm_busy)
  );

  // ------------------------------------------------------------ match FIFO
  wire mf_af;
  assign b_tready = !mf_af;
  /* verilator lint_off PINCONNECTEMPTY */
  fbe_v3_fifo #(.WIDTH(65), .DEPTH(MQ_DEPTH), .AF_MARGIN(2)) u_mf (
    .clk(clk), .rst_n(rst_n), .flush(1'b0),
    .wr_en(b_tvalid && b_tready), .wr_data({b_tlast, b_tdata}),
    .rd_en(mfo_pop && mfo_valid), .rd_data(mfo_data), .rd_valid(mfo_valid),
    .count(), .full(), .almost_full(mf_af)
  );
  /* verilator lint_on PINCONNECTEMPTY */

  /* verilator lint_off UNUSEDSIGNAL */
  wire unused_ok = &{1'b0, v_bresp, v_rresp, v2_irq};
  /* verilator lint_on UNUSEDSIGNAL */

`ifndef SYNTHESIS
  always @(posedge clk) begin
    if (rst_n) begin
      assert (!(sof_acc && cq_full)) else $error("fbe_top_v3: config FIFO overflow");
      assert (!(cq_pop && !cq_valid)) else $error("fbe_top_v3: config FIFO underflow");
      assert (!(st_m && v2_take)) else $error("fbe_top_v3: v2 beat taken in state M");
    end
  end
`endif

endmodule

`default_nettype wire
