// bfm_bq -- G3 lemma: the crossCheck reverse-table update rule of rtl/fbe_bfm.sv keeps, for one train
// index j, bq[j] = the lexicographically smallest (d(i,j), i) over all queries i seen so far, i.e.
// b(j) = argmin_i d(i,j) with ties -> smallest i. Unbounded (abc pdr), any distance sequence.
//
// bfm_bq_we.vh is extracted VERBATIM from rtl/fbe_bfm.sv by formal/run_formal_bfm.sh (the `old_d` and
// `bq_we` lines of the g_lane generate block); this harness provides the names they use for lane l = 0
// with the RTL's widths. The model of one bq row: every query of a crossCheck set visits every j < M
// (bq_wv = 1), queries arrive in increasing i = 0, 1, 2, ... (bq_first = (i == 0)), the row is read
// before and written with {d, i} after the compare (RAM timing / RMW spacing: end-to-end proof
// bfm_cross_miter). The initial row content is arbitrary (no clearing).
// Spec (for an arbitrary watched query w with distance dw): once w has been processed,
//   bq.d <= dw,  bq.d == dw -> bq.i <= w,  bq.i == w -> bq.d == dw;  and bq.i < number of queries seen.
// Over all w this is exactly bq = lexmin{(d_i, i)}.
`default_nettype none

module bfm_bq (
  input wire       clk,
  input wire [8:0] d_in                     // d(i, j) of the current query i
);
  localparam BQW = 19, IW = 10;
  localparam l = 0;

  reg            init = 1'b1;
  reg  [IW:0]    qi;                        // current query index (11 bit: no wrap below 1024)
  reg  [BQW-1:0] ent;                       // the bq row (arbitrary initial content)

  wire [BQW-1:0] bq_old   = ent;
  wire [8:0]     bq_d     = d_in;
  wire [0:0]     bq_wv    = 1'b1;
  wire           bq_first = (qi == 0);
`include "bfm_bq_we.vh"

  (* anyconst *) reg [IW-1:0] w;
  reg            seen;
  reg  [8:0]     dw;

  always @(posedge clk) begin
    init <= 1'b0;
    qi   <= qi + 1'b1;
    if (bq_we) ent <= {bq_d, qi[IW-1:0]};
    if (qi == {1'b0, w}) begin
      seen <= 1'b1;
      dw   <= d_in;
    end
    if (init) begin
      qi   <= 0;
      seen <= 1'b0;
    end
  end

  always @* begin
    assume (d_in <= 9'd256);
    if (!init) begin
      assume (qi <= 11'd1024);              // MAX_Q <= 1024: i in 0..1023 processed
      if (seen) begin
        assert (ent[BQW-1:IW] <= dw);
        if (ent[BQW-1:IW] == dw) assert (ent[IW-1:0] <= w);
        if (ent[IW-1:0] == w)    assert (ent[BQW-1:IW] == dw);
      end
      if (qi != 0) assert ({1'b0, ent[IW-1:0]} < qi);
      // helper invariants (make the property inductive for pdr)
      assert (seen == ({1'b0, w} < qi));
      if (seen) assert (dw <= 9'd256);
      if (qi != 0) assert (ent[BQW-1:IW] <= 9'd256);
    end
  end
endmodule

`default_nettype wire
