// fbe_orb_steer -- steered BRIEF-256 extraction of fbe_orb_desc (pass 2).
//
// Patch store: 31 smoothed columns x 31 bytes (written by fbe_orb_colproc; column = dx+15,
// byte = dy+15).  1 write port, 1 registered read port; small enough for LUT RAM.
//
// Schedule ROM (rtl/orb_steer_rom.svh, from scripts/gen_steer_rom.py): for half-bin hb = bin[3:0],
// ORB_BIN_NSTEP[hb] steps from ORB_BIN_START[hb].  Step = {col, K lanes x {row, idx}}.  For bins
// 16..31 (bin[4] = 1) the column and row are mirrored (30 - col, 30 - row): steered_tables()[b+16]
// == -steered_tables()[b].  Each step reads one patch column; every active lane j picks byte `row`
// of it and loads register-file slot j*PPL + idx (each slot has exactly one source lane, so the
// write side is a load enable only).  The 256 comparators are fixed wiring:
//   desc[k] = rf[slot(p_k)] < rf[slot(q_k)]   (combinational from the register file)
//
// Pipeline per step: ROM read (registered) -> decode (registered) -> patch read (registered) ->
// lane byte mux (registered, v2 timing stage) -> slot load.  start -> done = NSTEP + 5 cycles
// (NSTEP <= ORB_MAX_STEP).  desc is valid from done until the next start.
`default_nettype none
module fbe_orb_steer (
  input  wire         clk,
  input  wire         rst_n,
  input  wire         clr,
  input  wire         start,
  input  wire [4:0]   bin,
  input  wire         pwe,
  input  wire [4:0]   pwa,
  input  wire [247:0] pwd,
  output reg          done,
  output wire [255:0] desc
);
  /* verilator lint_off UNUSEDPARAM */
`include "orb_steer_rom.svh"
  /* verilator lint_on UNUSEDPARAM */
  localparam integer K   = ORB_K;
  localparam integer PPL = ORB_PPL;
  localparam integer NS  = K * PPL;
  localparam integer RW  = ORB_ROM_W;
  localparam integer SW  = ORB_SW;

  wire clr_any = !rst_n || clr;

  // ------------------------------------------------------------ patch store
  (* ram_style = "distributed" *)
  reg [247:0] pmem [0:31];
  always @(posedge clk) begin
    if (pwe) pmem[pwa] <= pwd;
  end

  // ------------------------------------------------------------ schedule ROM
  reg [RW-1:0] rom [0:ORB_ROM_DEPTH-1];
  integer i;
  initial begin
    for (i = 0; i < ORB_ROM_DEPTH; i = i + 1)
      rom[i] = ORB_ROM[i*RW +: RW];
  end

  // ------------------------------------------------------------ sequencer
  // per-half-bin start / step count as small constant tables (no index multiplier)
  wire [9:0] bstart [0:15];
  wire [6:0] bnstep [0:15];
  genvar gb;
  generate
    for (gb = 0; gb < 16; gb = gb + 1) begin : g_btab
      assign bstart[gb] = ORB_BIN_START[10*gb +: 10];
      assign bnstep[gb] = ORB_BIN_NSTEP[7*gb +: 7];
    end
  endgenerate
  reg        run, flip;
  reg [9:0]  ra;
  reg [6:0]  left;          // steps still to issue - 1
  reg [RW-1:0] rq;          // ROM output (registered)
  reg        vq, lq;        // rq valid / last step
  always @(posedge clk) begin
    if (clr_any) begin
      run <= 1'b0;
      vq  <= 1'b0;
      lq  <= 1'b0;
    end else begin
      vq <= run;
      lq <= run && (left == 7'd0);
      if (start) begin
        run  <= 1'b1;
        flip <= bin[4];
        ra   <= bstart[bin[3:0]];
        left <= bnstep[bin[3:0]] - 7'd1;
      end else if (run) begin
        ra   <= ra + 10'd1;
        left <= left - 7'd1;
        if (left == 7'd0) run <= 1'b0;
      end
    end
  end
  always @(posedge clk) begin
    if (run) rq <= rom[ra];
  end

  // stage R: decode the ROM word (mirrored for bins >= 16) into registers
  wire [4:0] col = rq[4:0];
  reg  [4:0]     pcol;
  reg            vr, lr;
  reg  [K-1:0]   r_act;
  reg  [5*K-1:0] r_row, r_idx;
  integer j;
  always @(posedge clk) begin
    if (clr_any) begin
      vr <= 1'b0;
      lr <= 1'b0;
    end else begin
      vr <= vq;
      lr <= vq && lq;
    end
    if (vq) begin
      pcol <= flip ? 5'd30 - col : col;
      for (j = 0; j < K; j = j + 1) begin
        r_act[j]        <= (rq[5 + 10*j + 5 +: 5] != 5'd31);
        r_row[5*j +: 5] <= flip ? 5'd30 - rq[5 + 10*j + 5 +: 5] : rq[5 + 10*j + 5 +: 5];
        r_idx[5*j +: 5] <= rq[5 + 10*j +: 5];
      end
    end
  end

  // stage P: patch column read (registered) + lane fields
  reg  [247:0]   pq;
  reg            vp, lp;
  reg  [K-1:0]   l_act;
  reg  [5*K-1:0] l_row, l_idx;
  always @(posedge clk) begin
    if (clr_any) begin
      vp   <= 1'b0;
      lp   <= 1'b0;
    end else begin
      vp   <= vr;
      lp   <= vr && lr;
    end
    if (vr) begin
      pq    <= pmem[pcol];
      l_act <= r_act;
      l_row <= r_row;
      l_idx <= r_idx;
    end
  end

  // stage S: lane byte select (registered) + lane fields
  reg            vs, ls;
  reg  [K-1:0]   s_act;
  reg  [5*K-1:0] s_idx;
  reg  [8*K-1:0] s_byte;
  integer js;
  always @(posedge clk) begin
    if (clr_any) begin
      vs   <= 1'b0;
      ls   <= 1'b0;
      done <= 1'b0;
    end else begin
      vs   <= vp;
      ls   <= vp && lp;
      done <= vs && ls;
    end
    if (vp) begin
      s_act <= l_act;
      s_idx <= l_idx;
      for (js = 0; js < K; js = js + 1)
        s_byte[8*js +: 8] <= pq[{l_row[5*js +: 5], 3'd0} +: 8];
    end
  end

  // ------------------------------------------------------------ lanes + register file
  wire [NS*8-1:0] rf;
  genvar gj, gl;
  generate
    for (gj = 0; gj < K; gj = gj + 1) begin : g_lane
      wire [7:0] lbyte = s_byte[8*gj +: 8];
      for (gl = 0; gl < PPL; gl = gl + 1) begin : g_slot
        if (ORB_SLOT_USED[gj*PPL + gl]) begin : g_used
          reg [7:0] r;
          always @(posedge clk) begin
            if (vs && s_act[gj] && (s_idx[5*gj +: 5] == gl)) r <= lbyte;
          end
          assign rf[(gj*PPL + gl)*8 +: 8] = r;
        end else begin : g_unused
          assign rf[(gj*PPL + gl)*8 +: 8] = 8'd0;
        end
      end
    end
  endgenerate

  // ------------------------------------------------------------ 256 comparators
  genvar gk;
  generate
    for (gk = 0; gk < 256; gk = gk + 1) begin : g_cmp
      localparam [2*SW-1:0] E  = ORB_PAIR_SLOT[2*SW*gk +: 2*SW];
      localparam integer    SA = {{(32-SW){1'b0}}, E[SW-1:0]};
      localparam integer    SB = {{(32-SW){1'b0}}, E[2*SW-1:SW]};
      // a < b as the borrow of a - b (maps to one carry chain, no extra LUTs)
      /* verilator lint_off UNUSEDSIGNAL */
      wire [8:0] d = {1'b0, rf[SA*8 +: 8]} - {1'b0, rf[SB*8 +: 8]};
      /* verilator lint_on UNUSEDSIGNAL */
      assign desc[gk] = d[8];
    end
  endgenerate

  /* verilator lint_off UNUSEDSIGNAL */
  wire unused_ok = &{1'b0, rf};
  /* verilator lint_on UNUSEDSIGNAL */
endmodule
`default_nettype wire
