// fbe_v3_adapter -- v2 record stream -> fbe_bfm train + query streams (docs/spec_v3.md section 2).
//
// Input: every beat of the fbe_top_v2 output stream, in order (in_push = the beat is taken by the
// fbe_top_v3 output fork; in_ready = room in the descriptor FIFO). Beat parsing:
//   header [63:60] = 2: the next 4 beats are its descriptor words; they are kept iff header[59]
//   (valid) = 1, i.e. valid records only, in stream order (that order defines the query / train
//   indices of the frame; levels are interleaved as the v2 stream delivers them);
//   footer [63:60] = F / E: the frame is aborted if any of its footers is E; the footer with TLAST
//   (last level) ends the frame -> an END marker is queued.
// Descriptor FIFO entry: {end, aborted, word}. 16 entries (distributed RAM).
//
// Lockstep driver (sequence mode, fbe_bfm cfg_auto_swap = 1): every FIFO entry is presented to BOTH
// fbe_bfm inputs and is popped only when both accept it in the same clock:
//   t_valid = go & q_ready, q_valid = go & t_ready     (go = entry and frame config available)
// A descriptor word is beat w of descriptor (word w = descriptor bits [64w+63:64w], as v2); the END
// marker is a terminator beat (tlast = 1 on word position 0, data 0). So frame k is the query set
// matched against the read bank (= frame k-1's valid descriptors) and, at the same time, the train
// set loaded into the write bank (used by frame k+1). Both ports accept every beat in the same clock,
// so the first query beat of set k is accepted no later than the train tlast of set k (fbe_bfm's
// sequence rule; a one-beat set is accepted on both ports at once).
// After reset both banks are empty, so frame 0 is matched against an empty train set (footer only).
//
// Train-only terminator injection (empty train set + bank swap, query port idle), before the next
// lockstep beat:
//   * RESTART of the frame config (cq_restart) at the start of that frame: the frame is matched
//     against an empty set;
//   * ABORT_FLUSH of the aborted frame's config after its END: the next frame is matched against an
//     empty set instead of the aborted frame's valid prefix.
// The injected beat waits (train tready = 0) until the swap requested by the previous train tlast has
// executed, i.e. until the previous query set has finished.
//
// Frame config (cq_*, head of the per-frame config FIFO of fbe_top_v3, one entry per SOF accepted on
// s_axis): popped when the frame's END marker is accepted. fbe_bfm samples cfg_mode / ratio at the
// first query beat of the set, which is a beat of this frame.
`default_nettype none

module fbe_v3_adapter (
  input  wire        clk,
  input  wire        rst_n,
  // v2 stream (fork)
  input  wire        in_push,
  input  wire [63:0] in_data,
  input  wire        in_last,
  output wire        in_ready,
  // frame config
  input  wire        cq_valid,
  input  wire        cq_restart,
  input  wire        cq_abort_flush,
  output wire        cq_pop,
  // fbe_bfm inputs
  output wire [63:0] t_data,
  output wire        t_valid,
  output wire        t_last,
  input  wire        t_ready,
  output wire [63:0] q_data,
  output wire        q_valid,
  output wire        q_last,
  input  wire        q_ready
);
  // ------------------------------------------------------------ parser
  reg  [2:0] p;          // 0 = expecting a header or footer, 1..4 = descriptor word p-1
  reg        rv;         // current record valid
  reg        ab;         // an E footer was seen in this frame
  wire [3:0] tag    = in_data[63:60];
  wire       is_hdr = (p == 3'd0) && (tag == 4'h2);
  wire       is_ftr = (p == 3'd0) && (tag != 4'h2);
  wire       ftr_e  = is_ftr && (tag == 4'hE);
  wire       push_w = in_push && (p != 3'd0) && rv;
  wire       push_e = in_push && is_ftr && in_last;
  wire       f_wr   = push_w || push_e;
  wire [65:0] f_din = {push_e, ab | ftr_e, push_e ? 64'd0 : in_data};

  always @(posedge clk) begin
    if (!rst_n) begin
      p <= 3'd0; rv <= 1'b0; ab <= 1'b0;
    end else if (in_push) begin
      if (is_hdr) begin
        p  <= 3'd1;
        rv <= in_data[59];
      end else if (is_ftr) begin
        ab <= in_last ? 1'b0 : (ab | ftr_e);
      end else begin
        p <= (p == 3'd4) ? 3'd0 : p + 3'd1;
      end
    end
  end

  // ------------------------------------------------------------ descriptor FIFO
  wire [65:0] h;
  wire        hv, f_af, h_pop;
  /* verilator lint_off PINCONNECTEMPTY */
  fbe_fifo #(.WIDTH(66), .DEPTH(16), .AF_MARGIN(2)) u_df (
    .clk(clk), .rst_n(rst_n), .flush(1'b0),
    .wr_en(f_wr), .wr_data(f_din), .rd_en(h_pop), .rd_data(h), .rd_valid(hv),
    .count(), .full(), .almost_full(f_af)
  );
  /* verilator lint_on PINCONNECTEMPTY */
  assign in_ready = !f_af;

  // ------------------------------------------------------------ lockstep driver
  reg  inj_pend;         // ABORT_FLUSH injection pending
  reg  fstart;           // no beat of the current frame accepted yet
  reg  rs_done;          // RESTART injection of the current frame done
  wire need_inj = inj_pend || (fstart && cq_valid && cq_restart && !rs_done);
  wire go       = hv && cq_valid && !need_inj;
  wire h_end    = h[65];

  assign t_valid = need_inj || (go && q_ready);
  assign t_last  = need_inj || h_end;
  assign t_data  = need_inj ? 64'd0 : h[63:0];
  assign q_valid = go && t_ready;
  assign q_last  = h_end;
  assign q_data  = h[63:0];
  assign h_pop   = go && t_ready && q_ready;
  assign cq_pop  = h_pop && h_end;
  wire   inj_acc = need_inj && t_ready;

  always @(posedge clk) begin
    if (!rst_n) begin
      inj_pend <= 1'b0;
      fstart   <= 1'b1;
      rs_done  <= 1'b0;
    end else begin
      if (inj_acc) begin
        if (inj_pend) inj_pend <= 1'b0;
        else          rs_done  <= 1'b1;
      end
      if (h_pop) begin
        fstart <= h_end;
        if (h_end) begin
          rs_done  <= 1'b0;
          inj_pend <= h[64] && cq_abort_flush;
        end
      end
    end
  end

`ifndef SYNTHESIS
  always @(posedge clk) begin
    if (rst_n) begin
      assert (!(hv && !cq_valid)) else $error("fbe_v3_adapter: descriptor entry without a frame config");
      assert (!(in_push && p != 3'd0 && in_last)) else $error("fbe_v3_adapter: TLAST inside a record");
      assert (!(in_push && p == 3'd0 && tag != 4'h2 && tag != 4'hF && tag != 4'hE))
        else $error("fbe_v3_adapter: unexpected v2 beat tag");
    end
  end
`endif
endmodule

`default_nettype wire
