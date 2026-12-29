// dec_huff_cmp: the combinational lookup of one table: all 16 code lengths compared in parallel
// (prefix <= maxcode[L] and length L has codes), shortest match wins, HUFFVAL index
// = prefix + (valptr - mincode)[L] (mod 256). Proof B in formal/fv_huff_cmp.sv.
module dec_huff_cmp (
  input  logic [255:0] t_maxc,      // 16 x 16: largest code of length L at [16*(L-1)]
  input  logic [15:0]  t_maxv,      // length L has codes
  input  logic [127:0] t_voff,      // 16 x 8: valptr - mincode (mod 256)
  input  logic [15:0]  w16,
  output logic [4:0]   len,
  output logic         found,
  output logic [7:0]   vidx
);
  logic [16:1] hit;
  logic [7:0]  vl [1:16];
  always_comb begin
    for (int L = 1; L <= 16; L++) begin
      hit[L] = t_maxv[L - 1] && ({16'd0, w16} >> (16 - L)) <= {16'd0, t_maxc[16*(L - 1) +: 16]};
      vl[L]  = 8'(({16'd0, w16} >> (16 - L)) + {24'd0, t_voff[8*(L - 1) +: 8]});
    end
  end
  // shortest matching length as a one-hot vector, then AND-OR trees (a "for L = 16 downto 1
  // if (hit[L])" loop synthesises to a 16-deep serial mux chain)
  logic [16:1] first;
  always_comb begin
    for (int L = 1; L <= 16; L++) begin
      first[L] = hit[L];
      for (int j = 1; j < L; j++) if (hit[j]) first[L] = 1'b0;
    end
    len   = 5'd0;
    vidx  = 8'd0;
    found = |hit;
    for (int L = 1; L <= 16; L++) begin
      len  = len  | (first[L] ? 5'(L) : 5'd0);
      vidx = vidx | (first[L] ? vl[L] : 8'd0);
    end
  end
endmodule
