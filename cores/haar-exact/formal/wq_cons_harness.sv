// G5 property 3: window-queue conservation / ordering / kill safety of haar_wq.
//
// DUT: unmodified rtl/haar_wq.sv, NENG=2, QD=8, TW=3 (chparam in the .sby script).  The
// queue pointers and the resolve / dispatch / retire strobes are internal; they are made
// visible with Yosys `expose` (Yosys 0.33 has neither `bind` nor hierarchical references).
//
// Harness shadow model (per queue slot): valid (pushed, not yet retired), dispatched to an
// engine, resolved, skipped, done, pass.  Abstract engines (per engine): busy, held tag,
// "stage-0 reported" flag.  eng_busy / eng_tag / rep_tag are driven from this model (in the
// real engine rep_tag and cur_tag are the same register), the report strobes and payloads
// are free inputs constrained by the engine contract below.
//
// Assumptions:
//   * rst in the first cycle;
//   * producer credit contract: push_v -> count < QD-1;
//   * engine contract: start puts the engine busy with start_tag; kill or rep_done_v makes it
//     idle; reports only from a busy engine and always carry its held tag; rep_s0_v at most
//     once per window and before or together with rep_done_v; a stage-0 reject finishes the
//     window in the same cycle (rep_s0_v && rep_s0_rej -> rep_done_v && !rep_pass), and when
//     both come together the pass bit is the stage-0 result (as in haar_engine);
//   * everything else (push payload/adj, g_done, producer_done, frame_start, out_ready,
//     report timing, pass/exit values) is free.
// SPDX-License-Identifier: MIT
module wq_cons_harness #(
  parameter integer NENG = 2,
  parameter integer QD   = 8,
  parameter integer TW   = 3
) (
  input  logic                 clk,
  input  logic                 rst,
  input  logic                 frame_start,
  input  logic                 push_v,
  input  logic [5:0]           push_scale,
  input  logic [10:0]          push_x,
  input  logic [10:0]          push_y,
  input  logic [15:0]          push_g,
  input  logic [31:0]          push_vnf,
  input  logic                 push_adj,
  input  logic [15:0]          g_done,
  input  logic                 producer_done,
  input  logic [NENG-1:0]      rep_s0_v,
  input  logic [NENG-1:0]      rep_s0_rej,
  input  logic [NENG-1:0]      rep_done_v,
  input  logic [NENG-1:0]      rep_pass,
  input  logic [NENG*5-1:0]    rep_exit,
  input  logic                 out_ready
);
  logic [TW:0]        count;
  logic               q_empty;
  logic [15:0]        oldest_g;
  logic [NENG-1:0]    eng_start, eng_kill;
  logic [TW-1:0]      start_tag;
  logic [10:0]        start_x;
  logic [15:0]        start_g;
  logic [31:0]        start_vnf;
  logic               out_v, out_last, out_user, frame_done;
  logic [31:0]        out_data;
  logic [31:0]        st_passed, st_killed, st_skipped;
  logic [25*32-1:0]   st_exit;
  // exposed internals
  logic [TW:0]        pp, rp, dp, rt;
  logic [TW-1:0]      ri, di, ti;
  logic               res_now, skip_now, d_go, d_drop, t_go, t_emit;

  // abstract engines
  logic [NENG-1:0]    h_busy, h_s0;
  logic [NENG*TW-1:0] h_tag;

  haar_wq u_wq (
    .clk(clk), .rst(rst), .frame_start(frame_start),
    .push_v(push_v), .push_scale(push_scale), .push_x(push_x), .push_y(push_y),
    .push_g(push_g), .push_vnf(push_vnf), .push_adj(push_adj),
    .count(count), .q_empty(q_empty), .oldest_g(oldest_g), .g_done(g_done),
    .producer_done(producer_done),
    .eng_busy(h_busy), .eng_tag(h_tag), .eng_start(eng_start), .start_tag(start_tag),
    .start_x(start_x), .start_g(start_g), .start_vnf(start_vnf), .eng_kill(eng_kill),
    .rep_s0_v(rep_s0_v), .rep_s0_rej(rep_s0_rej), .rep_done_v(rep_done_v),
    .rep_pass(rep_pass), .rep_exit(rep_exit), .rep_tag(h_tag),
    .out_v(out_v), .out_data(out_data), .out_last(out_last), .out_user(out_user),
    .out_ready(out_ready), .frame_done(frame_done),
    .st_passed(st_passed), .st_killed(st_killed), .st_skipped(st_skipped), .st_exit(st_exit),
    .pp(pp), .rp(rp), .dp(dp), .rt(rt), .ri(ri), .di(di), .ti(ti),
    .res_now(res_now), .skip_now(skip_now), .d_go(d_go), .d_drop(d_drop),
    .t_go(t_go), .t_emit(t_emit));

  // ---------------------------------------------------------------- shadow model
  logic [QD-1:0] h_valid, h_disp, h_res, h_skip, h_done, h_pass;
  logic [TW:0]   h_count;
  logic [TW-1:0] pslot;
  assign pslot = pp[TW-1:0];

  // pending start: haar_wq registers the dispatch decision (d_go at t -> eng_start at t+1);
  // a skip resolved for that entry at t+1 squashes the start instead of killing an engine
  logic          h_pv;
  logic [TW-1:0] h_ptag;

  always_ff @(posedge clk) begin
    if (rst) begin
      h_valid <= '0; h_disp <= '0; h_res <= '0; h_skip <= '0; h_done <= '0; h_pass <= '0;
      h_count <= '0;
      h_busy <= '0; h_s0 <= '0; h_tag <= '0;
      h_pv <= 1'b0; h_ptag <= '0;
    end else begin
      h_pv   <= d_go;
      h_ptag <= di;
      h_count <= h_count + (push_v ? 1'b1 : 1'b0) - (t_go ? 1'b1 : 1'b0);
      // engine reports (to the slot the engine holds)
      for (int i = 0; i < NENG; i++) begin
        if (rep_done_v[i]) begin
          h_done[h_tag[i*TW +: TW]] <= 1'b1;
          h_pass[h_tag[i*TW +: TW]] <= rep_pass[i];
        end
      end
      if (res_now) begin
        h_res[ri]  <= 1'b1;
        h_skip[ri] <= skip_now;
      end
      if (d_go) h_disp[di] <= 1'b1;
      if (t_go) h_valid[ti] <= 1'b0;
      if (push_v) begin
        h_valid[pslot] <= 1'b1;
        h_disp[pslot] <= 1'b0; h_res[pslot] <= 1'b0; h_skip[pslot] <= 1'b0;
        h_done[pslot] <= 1'b0; h_pass[pslot] <= 1'b0;
      end
      // abstract engines
      for (int i = 0; i < NENG; i++) begin
        if (rep_s0_v[i]) h_s0[i] <= 1'b1;
        if (eng_kill[i] || rep_done_v[i]) h_busy[i] <= 1'b0;
        if (eng_start[i]) begin
          h_busy[i] <= 1'b1;
          h_s0[i]   <= 1'b0;
          h_tag[i*TW +: TW] <= start_tag;
        end
      end
    end
  end

`ifdef FORMAL
  logic f_past_valid = 1'b0;
  always_ff @(posedge clk) f_past_valid <= 1'b1;

  // ---------------------------------------------------------------- assumptions
  always @(*) begin
    if (!f_past_valid) assume (rst);
    if (push_v) assume (count < QD[TW:0] - 1'b1);
    for (int i = 0; i < NENG; i++) begin
      if (rep_s0_v[i])   assume (h_busy[i] && !h_s0[i]);
      if (rep_done_v[i]) assume (h_busy[i] && (h_s0[i] || rep_s0_v[i]));
      if (rep_s0_v[i] && rep_s0_rej[i]) assume (rep_done_v[i] && !rep_pass[i]);
      if (rep_s0_v[i] && rep_done_v[i]) assume (rep_pass[i] == !rep_s0_rej[i]);
    end
  end

  // ---------------------------------------------------------------- assertions
  logic [TW:0] occ_r, occ_d;
  assign occ_r = rp - rt;
  assign occ_d = dp - rt;

  always @(*) begin
    if (f_past_valid && !rst) begin
      // (3a) no overflow; conservation pushes == retires + count
      assert (count <= QD[TW:0] - 1'b1);
      assert (h_count == count);
      // (3b) pointer order rt <= rp <= pp and rt <= dp <= pp (modulo 2^(TW+1))
      assert (occ_r <= count);
      assert (occ_d <= count);
      // (3c) resolve: only live, not yet resolved entries, each exactly once (in order)
      if (res_now) assert (h_valid[ri] && !h_res[ri]);
      // (3d) dispatch: live entry, never dispatched twice, never a skipped entry
      if (d_go) begin
        assert (h_valid[di] && !h_disp[di]);
        assert (!(h_res[di] && h_skip[di]));
        assert (!(res_now && skip_now && ri == di));
      end
      // a dropped entry really is skipped
      if (d_drop) assert (h_valid[di] && !h_disp[di] &&
                          ((h_res[di] && h_skip[di]) || (res_now && skip_now && ri == di)));
      assert ((eng_start & (eng_start - 1'b1)) == '0);          // at most one start
      // (3e) retire: only resolved, finished (done or skipped) live entries
      if (t_go) assert (h_valid[ti] && h_res[ti] && (h_skip[ti] || h_done[ti]));
      // (3f) skipped entries are never emitted; emitted ones passed
      if (t_go && t_emit) assert (!h_skip[ti] && h_done[ti] && h_pass[ti]);
      // (3g) completeness: a dispatched, unfinished entry resolved as skipped is killed in
      //      its engine, or, if its registered start is still pending, the start is squashed
      if (res_now && skip_now && h_disp[ri] && !h_done[ri])
        assert (eng_kill != '0 || (h_pv && h_ptag == ri));
      // registered dispatch: an engine is started exactly for the previous cycle's d_go,
      // with that entry's tag, unless the entry is being resolved as skipped (squash)
      if (!h_pv) assert (eng_start == '0);
      if (h_pv && !(res_now && skip_now && ri == h_ptag))
        assert (eng_start != '0 && start_tag == h_ptag);
      if (h_pv && res_now && skip_now && ri == h_ptag) assert (eng_start == '0);
      // the pending entry is live, dispatched and not (yet) skipped
      if (h_pv) assert (h_valid[h_ptag] && h_disp[h_ptag] && !h_done[h_ptag] &&
                        !(h_res[h_ptag] && h_skip[h_ptag]));
`ifdef SANITY
      // deliberately false: a dispatched entry can be killed -> must FAIL
      assert (eng_kill == '0);
`endif
    end
  end

  genvar k, e;
  generate
    for (k = 0; k < QD; k = k + 1) begin : g_slot
      logic [TW-1:0] off;
      assign off = k[TW-1:0] - rt[TW-1:0];
      always @(*) begin
        if (f_past_valid && !rst) begin
          // live slots are exactly [rt, pp): every pushed entry is retired exactly once
          assert (h_valid[k] == ({1'b0, off} < count));
          // live entries in [dp, pp) were never dispatched, live entries in [rp, pp) are
          // unresolved, live entries in [rt, rp) are resolved (dead slots keep stale flags)
          if ({1'b0, off} >= occ_d && {1'b0, off} < count) assert (!h_disp[k]);
          if ({1'b0, off} >= occ_r && {1'b0, off} < count) assert (!h_res[k]);
          if ({1'b0, off} <  occ_r) assert (h_res[k]);
          // (3i) resolve never runs ahead of dispatch on a skipped entry: an undispatched
          //      live entry is never already resolved as skipped (so the e_res&&e_skip term
          //      of d_drop is unreachable; skips before dispatch use the same-cycle term)
          if ({1'b0, off} >= occ_d && {1'b0, off} < count) assert (!(h_res[k] && h_skip[k]));
        end
      end
    end
    for (e = 0; e < NENG; e = e + 1) begin : g_eng
      logic [TW-1:0] tg;
      assign tg = h_tag[e*TW +: TW];
      always @(*) begin
        if (f_past_valid && !rst) begin
          // (3h) kill only the engine that holds the entry being resolved as skipped
          if (eng_kill[e]) assert (h_busy[e] && tg == ri && res_now && skip_now &&
                                   h_valid[ri] && h_disp[ri]);
          // start only to an idle engine; a pending start never targets a held entry
          if (eng_start[e]) assert (!h_busy[e]);
          if (h_pv && h_busy[e]) assert (tg != h_ptag);
          // a busy engine always holds a live, dispatched, unfinished, not-skipped entry
          if (h_busy[e]) assert (h_valid[tg] && h_disp[tg] && !h_done[tg] &&
                                 !(h_res[tg] && h_skip[tg]));
        end
      end
    end
  endgenerate

  // two engines never hold the same entry
  always @(*) begin
    if (f_past_valid && !rst)
      for (int a = 0; a < NENG; a++)
        for (int b = a + 1; b < NENG; b++)
          if (h_busy[a] && h_busy[b]) assert (h_tag[a*TW +: TW] != h_tag[b*TW +: TW]);
  end

  // ---------------------------------------------------------------- covers
  // `FCOVER(k, cond)`: cover() normally; with -D REACH=k it becomes assert(!cond) so an
  // ABC bmc3 counterexample witnesses reachability (see engine_idx_harness.sv)
`ifdef REACH
`define FCOVER(k, c) always @(*) if (f_past_valid && !rst && (`REACH == k)) assert (!(c));
`else
`define FCOVER(k, c) always @(*) if (f_past_valid && !rst) cover (c);
`endif
  `FCOVER(1, eng_kill != '0)                                    // a kill happens
  `FCOVER(2, d_drop && !(res_now && skip_now && ri == di))      // EXPECTED UNREACHABLE (see 3i)
  `FCOVER(3, d_drop && res_now && skip_now && ri == di)         // skipped in the same cycle
  `FCOVER(4, t_go && h_skip[ti] && h_disp[ti])                  // killed entry retired
  `FCOVER(5, t_go && t_emit)                                    // passing window emitted
  `FCOVER(6, out_v && !out_ready)                               // output stall
  `FCOVER(7, count == QD[TW:0] - 1'b1)                          // queue full
  `FCOVER(8, h_busy == {NENG{1'b1}})                            // all engines busy
  `FCOVER(9, h_pv && res_now && skip_now && ri == h_ptag)       // pending start squashed
`undef FCOVER
`endif
endmodule
