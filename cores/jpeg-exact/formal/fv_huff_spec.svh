// Shared by the two Huffman proofs: free BITS (anyconst), the parser's contract, and the
// canonical tables by formula (T.81 Annex C.2):
//   cum[L]      = number of codes of length <= L
//   code_end[L] = (code_end[L-1] << 1) + BITS[L]   (next free code after length L)
//   maxcode[L]  = code_end[L] - 1, "has codes" = BITS[L] != 0,
//   valptr[L] - mincode[L] = cum[L-1] - (code_end[L-1] << 1)    (mod 256)
  logic [7:0]  b [1:16];
  genvar gi;
  generate for (gi = 1; gi <= 16; gi++) begin : g_b
    assign b[gi] = bflat[8*(gi-1) +: 8];
  end endgenerate
  logic [12:0] cum [0:16];
  logic [17:0] code_end [0:16];
  always_comb begin
    cum[0] = 13'd0;
    code_end[0] = 18'd0;
    for (int L = 1; L <= 16; L++) begin
      cum[L] = cum[L-1] + {5'b0, b[L]};
      code_end[L] = (code_end[L-1] << 1) + {10'd0, b[L]};
    end
  end
  logic contract_ok;
  always_comb begin
    contract_ok = (cum[16] <= 13'd256) && (cum[16] <= 13'(NS));
    for (int L = 1; L <= 16; L++)
      if (code_end[L] >= (18'd1 << L)) contract_ok = 1'b0;
  end
  logic [255:0] f_maxc;
  logic [15:0]  f_maxv;
  logic [127:0] f_voff;
  always_comb begin
    for (int L = 1; L <= 16; L++) begin
      f_maxv[L-1]            = (b[L] != 8'd0);
      f_maxc[16*(L-1) +: 16] = 16'(code_end[L] - 18'd1);
      f_voff[8*(L-1) +: 8]   = 8'(cum[L-1][7:0] - 8'(code_end[L-1] << 1));
    end
  end
