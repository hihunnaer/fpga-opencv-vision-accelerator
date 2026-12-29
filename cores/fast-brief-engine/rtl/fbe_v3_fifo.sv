// fbe_v3_fifo -- copy of fbe_fifo (v1, unchanged) for fbe_top_v3's match FIFO, with ONE difference:
// the block RAM is read EVERY clock at the registered read pointer (no read enable), so the
// prefetch decision (ram_re: occupancy counters, pop) only advances rptr and never drives the
// DP16KD clock enables (critical path of the fbe_top_v3 -6 P&R: ram_cnt -> ram_re -> BRAM CE /
// counters, 13.9 ns of routing). ram_q holds mem[rptr] of the previous edge; it is consumed (q_vld)
// in the clock after the edge that advanced rptr, before it is overwritten. Entries are read only
// when ram_cnt != 0, i.e. at least one clock after their write (no read-during-write case).
//
// (original fbe_fifo description:)
// fbe_fifo -- generic synchronous first-word-fall-through FIFO.
//
// Storage: simple dual-port RAM (1 write port, 1 registered read port) so that
// ECP5 infers DP16KD block RAM.  A 2-entry prefetch buffer behind the RAM read
// register gives FWFT semantics with full throughput (one pop per cycle).
//
//   * rd_valid / rd_data : head entry (registered), pop with rd_en
//   * count              : logical occupancy (pushes - pops), registered
//   * full               : count == DEPTH
//   * almost_full        : REGISTERED: 1 iff count >= DEPTH - AF_MARGIN in the previous
//                          cycle (lags count by one cycle; callers writing at most once
//                          per cycle with W cycles of request->write delay need
//                          AF_MARGIN >= W + 1)
//   * flush              : synchronous clear (contents discarded)
// Pushing while full or popping while empty is a caller bug (asserted in sim).
// Write -> rd_valid latency is 3 cycles.
`default_nettype none

module fbe_v3_fifo #(
  parameter WIDTH     = 32,
  parameter DEPTH     = 1024,
  parameter AF_MARGIN = 4,
  parameter CW        = $clog2(DEPTH + 1),   // count width
  parameter AW        = (DEPTH > 1) ? $clog2(DEPTH) : 1
) (
  input  wire             clk,
  input  wire             rst_n,
  input  wire             flush,
  input  wire             wr_en,
  input  wire [WIDTH-1:0] wr_data,
  input  wire             rd_en,
  output wire [WIDTH-1:0] rd_data,
  output wire             rd_valid,
  output reg  [CW-1:0]    count,
  output wire             full,
  output reg              almost_full
);

  // ---------------------------------------------------------------- RAM
  reg [WIDTH-1:0] mem [0:DEPTH-1];
  reg [WIDTH-1:0] ram_q;
  reg [AW-1:0]    wptr, rptr;
  reg [CW-1:0]    ram_cnt;          // entries in RAM not yet read out
  reg             q_vld;            // ram_q holds data read last cycle
  reg [1:0]       buf_cnt;          // prefetch buffer occupancy (0..2)
  reg [WIDTH-1:0] b0, b1;           // b0 = head

  wire pop = rd_en && (buf_cnt != 2'd0);
  // occupancy of the prefetch buffer after this cycle (q_vld lands now)
  wire [1:0] buf_after = buf_cnt - {1'b0, pop} + {1'b0, q_vld};
  wire ram_re = (ram_cnt != {CW{1'b0}}) && (buf_after != 2'd2);

  always @(posedge clk) begin
    if (wr_en)
      mem[wptr] <= wr_data;
  end

  always @(posedge clk) begin
    ram_q <= mem[rptr];
  end

  always @(posedge clk) begin
    if (!rst_n || flush) begin
      wptr    <= {AW{1'b0}};
      rptr    <= {AW{1'b0}};
      ram_cnt <= {CW{1'b0}};
      q_vld   <= 1'b0;
      buf_cnt <= 2'd0;
      count   <= {CW{1'b0}};
      almost_full <= 1'b0;
    end else begin
      almost_full <= (count >= (DEPTH - AF_MARGIN));
      if (wr_en)
        wptr <= ({{(32-AW){1'b0}}, wptr} == DEPTH - 1) ? {AW{1'b0}} : wptr + 1'b1;
      if (ram_re)
        rptr <= ({{(32-AW){1'b0}}, rptr} == DEPTH - 1) ? {AW{1'b0}} : rptr + 1'b1;
      ram_cnt <= ram_cnt + {{(CW-1){1'b0}}, wr_en} - {{(CW-1){1'b0}}, ram_re};
      q_vld   <= ram_re;
      buf_cnt <= buf_after;
      count   <= count + {{(CW-1){1'b0}}, wr_en} - {{(CW-1){1'b0}}, pop};
    end
  end

  // prefetch buffer data (no reset needed: qualified by buf_cnt)
  always @(posedge clk) begin
    if (pop) begin
      // shift out head; b1 (if any) moves to b0; q lands behind
      // (buf_cnt == 2 implies !q_vld: a read is only issued when buf_after <= 1)
      if (buf_cnt == 2'd2) begin
        b0 <= b1;
      end else if (q_vld) begin
        b0 <= ram_q;
      end
    end else if (q_vld) begin
      if (buf_cnt == 2'd0) b0 <= ram_q;
      else                 b1 <= ram_q;
    end
  end

  assign rd_data     = b0;
  assign rd_valid    = (buf_cnt != 2'd0);
  assign full        = (count == DEPTH);

`ifndef SYNTHESIS
  always @(posedge clk) begin
    if (rst_n && !flush) begin
      assert (!(wr_en && full)) else $error("fbe_v3_fifo: push while full");
      assert (!(rd_en && !rd_valid)) else $error("fbe_v3_fifo: pop while empty");
      assert (!(q_vld && buf_cnt == 2'd2)) else $error("fbe_v3_fifo: prefetch overflow");
    end
  end
`endif

endmodule

`default_nettype wire
