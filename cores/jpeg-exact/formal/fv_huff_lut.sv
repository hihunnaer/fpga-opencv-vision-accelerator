// Formal harness: dec_huff_lut (table builder + 16-length parallel lookup) == a per-symbol
// Huffman decoder, for every BITS the parser accepts and every 16-bit window.
//   * BITS[1..16] and the window are free constants (anyconst); assumed: sum <= 256 and no
//     over-full code space (dec_parser rejects those, B30), exactly the decoder's contract.
//   * the harness writes BITS through the real port (16 clocks), pulses h_build, waits for the
//     builder, then compares with the reference:
//       reference = T.81 Annex C.2: assign codes symbol by symbol (HUFFSIZE / HUFFCODE), then
//       the window decodes to symbol i if its first size(i) bits equal code(i).
//   * properties: found == (some symbol matches); if found: length and HUFFVAL index equal.
`ifdef SIM
module fv_huff_lut #(parameter int NS = 32) (input logic clk, input logic [127:0] bflat,
                                             input logic [15:0] win, input logic [1:0] tsel);
`else
module fv_huff_lut #(parameter int NS = 32) (input logic clk);
  (* anyconst *) logic [127:0] bflat;   // BITS[1..16]
  (* anyconst *) logic [15:0] win;
  (* anyconst *) logic [1:0]  tsel;
`endif
  logic [7:0] b [1:16];
  genvar gi;
  generate for (gi = 1; gi <= 16; gi++) begin : g_b
    assign b[gi] = bflat[8*(gi-1) +: 8];
  end endgenerate

  // ---- contract (what the parser lets through) ----
  logic [12:0] cum [0:16];          // symbols with length <= L (13 bits: 16 x 255 must not wrap)
  logic [17:0] code_end [0:16];     // next free code after length L (before the << 1)
  always_comb begin
    cum[0] = 13'd0;
    code_end[0] = 18'd0;
    for (int L = 1; L <= 16; L++) begin
      cum[L] = cum[L-1] + {5'b0, b[L]};
      code_end[L] = ((code_end[L-1] << 1) + {10'd0, b[L]});
    end
  end
  logic contract_ok;
  always_comb begin
    contract_ok = (cum[16] <= 13'd256) && (cum[16] <= 13'(NS));
    for (int L = 1; L <= 16; L++)
      if (code_end[L] >= (18'd1 << L)) contract_ok = 1'b0;     // over-full at length L
  end
  always_comb assume (contract_ok);

  // ---- drive the DUT ----
  logic [5:0] cyc = 6'd0;
  always_ff @(posedge clk) if (cyc != 6'd63) cyc <= cyc + 6'd1;
  logic       rst, hb_we, h_build, busy, found;
  logic [3:0] hb_idx;
  logic [7:0] hb_data;
  logic [4:0] len;
  logic [7:0] vidx;
  logic [1:0] hsel_q;
  assign rst     = (cyc == 6'd0);
  assign hb_we   = (cyc >= 6'd1) && (cyc <= 6'd16);
  assign hb_idx  = 4'(cyc - 6'd1);
  assign hb_data = bflat[8*hb_idx +: 8];             // BITS[cyc] while cyc = 1..16
  assign h_build = (cyc == 6'd17);
  dec_huff_lut dut (.clk(clk), .rst(rst), .hb_we(hb_we), .hb_sel(tsel), .hb_idx(hb_idx), .hb_data(hb_data),
                    .h_build(h_build), .hsel_q(hsel_q), .building(busy),
                    .sel(tsel), .w16(win), .len(len), .found(found), .vidx(vidx));

  // ---- reference: per-symbol codes (Annex C.2: HUFFSIZE / HUFFCODE), then a prefix match ----
  // symbol i has length L_i = 1 + #{L : cum[L] <= i} and code first(L_i) + (i - cum[L_i - 1]),
  // first(L) = code_end[L-1] << 1; it matches when the first L_i window bits equal its code.
  logic [NS-1:0] m;
  logic [4:0]    sl [0:NS-1];
  genvar gs;
  generate for (gs = 0; gs < NS; gs++) begin : g_sym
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
  end endgenerate
  logic        r_found;
  logic [4:0]  r_len;
  logic [12:0] r_idx;
  always_comb begin
    r_found = |m;
    r_len   = 5'd0;
    r_idx   = 13'd0;
    for (int i = 0; i < NS; i++) if (m[i]) begin r_len = sl[i]; r_idx = 13'(i); end
  end
  // a prefix-free code: at most one symbol matches
  always_comb if (cyc >= 6'd40) assert ($onehot0(m));

  // ---- properties (once the builder is done) ----
  always_comb begin
    if (cyc >= 6'd40) begin
      assert (!busy);
      assert (found == r_found);
      if (r_found) begin
        assert (len == r_len);
        assert (vidx == r_idx[7:0]);
      end
    end
  end
endmodule
