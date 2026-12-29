// G5 property 1: haar_engine ROM / stage index safety.
//
// The engine instance is the unmodified rtl/haar_engine.sv.  Yosys 0.33 has no `bind` and
// no hierarchical references, so the .sby script runs `chparam` + `proc` on haar_engine and
// then `expose`s the internal wires listed below as extra output ports; this harness
// connects to them by name.  Nothing in rtl/ is changed.
//
// Environment (all inputs are free every cycle unless stated):
//   * rst is asserted in the first cycle;
//   * max_stages in 1..25 at all times and constant while the engine is busy;
//   * start / kill / band_stall / rom_gnt / start_* / b_data arbitrary;
//   * rom_rvalid is exactly the registered grant: rom_rvalid == $past(rom_req && rom_gnt)
//     (reset to 0, as in haar_rom_arb);
//   * rom_rdata is completely free (any 159-bit word, every cycle).  The proved index
//     properties therefore hold for EVERY ROM content, in particular for the real cascade
//     (the stage counter is bounded by max_stages through stop_iss, not by the position of
//     the `last` flags), so no ROM stand-in / reduced stage table is needed and NSTUMPS
//     keeps its real value 2913.
// SPDX-License-Identifier: MIT
module engine_idx_harness #(
  parameter integer NCOPY   = 2,
  parameter integer BAW     = 14,
  parameter integer TW      = 6,           // haar_engine default (QD = 64)
  parameter integer NSTUMPS = 2913,
  parameter integer NSTAGES = 25           // CASC_NSTAGES
) (
  input  logic                   clk,
  input  logic                   rst,
  input  logic                   start,
  input  logic [TW-1:0]          start_tag,
  input  logic [10:0]            start_x,
  input  logic [15:0]            start_g,
  input  logic [31:0]            start_vnf,
  input  logic                   kill,
  input  logic [4:0]             max_stages,
  input  logic                   rom_gnt,
  input  logic [158:0]           rom_rdata,
  input  logic                   band_stall,
  input  logic [2*NCOPY*18-1:0]  b_data
);
  logic                   busy;
  logic [TW-1:0]          cur_tag;
  logic                   rom_req;
  logic [11:0]            rom_addr;
  logic                   rom_rvalid;
  logic [2*NCOPY*BAW-1:0] b_addr;
  logic rep_s0_v, rep_s0_rej, rep_done_v, rep_pass, stat_stump, stat_issue_stall;
  logic [4:0] rep_exit;
  logic [TW-1:0] rep_tag;

  // exposed internals
  logic [11:0] kf;
  logic [1:0]  fcnt, inflight, drop_cnt;
  logic [2:0]  ju, nunits;
  logic [4:0]  st_iss;
  logic        stop_iss, issue;
  // pipeline (rtl after the timing re-pipeline): p1 pa pb pc p2 p3 q3 p4 pl p5 p6;
  // the stage decision (haar_stage_thr index) is taken from p6_st
  logic        p1_v, pa_v, pb_v, pc_v, p2_v, p3_v, q3_v, p4_v, pl_v, p5_v, p6_v;
  logic [4:0]  p1_st, pa_st, pb_st, pc_st, p2_st, p3_st, q3_st, p4_st, pl_st, p5_st, p6_st;
  logic        any_pv;
  assign any_pv = p1_v | pa_v | pb_v | pc_v | p2_v | p3_v | q3_v | p4_v | pl_v | p5_v | p6_v;

  haar_engine u_eng (
    .clk(clk), .rst(rst),
    .start(start), .start_tag(start_tag), .start_x(start_x), .start_g(start_g),
    .start_vnf(start_vnf), .kill(kill), .max_stages(max_stages),
    .busy(busy), .cur_tag(cur_tag),
    .rom_req(rom_req), .rom_addr(rom_addr), .rom_gnt(rom_gnt), .rom_rvalid(rom_rvalid),
    .rom_rdata(rom_rdata),
    .band_stall(band_stall), .b_addr(b_addr), .b_data(b_data),
    .rep_s0_v(rep_s0_v), .rep_s0_rej(rep_s0_rej), .rep_done_v(rep_done_v), .rep_pass(rep_pass),
    .rep_exit(rep_exit), .rep_tag(rep_tag), .stat_stump(stat_stump),
    .stat_issue_stall(stat_issue_stall),
    // exposed
    .kf(kf), .fcnt(fcnt), .inflight(inflight), .drop_cnt(drop_cnt), .ju(ju), .nunits(nunits),
    .st_iss(st_iss), .stop_iss(stop_iss), .issue(issue),
    .p1_v(p1_v), .pa_v(pa_v), .pb_v(pb_v), .pc_v(pc_v), .p2_v(p2_v), .p3_v(p3_v),
    .q3_v(q3_v), .p4_v(p4_v), .pl_v(pl_v), .p5_v(p5_v), .p6_v(p6_v),
    .p1_st(p1_st), .pa_st(pa_st), .pb_st(pb_st), .pc_st(pc_st), .p2_st(p2_st),
    .p3_st(p3_st), .q3_st(q3_st), .p4_st(p4_st), .pl_st(pl_st), .p5_st(p5_st),
    .p6_st(p6_st));

  // ROM read latency model: rvalid is exactly the registered grant
  always_ff @(posedge clk) begin
    if (rst) rom_rvalid <= 1'b0;
    else     rom_rvalid <= rom_req && rom_gnt;
  end

`ifdef FORMAL
  logic f_past_valid = 1'b0;
  always_ff @(posedge clk) f_past_valid <= 1'b1;

  // ---------------------------------------------------------------- assumptions
  always @(*) begin
    if (!f_past_valid) assume (rst);
    assume (max_stages >= 5'd1 && max_stages <= NSTAGES[4:0]);
  end
  always @(posedge clk) begin
    if (f_past_valid && busy) assume (max_stages == $past(max_stages));
  end

  // ---------------------------------------------------------------- assertions
  always @(*) begin
    if (f_past_valid && !rst) begin
      // (1a) ROM index: every fetch address is a valid stump index
      if (rom_req) assert (rom_addr < NSTUMPS[11:0]);
      assert (kf <= NSTUMPS[11:0]);
      // (1b) stage counter at issue: below max_stages, hence below CASC_NSTAGES
      if (issue) assert (st_iss < max_stages);
      if (issue) assert (st_iss < NSTAGES[4:0]);
      // (1c) pipeline stage fields (p6_st indexes haar_stage_thr) whenever valid
      if (p1_v) assert (p1_st < max_stages);
      if (pa_v) assert (pa_st < max_stages);
      if (pb_v) assert (pb_st < max_stages);
      if (pc_v) assert (pc_st < max_stages);
      if (p2_v) assert (p2_st < max_stages);
      if (p3_v) assert (p3_st < max_stages);
      if (q3_v) assert (q3_st < max_stages);
      if (p4_v) assert (p4_st < max_stages);
      if (pl_v) assert (pl_st < max_stages);
      if (p5_v) assert (p5_st < max_stages);
      if (p6_v) assert (p6_st < max_stages);
      if (p6_v) assert (p6_st < NSTAGES[4:0]);
      // (1d) reported exit stage of a rejected window indexes st_exit[0..24] in haar_wq
      if (rep_done_v && !rep_pass) assert (rep_exit < NSTAGES[4:0]);
      if (rep_done_v) assert (rep_exit <= max_stages);
      // (1e) supporting structural invariants: prefetch FIFO never overflows, unit index
      //      stays inside the stump, pipeline only valid while busy
      assert (fcnt <= 2'd2);
      assert (inflight <= 2'd1);
      assert ({1'b0, fcnt} + {1'b0, inflight} <= 3'd2);
      if (fcnt != 2'd0) assert (ju < nunits);
      if (any_pv) assert (busy);
`ifdef SANITY
      // deliberately too strong (off by one): must FAIL, shows the bound is tight and
      // the environment is not over-constrained
      if (issue) assert (st_iss < max_stages - 5'd1);
`endif
    end
  end

  // ---------------------------------------------------------------- covers
  // `FCOVER(k, cond)`: a cover() normally; with -D REACH=k the k-th one becomes
  // assert(!cond), so an ABC bmc3 counterexample is a witness that cond is reachable
  // (smtbmc + the installed z3 4.8.12 cannot load these models, see run_formal.sh).
`ifdef REACH
`define FCOVER(k, c) always @(*) if (f_past_valid && !rst && (`REACH == k)) assert (!(c));
`else
`define FCOVER(k, c) always @(*) if (f_past_valid && !rst) cover (c);
`endif
  `FCOVER(1, rep_done_v && rep_pass && max_stages == 5'd2)        // window passes 2 stages
  `FCOVER(2, rep_done_v && !rep_pass && rep_exit == 5'd1)         // rejected at stage 1
  `FCOVER(3, kill && busy && inflight != 2'd0)                    // kill with ROM read in flight
  `FCOVER(4, rom_rvalid && drop_cnt != 2'd0)                      // stale ROM word dropped
  `FCOVER(5, issue && st_iss == 5'd3 && max_stages == 5'd4)       // speculative issue of last stage
  `FCOVER(6, busy && stop_iss && p6_v)                            // all issued, pipeline draining
  `FCOVER(7, kill && any_pv)                                      // kill flushes a busy pipeline
`undef FCOVER
`endif
endmodule
