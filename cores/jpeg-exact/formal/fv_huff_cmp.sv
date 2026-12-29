// Proof B (combinational): dec_huff_cmp on the formula tables == an Annex C decoder.
// Default reference (any NS, up to 256): per length, the codes of length L are the consecutive
// range first(L) .. first(L) + BITS[L] - 1, first(L) = code_end[L-1] << 1, with HUFFVAL indices
// cum[L-1] ..; the window matches at L iff its L-bit prefix is in that range.
// PERSYM = 1 adds the per-symbol reference below (NS instances; for small NS only).
// Reference: symbol i has length L_i = 1 + #{L : cum[L] <= i} and code first(L_i) + i - cum[L_i - 1]
// (Annex C.2 HUFFSIZE / HUFFCODE); the window decodes to symbol i iff its first L_i bits equal
// that code. Properties: found == some symbol matches (exactly one may), same length and index.
module fv_huff_cmp #(parameter int NS = 256, parameter int BW = 8, parameter bit PERSYM = 0) (input logic clk);
  // BITS[L] as BW free bits each (BW = 8: any byte; BW = 4 is lossless when NS <= 15, since
  // then every BITS[L] <= 15, and shrinks the solver's search space)
  (* anyconst *) logic [16*BW-1:0] bnar;
  logic [127:0] bflat;
  genvar gk;
  generate for (gk = 0; gk < 16; gk++) begin : g_bn
    assign bflat[8*gk +: 8] = 8'(bnar[BW*gk +: BW]);
  end endgenerate
  (* anyconst *) logic [15:0]  win;
`include "fv_huff_spec.svh"
  always_comb assume (contract_ok);
  logic [4:0] len;
  logic       found;
  logic [7:0] vidx;
  dec_huff_cmp dut (.t_maxc(f_maxc), .t_maxv(f_maxv), .t_voff(f_voff), .w16(win),
                    .len(len), .found(found), .vidx(vidx));
  // ---- per-length reference ----
  logic [16:1] ml;
  logic [17:0] pre [1:16];
  always_comb begin
    for (int L = 1; L <= 16; L++) begin
      pre[L] = {2'b0, win} >> (16 - L);
      ml[L]  = (b[L] != 8'd0) && (pre[L] >= (code_end[L-1] << 1)) && (pre[L] < code_end[L]);
    end
  end
  logic        q_found;
  logic [4:0]  q_len;
  logic [17:0] q_idx;
  always_comb begin
    q_found = |ml;
    q_len   = 5'd0;
    q_idx   = 18'd0;
    for (int L = 1; L <= 16; L++)
      if (ml[L]) begin q_len = 5'(L); q_idx = {5'd0, cum[L-1]} + pre[L] - (code_end[L-1] << 1); end
  end
  always_comb begin
    assert ($onehot0(ml));                // prefix-free: at most one length matches
    assert (found == q_found);
    if (q_found) begin
      assert (len == q_len);
      assert (q_idx < 18'd256);
      assert (vidx == q_idx[7:0]);
    end
  end
  generate if (PERSYM) begin : g_persym
  logic [NS-1:0] m;
  logic [4:0]    sl [0:NS-1];
  genvar gs;
  for (gs = 0; gs < NS; gs++) begin : g_sym
    logic [4:0]  L;
    logic [17:0] c;
    always_comb begin
      L = 5'd1;
      for (int j = 1; j <= 16; j++) if (cum[j] <= 13'(gs)) L = L + 5'd1;
      c = 18'd0;
      for (int j = 1; j <= 16; j++)
        if (5'(j) == L) c = (code_end[j-1] << 1) + 18'(13'(gs) - cum[j-1]);
    end
    assign sl[gs] = L;
    assign m[gs]  = (13'(gs) < cum[16]) && (L <= 5'd16) && (({2'b0, win} >> (5'd16 - L)) == c);
  end
  logic        r_found;
  logic [4:0]  r_len;
  logic [12:0] r_idx;
  always_comb begin
    r_found = |m;
    r_len   = 5'd0;
    r_idx   = 13'd0;
    for (int i = 0; i < NS; i++) if (m[i]) begin r_len = sl[i]; r_idx = 13'(i); end
  end
  always_comb begin
    assert ($onehot0(m));
    assert (found == r_found);
    if (r_found) begin
      assert (len == r_len);
      assert (vidx == r_idx[7:0]);
    end
  end
  end endgenerate
endmodule
