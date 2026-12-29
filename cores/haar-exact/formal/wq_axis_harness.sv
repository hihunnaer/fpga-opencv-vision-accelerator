// G5 property 2: AXI4-Stream protocol of haar_wq's output (out_v/out_data/out_last/
// out_user/out_ready) and reset behaviour.
//
// The DUT is the unmodified rtl/haar_wq.sv with NENG=2, QD=8, TW=3 (set by chparam in the
// .sby script).  of_wp / of_rp are internal and made visible with Yosys `expose` (Yosys 0.33
// has neither `bind` nor hierarchical references).
//
// Environment: completely free.  Every input of haar_wq (producer push, engine status and
// reports, g_done, producer_done, frame_start, out_ready) is an unconstrained primary input;
// the only assumption is that rst is asserted in the first cycle.  The protocol therefore
// holds for any producer / engine behaviour, including ones violating their own contracts.
// SPDX-License-Identifier: MIT
module wq_axis_harness #(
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
  input  logic [NENG-1:0]      eng_busy,
  input  logic [NENG*TW-1:0]   eng_tag,
  input  logic [NENG-1:0]      rep_s0_v,
  input  logic [NENG-1:0]      rep_s0_rej,
  input  logic [NENG-1:0]      rep_done_v,
  input  logic [NENG-1:0]      rep_pass,
  input  logic [NENG*5-1:0]    rep_exit,
  input  logic [NENG*TW-1:0]   rep_tag,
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
  logic [4:0]         of_wp, of_rp;     // exposed

  haar_wq u_wq (
    .clk(clk), .rst(rst), .frame_start(frame_start),
    .push_v(push_v), .push_scale(push_scale), .push_x(push_x), .push_y(push_y),
    .push_g(push_g), .push_vnf(push_vnf), .push_adj(push_adj),
    .count(count), .q_empty(q_empty), .oldest_g(oldest_g), .g_done(g_done),
    .producer_done(producer_done),
    .eng_busy(eng_busy), .eng_tag(eng_tag), .eng_start(eng_start), .start_tag(start_tag),
    .start_x(start_x), .start_g(start_g), .start_vnf(start_vnf), .eng_kill(eng_kill),
    .rep_s0_v(rep_s0_v), .rep_s0_rej(rep_s0_rej), .rep_done_v(rep_done_v),
    .rep_pass(rep_pass), .rep_exit(rep_exit), .rep_tag(rep_tag),
    .out_v(out_v), .out_data(out_data), .out_last(out_last), .out_user(out_user),
    .out_ready(out_ready), .frame_done(frame_done),
    .st_passed(st_passed), .st_killed(st_killed), .st_skipped(st_skipped), .st_exit(st_exit),
    .of_wp(of_wp), .of_rp(of_rp));

`ifdef FORMAL
  logic f_past_valid = 1'b0;
  always_ff @(posedge clk) f_past_valid <= 1'b1;

  always @(*) if (!f_past_valid) assume (rst);

  always @(posedge clk) begin
    if (f_past_valid) begin
      // (2a) AXI4-Stream: a stalled beat is held, payload stable, until accepted
      //      (a synchronous reset in the previous cycle legitimately drops it)
      if (!$past(rst) && $past(out_v) && !$past(out_ready)) begin
        assert (out_v);
        assert (out_data == $past(out_data));
        assert (out_last == $past(out_last));
        assert (out_user == $past(out_user));
      end
      // (2b) reset behaviour: the cycle after rst everything is idle and empty
      if ($past(rst)) begin
        assert (!out_v);
        assert (count == '0);
        assert (q_empty);
        assert (eng_start == '0);
        assert (eng_kill == '0);
        assert (!frame_done);
        assert (st_passed == 32'd0 && st_killed == 32'd0 && st_skipped == 32'd0);
        assert (st_exit == '0);
      end
    end
  end

  always @(*) begin
    if (f_past_valid && !rst) begin
      // (2c) record format: TLAST is set exactly on trailer records (bit 31)
      if (out_v) assert (out_last == out_data[31]);
      // (2d) output FIFO occupancy never exceeds its depth (no overwrite of a held beat)
      assert ((of_wp - of_rp) <= 5'd16);
`ifdef SANITY
      // deliberately false: the FIFO can fill up -> must FAIL
      assert ((of_wp - of_rp) <= 5'd15);
`endif
    end
  end

  // covers
  logic f_stalled;
  always_ff @(posedge clk) f_stalled <= !rst && out_v && !out_ready;
  // `FCOVER(k, cond)`: cover() normally; with -D REACH=k it becomes assert(!cond) so an
  // ABC bmc3 counterexample witnesses reachability (see engine_idx_harness.sv)
`ifdef REACH
`define FCOVER(k, c) always @(*) if (f_past_valid && !rst && (`REACH == k)) assert (!(c));
`else
`define FCOVER(k, c) always @(*) if (f_past_valid && !rst) cover (c);
`endif
  `FCOVER(1, out_v && !out_ready)                               // output stall
  `FCOVER(2, f_stalled && out_v && out_ready)                   // stalled beat then accepted
  `FCOVER(3, out_v && out_ready && !out_last)                   // window record transferred
  `FCOVER(4, out_v && out_ready && out_last && out_user)        // trailer of an empty frame
  `FCOVER(5, (of_wp - of_rp) == 5'd16)                          // output FIFO full
`undef FCOVER
`endif
endmodule
