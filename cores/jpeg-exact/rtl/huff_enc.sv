// huff_enc: Huffman lookup. symbol -> {last, len[4:0], bits[26:0]}
// (code followed by the magnitude bits, right-aligned, <= 16 + 11 = 27 bits).
// Three stages: s1 registers the symbol while the code RAM of huff_opt is read (v4.0, used when
// `opt`); s2 registers the code from the Annex K ROM (opt = 0, same codes as v3.1) or that RAM;
// the output stage shifts in the magnitude bits. (ROM/RAM output + mux + shift in one clock
// limited the encoder to ~71 MHz.)
// A symbol without a code in the optimized table (pass 2 met a symbol pass 1 never counted,
// i.e. the two frames differ) raises `miss` and is coded with length 0.
module huff_enc (
  input  logic        clk,
  input  logic        rst,
  input  logic        opt,
  input  logic [22:0] in_data,    // {last, tbl, dc, rs[7:0], mag[11:0]}
  input  logic        in_valid,
  output logic        in_ready,
  output logic [32:0] out_data,   // {last, len[4:0], bits[26:0]}
  output logic        out_valid,
  input  logic        out_ready,
  // huff_opt code RAM (sync read, enable)
  output logic        cd_ren,
  output logic [9:0]  cd_raddr,   // {th, tc, symbol}
  input  logic [20:0] cd_rdata,   // {len[4:0], code[15:0]}
  output logic        miss
);
  `include "gen/huff_rom.svh"
  logic        ce;
  logic        v1, v2, ov;
  logic [22:0] s1, s2;
  logic [20:0] code2;
  assign ce        = !ov || out_ready;
  assign in_ready  = ce;
  assign out_valid = ov;
  assign cd_ren    = ce;
  // table index {th, tc}: tc = 0 for DC; the DC symbol is the size category
  assign cd_raddr  = {in_data[21], !in_data[20], in_data[20] ? {4'd0, in_data[15:12]} : in_data[19:12]};

  logic        last1, tbl1, dc1;
  logic [7:0]  rs1;
  logic [11:0] mag1;
  assign {last1, tbl1, dc1, rs1, mag1} = s1;
  logic [20:0] code;
  assign code = opt ? cd_rdata : (dc1 ? huff_dc(tbl1, rs1[3:0]) : huff_ac(tbl1, rs1));

  logic        last, tbl, dc;
  logic [7:0]  rs;
  logic [11:0] mag;
  assign {last, tbl, dc, rs, mag} = s2;
  logic [3:0]  size;
  assign size = rs[3:0];
  logic [26:0] bits;
  assign bits = ({11'd0, code2[15:0]} << size) | {15'd0, mag};
  logic [4:0]  len;
  assign len = code2[20:16] + {1'b0, size};
  // v4.2 restart token from symbol_gen (dc = 1, rs = F0, mag[2:0] = m): passed to the packer
  // as len 31 (pad to a byte, then the marker FF D0+m)
  logic tok;
  assign tok = dc && (rs == 8'hF0);

  always_ff @(posedge clk) begin
    miss <= 1'b0;
    if (rst) begin
      v1 <= 1'b0;
      v2 <= 1'b0;
      ov <= 1'b0;
    end else if (ce) begin
      v1 <= in_valid;
      v2 <= v1;
      ov <= v2;
      // v4.2: decided from the registered code (stage 2), not straight off the code RAM
      // (EBR -> mux -> compare was the critical path, B44); miss is only a sticky status pulse
      if (v2 && opt && !tok && code2[20:16] == 5'd0) miss <= 1'b1;
    end
    if (ce) begin
      s1 <= in_data;
      s2 <= s1;
      code2 <= code;
      if (v2) out_data <= tok ? {1'b0, 5'd31, 24'd0, mag[2:0]} : {last, len, bits};
    end
  end
  wire unused = &{1'b0, last1, mag1, tbl};
endmodule
