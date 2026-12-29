// fbe_v2_advbuf -- y = go & ok, kept as its own hierarchy level so that Yosys does not merge the
// copies: fbe_top_v2 instantiates one copy per consumer cluster of a level's adv (FAST, orb,
// pyramid, skid), so each high-fanout enable net is driven by a LUT placed near its loads
// instead of one central LUT (timing closure, see docs/design-decisions.md section 11).
`default_nettype none
(* keep_hierarchy *)
module fbe_v2_advbuf (
  input  wire go,
  input  wire ok,
  output wire y
);
  assign y = go & ok;
endmodule
`default_nettype wire
