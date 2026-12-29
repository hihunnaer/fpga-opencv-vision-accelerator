// bfm_merge -- G3 lemma: the top-2 merge t2_merge of rtl/fbe_bfm.sv (used by every node of the lane
// tree and by the running top-2 over the groups of a query) returns the two lexicographically smallest
// (d, j) pairs of its inputs, for ALL 38-bit inputs satisfying the invariants below.
//
// bfm_t2_merge.vh is extracted VERBATIM from rtl/fbe_bfm.sv by formal/run_formal_bfm.sh (the text from
// "function [37:0] t2_merge;" to its "endfunction"), so the proof is about the RTL text itself.
//
// Entry e = {d[8:0], j[9:0]}: real (d <= 256) or empty (d = 511, j = 0, the RTL's SENT / T2_EMPTY).
// A top-2 list {e1, e2}: e1 <lex e2 if both real; e1 empty -> e2 empty (empties last).
// Precondition (holds in the RTL by construction: tree children cover contiguous lane ranges with the
// lower lanes on the `lo` side, leaves j = c*LANES + lane; the running merge has the earlier groups in
// `lo`): every real j of `lo` < every real j of `hi`.
// Claim: t2_merge(lo, hi) = {min, second} of the 4 entries under (d, j) lexicographic order, with
// empties sorting after every real entry -> again a valid top-2 list. Induction over the tree levels
// and the groups then gives: root/acc = the two smallest (d, j) of all j < M (ties -> smallest j).
`default_nettype none

module bfm_merge (
  input wire [37:0] lo,
  input wire [37:0] hi
);
`include "bfm_t2_merge.vh"

  function real_e;                          // entry is a real pair
    input [18:0] e;
    real_e = (e[18:10] <= 9'd256);
  endfunction
  function empty_e;
    input [18:0] e;
    empty_e = (e == {9'd511, 10'd0});
  endfunction
  function list_ok;                         // valid top-2 list
    input [37:0] t;
    list_ok = (real_e(t[37:19]) | empty_e(t[37:19])) & (real_e(t[18:0]) | empty_e(t[18:0]))
            & (empty_e(t[37:19]) ? empty_e(t[18:0]) : (empty_e(t[18:0]) | (t[37:19] < t[18:0])));
  endfunction
  function sep;                             // real a in lo, real b in hi -> j(a) < j(b)
    input [18:0] a;
    input [18:0] b;
    sep = ~real_e(a) | ~real_e(b) | (a[9:0] < b[9:0]);
  endfunction

  // reference: sort the four 19-bit keys {d, j} (empty = {511, 0} > every real key)
  wire [18:0] k0 = lo[37:19], k1 = lo[18:0], k2 = hi[37:19], k3 = hi[18:0];
  reg  [18:0] m1, m2;
  reg  [1:0]  p1;
  integer x;
  reg  [18:0] kx;
  always @* begin
    m1 = k0; p1 = 2'd0;
    for (x = 1; x < 4; x = x + 1) begin
      kx = (x == 1) ? k1 : (x == 2) ? k2 : k3;
      if (kx < m1) begin m1 = kx; p1 = x; end
    end
    m2 = {9'd511, 10'd1};                   // > every key
    for (x = 0; x < 4; x = x + 1) begin
      kx = (x == 0) ? k0 : (x == 1) ? k1 : (x == 2) ? k2 : k3;
      if (x != p1 && kx < m2) m2 = kx;
    end
  end

  wire [37:0] out = t2_merge(lo, hi);
  always @* begin
    assume (list_ok(lo));
    assume (list_ok(hi));
    assume (sep(lo[37:19], hi[37:19]) & sep(lo[37:19], hi[18:0]) & sep(lo[18:0], hi[37:19]) & sep(lo[18:0], hi[18:0]));
    assert (out[37:19] == m1);
    assert (out[18:0]  == m2);
    assert (list_ok(out));
  end
endmodule

`default_nettype wire
