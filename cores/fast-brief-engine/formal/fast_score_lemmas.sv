// Helper model for the piecewise equivalence proof (formal only):
// naive linear-chain extrema of 9 pixels (running min / max).
`default_nettype none
module fast_arc_chain (
  input  wire [71:0] p9,
  output reg  [7:0]  lo,
  output reg  [7:0]  hi
);
  integer j;
  always @* begin
    lo = 8'hFF;
    hi = 8'h00;
    for (j = 0; j < 9; j = j + 1) begin
      if (p9[8*j +: 8] < lo) lo = p9[8*j +: 8];
      if (p9[8*j +: 8] > hi) hi = p9[8*j +: 8];
    end
  end
endmodule
`default_nettype wire
