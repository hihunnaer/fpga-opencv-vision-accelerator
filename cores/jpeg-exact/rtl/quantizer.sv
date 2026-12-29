// quantizer: divider-free rounded division by 8*Q (libjpeg-turbo
// compute_reciprocal scheme, proven exhaustively in golden/quant_recip.py).
//   |q| = ((|x| + c) * fq) >> r ; sign restored. 1 coef/clk, 1 multiplier.
// Three-stage stall-all pipeline; out_ready should come from a skid_buf.
module quantizer (
  input  logic        clk,
  input  logic        rst,
  // coefs {last_blk, comp[1:0], nat[5:0], coef[15:0]}
  input  logic [24:0] in_data,
  input  logic        in_valid,
  output logic        in_ready,
  // quant table read port (async): addr {table, nat}
  output logic [6:0]  qt_addr,
  input  logic [7:0]  qt_data,
  // quantized {last_blk, comp[1:0], nat[5:0], q[11:0]}
  output logic [20:0] out_data,
  output logic        out_valid,
  input  logic        out_ready
);
  `include "gen/recip_rom.svh"

  // 5-stage stall-all pipeline: table read | reciprocal ROM | add correction | multiply | shift+sign
  logic ce;
  logic v1, v2, v3, v4, v5;
  assign ce        = !v5 || out_ready;
  assign in_ready  = ce;
  assign out_valid = v5;
  assign qt_addr   = {in_data[23:22] != 2'd0, in_data[21:16]};

  logic [15:0] x_abs;
  assign x_abs = in_data[15] ? 16'(-in_data[15:0]) : in_data[15:0];

  logic [8:0]  i1, i2, i3, i4, i5;
  logic        s1, s2, s3, s4;
  logic [14:0] a1, a2;
  logic [7:0]  q1;
  logic [31:0] rc2;
  logic [15:0] sum3, fq3;
  logic [4:0]  r3, r4;
  logic [31:0] p4;
  logic [11:0] q5;
  logic [31:0] m;
  assign m = p4 >> r4;

  always_ff @(posedge clk) begin
    if (rst) begin
      {v1, v2, v3, v4, v5} <= 5'd0;
    end else if (ce) begin
      {v1, v2, v3, v4, v5} <= {in_valid, v1, v2, v3, v4};
    end
    if (ce) begin
      // stage 1: table lookup, magnitude
      i1 <= in_data[24:16];
      s1 <= in_data[15];
      a1 <= x_abs[14:0];
      q1 <= qt_data;
      // stage 2: reciprocal ROM {r, c, fq}
      i2 <= i1; s2 <= s1; a2 <= a1;
      rc2 <= recip_rom(q1);
      // stage 3: |x| + c
      i3 <= i2; s3 <= s2;
      sum3 <= {1'b0, a2} + {5'd0, rc2[26:16]};
      fq3  <= rc2[15:0];
      r3   <= rc2[31:27];
      // stage 4: multiply (16 x 16, one MULT18X18D)
      i4 <= i3; s4 <= s3; r4 <= r3;
      p4 <= {16'd0, sum3} * {16'd0, fq3};
      // stage 5: shift, sign
      i5 <= i4;
      q5 <= s4 ? 12'(-m[11:0]) : m[11:0];
    end
  end
  assign out_data = {i5, q5};
  wire unused = &{1'b0, x_abs[15], m[31:12]};
endmodule
