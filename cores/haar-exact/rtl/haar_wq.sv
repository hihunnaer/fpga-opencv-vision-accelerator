// Window queue / reorder buffer.
//
// Variance-passing windows arrive in OpenCV scan order (scale, y, x).  Each entry is
//   resolved  in order: OpenCV skips position x+step when the window at x was evaluated
//             and rejected by stage 0.  Entry e (flag adj = previous queue entry is its
//             x-step neighbour) is skipped iff entry e-1 was evaluated and its stage-0
//             result is "reject".
//   dispatched in order to any free engine, speculatively (before it is resolved), so
//             the engines never wait for the in-order stage-0 chain; an entry later
//             resolved as skipped cancels its engine (kill), an entry resolved as
//             skipped before dispatch is dropped without using an engine.
//   retired   in order; passing, non-skipped windows are emitted as output records,
//             so the output order equals single-threaded OpenCV.
// SPDX-License-Identifier: MIT
module haar_wq #(
  parameter integer NENG = 4,
  parameter integer QD   = 64,     // power of two; at most QD-1 entries are used
  parameter integer TW   = 6       // log2(QD)
) (
  input  logic                 clk,
  input  logic                 rst,
  input  logic                 frame_start,
  // push (from producer, after the rsqrt pipeline)
  input  logic                 push_v,
  input  logic [5:0]           push_scale,
  input  logic [10:0]          push_x,
  input  logic [10:0]          push_y,
  input  logic [15:0]          push_g,
  input  logic [31:0]          push_vnf,
  input  logic                 push_adj,
  output logic [TW:0]          count,
  output logic                 q_empty,
  output logic [15:0]          oldest_g,
  input  logic [15:0]          g_done,          // integral rows < g_done are in the band
  input  logic                 producer_done,
  // engines
  input  logic [NENG-1:0]      eng_busy,
  input  logic [NENG*TW-1:0]   eng_tag,
  output logic [NENG-1:0]      eng_start,
  output logic [TW-1:0]        start_tag,
  output logic [10:0]          start_x,
  output logic [15:0]          start_g,
  output logic [31:0]          start_vnf,
  output logic [NENG-1:0]      eng_kill,
  input  logic [NENG-1:0]      rep_s0_v,
  input  logic [NENG-1:0]      rep_s0_rej,
  input  logic [NENG-1:0]      rep_done_v,
  input  logic [NENG-1:0]      rep_pass,
  input  logic [NENG*5-1:0]    rep_exit,
  input  logic [NENG*TW-1:0]   rep_tag,
  // output record stream
  output logic                 out_v,
  output logic [31:0]          out_data,
  output logic                 out_last,
  output logic                 out_user,
  input  logic                 out_ready,
  output logic                 frame_done,
  // statistics (cleared at frame_start)
  output logic [31:0]          st_passed,
  output logic [31:0]          st_killed,
  output logic [31:0]          st_skipped,
  output logic [25*32-1:0]     st_exit
);
  // ------------------------------------------------------------------ storage
  logic [TW:0] pp, rp, dp, rt;
  logic        e_adj  [0:QD-1];
  logic        e_disp [0:QD-1];
  logic        e_res  [0:QD-1];
  logic        e_skip [0:QD-1];
  logic        e_s0k  [0:QD-1];
  logic        e_s0r  [0:QD-1];
  logic        e_done [0:QD-1];
  logic        e_pass [0:QD-1];
  logic [4:0]  e_exit [0:QD-1];
  logic [15:0] e_g    [0:QD-1];
  // descriptor payload (LUT RAM, asynchronous read)
  logic [42:0] m_disp [0:QD-1];    // {vnf[31:0], x[10:0]}
  logic [27:0] m_ret  [0:QD-1];    // {scale[5:0], y[10:0], x[10:0]}

  assign count    = pp - rt;
  assign q_empty  = (pp == rt);
  assign oldest_g = e_g[rt[TW-1:0]];

  // ------------------------------------------------------------------ resolve
  logic [TW-1:0] ri, rprev;
  logic          r_has, res_now, skip_now;
  assign ri    = rp[TW-1:0];
  assign rprev = ri - 1'b1;
  assign r_has = (rp != pp);
  always @* begin
    res_now  = 1'b0;
    skip_now = 1'b0;
    if (r_has) begin
      if (!e_adj[ri]) begin
        res_now = 1'b1;
      end else if (e_skip[rprev]) begin
        res_now = 1'b1;
      end else if (e_s0k[rprev]) begin
        res_now  = 1'b1;
        skip_now = e_s0r[rprev];
      end
    end
  end
  // dispatch is registered (st_v/st_*): an engine sees its start one cycle after the
  // dispatch decision; until then it counts as busy (busy_eff) and a kill of that entry
  // squashes the pending start.
  logic [NENG-1:0] st_v;
  logic [TW-1:0]   st_tag;
  logic [10:0]     st_x;
  logic [15:0]     st_g;
  logic [31:0]     st_vnf;
  logic [NENG-1:0] busy_eff;
  logic            squash;
  assign busy_eff = eng_busy | st_v;
  assign squash   = res_now && skip_now && (st_v != '0) && (st_tag == ri);
  always @* begin
    for (int i = 0; i < NENG; i++)
      eng_kill[i] = res_now && skip_now && e_disp[ri] && eng_busy[i] && (eng_tag[i*TW +: TW] == ri);
  end
  assign eng_start = squash ? '0 : st_v;
  assign start_tag = st_tag;
  assign start_x   = st_x;
  assign start_vnf = st_vnf;
  assign start_g   = st_g;

  // ------------------------------------------------------------------ dispatch
  logic [TW-1:0] di;
  logic          d_has, d_drop, d_go;
  logic [NENG-1:0] free_onehot;
  assign di     = dp[TW-1:0];
  assign d_has  = (dp != pp);
  assign d_drop = d_has && ((e_res[di] && e_skip[di]) || (rp == dp && res_now && skip_now));
  always @* begin
    free_onehot = '0;
    for (int i = NENG - 1; i >= 0; i--)
      if (!busy_eff[i]) begin
        free_onehot = '0;
        free_onehot[i] = 1'b1;
      end
  end
  // A window is pushed only after the token that wrote its last integral entry (row g+24,
  // column x+24), so every queued window is immediately dispatchable (asserted below).
  assign d_go = d_has && !d_drop && (free_onehot != '0);
  always_ff @(posedge clk) begin
    if (rst) begin
      st_v <= '0;
    end else begin
      st_v   <= d_go ? free_onehot : '0;
      st_tag <= di;
      st_x   <= m_disp[di][10:0];
      st_vnf <= m_disp[di][42:11];
      st_g   <= e_g[di];
    end
  end

  // ------------------------------------------------------------------ output FIFO
  localparam integer OFD = 16;
  logic [33:0] ofifo [0:OFD-1];     // {user, last, data}
  logic [4:0]  of_wp, of_rp;
  logic        of_push, of_full;
  logic [33:0] of_wdata;
  assign of_full  = (of_wp - of_rp) == OFD[4:0];
  assign out_v    = (of_wp != of_rp);
  assign out_data = ofifo[of_rp[3:0]][31:0];
  assign out_last = ofifo[of_rp[3:0]][32];
  assign out_user = ofifo[of_rp[3:0]][33];

  // ------------------------------------------------------------------ retire
  logic [TW-1:0] ti;
  logic          t_has, t_go, t_emit;
  logic          first_rec, trailer_sent;
  logic [23:0]   rec_cnt;
  logic          trailer_go;
  assign ti     = rt[TW-1:0];
  assign t_has  = (rt != rp);                       // resolved entries only
  assign t_emit = t_has && !e_skip[ti] && e_done[ti] && e_pass[ti];
  assign t_go   = t_has && (e_skip[ti] || (e_done[ti] && (!e_pass[ti] || !of_full)));
  assign trailer_go = producer_done && !trailer_sent && (pp == rt) && (busy_eff == '0) && !of_full;
  always @* begin
    of_push  = 1'b0;
    of_wdata = 34'd0;
    if (t_go && t_emit) begin
      of_push  = 1'b1;
      of_wdata = {first_rec, 1'b0, 2'b00, m_ret[ti][27:22], 1'b0, m_ret[ti][21:11], 1'b0, m_ret[ti][10:0]};
    end else if (trailer_go) begin
      of_push  = 1'b1;
      of_wdata = {first_rec, 1'b1, 1'b1, 7'd0, rec_cnt};
    end
  end
  assign frame_done = trailer_go && !(t_go && t_emit);

  // ------------------------------------------------------------------ sequential
  logic [31:0] exit_cnt [0:24];
  logic        sr_v, sr_skip, sr_disp, sr_pass;
  logic [4:0]  sr_exit;
  genvar g;
  generate
    for (g = 0; g < 25; g = g + 1) begin : g_exit
      assign st_exit[g*32 +: 32] = exit_cnt[g];
    end
  endgenerate

  always_ff @(posedge clk) begin
    if (rst) begin
      pp <= '0; rp <= '0; dp <= '0; rt <= '0;
      of_wp <= '0; of_rp <= '0;
      first_rec <= 1'b1;
      trailer_sent <= 1'b1;
      sr_v <= 1'b0;
      rec_cnt <= 24'd0;
      st_passed <= 32'd0; st_killed <= 32'd0; st_skipped <= 32'd0;
      for (int k = 0; k < 25; k++) exit_cnt[k] <= 32'd0;
      for (int k = 0; k < QD; k++) begin
        e_adj[k] <= 1'b0; e_disp[k] <= 1'b0; e_res[k] <= 1'b0; e_skip[k] <= 1'b0;
        e_s0k[k] <= 1'b0; e_s0r[k] <= 1'b0; e_done[k] <= 1'b0; e_pass[k] <= 1'b0;
        e_exit[k] <= 5'd0; e_g[k] <= 16'd0;
      end
    end else begin
      if (frame_start) begin
        first_rec <= 1'b1;
        trailer_sent <= 1'b0;
        rec_cnt <= 24'd0;
        st_passed <= 32'd0; st_killed <= 32'd0; st_skipped <= 32'd0;
        for (int k = 0; k < 25; k++) exit_cnt[k] <= 32'd0;
      end
      // engine reports
      for (int i = 0; i < NENG; i++) begin
        if (rep_s0_v[i]) begin
          e_s0k[rep_tag[i*TW +: TW]] <= 1'b1;
          e_s0r[rep_tag[i*TW +: TW]] <= rep_s0_rej[i];
        end
        if (rep_done_v[i]) begin
          e_done[rep_tag[i*TW +: TW]] <= 1'b1;
          e_pass[rep_tag[i*TW +: TW]] <= rep_pass[i];
          e_exit[rep_tag[i*TW +: TW]] <= rep_exit[i*5 +: 5];
        end
      end
      // push
      if (push_v) begin
        e_adj[pp[TW-1:0]]  <= push_adj;
        e_disp[pp[TW-1:0]] <= 1'b0;
        e_res[pp[TW-1:0]]  <= 1'b0;
        e_skip[pp[TW-1:0]] <= 1'b0;
        e_s0k[pp[TW-1:0]]  <= 1'b0;
        e_s0r[pp[TW-1:0]]  <= 1'b0;
        e_done[pp[TW-1:0]] <= 1'b0;
        e_pass[pp[TW-1:0]] <= 1'b0;
        e_g[pp[TW-1:0]]    <= push_g;
        m_disp[pp[TW-1:0]] <= {push_vnf, push_x};
        m_ret[pp[TW-1:0]]  <= {push_scale, push_y, push_x};
        pp <= pp + 1'b1;
      end
      // resolve
      if (res_now) begin
        e_res[ri]  <= 1'b1;
        e_skip[ri] <= skip_now;
        rp <= rp + 1'b1;
      end
      // dispatch
      if (d_drop || d_go) begin
        e_disp[di] <= 1'b1;
        dp <= dp + 1'b1;
      end
      // retire
      if (t_go) begin
        rt <= rt + 1'b1;
      end
      // statistics of the retired entry (registered one cycle: off the critical path)
      sr_v    <= t_go;
      sr_skip <= e_skip[ti];
      sr_disp <= e_disp[ti];
      sr_pass <= e_pass[ti];
      sr_exit <= e_exit[ti];
      if (sr_v) begin
        if (sr_skip) begin
          st_skipped <= st_skipped + 32'd1;
          if (sr_disp) st_killed <= st_killed + 32'd1;
        end else if (sr_pass) begin
          st_passed <= st_passed + 32'd1;
        end else begin
          exit_cnt[sr_exit] <= exit_cnt[sr_exit] + 32'd1;
        end
      end
      // output FIFO
      if (of_push) begin
        ofifo[of_wp[3:0]] <= of_wdata;
        of_wp <= of_wp + 5'd1;
        first_rec <= 1'b0;
        if (t_go && t_emit) rec_cnt <= rec_cnt + 24'd1;
      end
      if (trailer_go && !(t_go && t_emit)) trailer_sent <= 1'b1;
      if (out_v && out_ready) of_rp <= of_rp + 5'd1;
    end
  end

`ifdef DEBUG_HANG
  logic [31:0] dbg_cyc;
  always @(posedge clk) begin
    dbg_cyc <= rst ? 0 : dbg_cyc + 1;
    if (dbg_cyc[19:0] == 0)
      $display("wq cyc=%0d pp=%0d rp=%0d dp=%0d rt=%0d busy=%b ovalid=%b ofull=%b pdone=%b gdone=%0d g[dp]=%0d res=%b skip=%b done=%b disp=%b adj=%b s0k_prev=%b",
               dbg_cyc, pp, rp, dp, rt, eng_busy, out_v, of_full, producer_done, g_done, e_g[di],
               e_res[ti], e_skip[ti], e_done[ti], e_disp[ti], e_adj[ri], e_s0k[rprev]);
  end
`endif
`ifndef SYNTHESIS
  // immediate assertions (simulation)
  always @(posedge clk) begin
    if (!rst) begin
      if (push_v && count >= QD[TW:0] - 1) $error("haar_wq: push into full queue");
      if (d_go && dp == rp && res_now && skip_now) $error("haar_wq: dispatch of skipped entry");
      if (d_go && ((g_done - e_g[di]) < 16'd24 || (g_done - e_g[di]) >= 16'h8000)) $error("haar_wq: dispatch before band rows are written");
    end
  end
`endif
endmodule
