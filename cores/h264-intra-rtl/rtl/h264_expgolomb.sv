// h264_expgolomb -- combinational ue(v) Exp-Golomb encoder (H.264 9.1).
//
// ue(k): M = floor(log2(k+1)); codeword = M zeros, then the M+1 bits of k+1.
// Output is right-aligned with the leading zeros implicit:
//   len = 2M+1, bits = k+1 (zero-extended).
// For code_num <= 65534 len <= 31; for code_num >= 65535 len is 33 or 35,
// which still fits len[5:0]/bits[31:0] as a right-aligned codeword, but a
// consumer limited to 32-bit commands (h264_bit_packer) must split it
// (e.g. M zeros first, then the M+1 value bits).
module h264_expgolomb (
  input  logic [16:0] code_num,
  output logic [5:0]  len,
  output logic [31:0] bits
);

  logic [17:0] kp1;
  logic [4:0]  m;

  always_comb begin
    kp1 = {1'b0, code_num} + 18'd1;
    m   = 5'd0;
    for (int i = 1; i < 18; i++)
      if (kp1[i]) m = 5'(i);
    len  = {m, 1'b1};
    bits = {14'd0, kp1};
  end

endmodule
