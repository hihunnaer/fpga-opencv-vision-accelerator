// fbe_v2_skidhead -- one copy of the level-0 raster skid head register (the level-0 pin bus
// {pix, py, px}).  fbe_top_v2 instantiates one copy per consumer (FAST, orb, pyramid) with
// keep_hierarchy, so each copy is placed next to its loads (timing closure).  All copies see
// the same inputs and therefore hold the same value; the update is the head logic of the
// 2-entry skid: on a pop (adv) the head becomes the second entry (cnt == 2) or the pushed beat
// (cnt == 1, push in the same cycle); without a pop a push into an empty skid loads the head.
`default_nettype none
module fbe_v2_skidhead (
  input  wire        clk,
  input  wire        pop,       // level-0 adv
  input  wire        push,      // ingress adv
  input  wire [1:0]  cnt,       // skid occupancy (before this cycle)
  input  wire [29:0] din,       // pushed beat {pix, py, px}
  input  wire [29:0] e1,        // second entry
  output reg  [29:0] q
);
  always @(posedge clk) begin
    if (pop) begin
      if (cnt == 2'd2) q <= e1;
      else             q <= din;
    end else if (push && cnt == 2'd0) begin
      q <= din;
    end
  end
endmodule
`default_nettype wire
