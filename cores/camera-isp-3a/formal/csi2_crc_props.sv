// G5 (formal): the parallel CRC-16 (8 / 16 / 32 bits per clock, NB = 1 / 2 / 4)
// equals the bit-serial definition for every seed c, every data word d and every
// byte count n = 0..NB.  Serial definition: for each bit (LSB first),
// x = crc[0] ^ bit; crc >>= 1; if (x) crc ^= 0x8408.
// Combinational, so the proof covers all 2^(16 + 8 NB) x (NB + 1) inputs.
// Also linearity, which csi2_packet uses to register the data term separately
// (bug_log #39): crc(c, d) == crc(c, 0) ^ crc(0, d).
module csi2_crc_props #(
    parameter NB = 4
) (
    input logic [15:0]     c,
    input logic [8*NB-1:0] d,
    input logic [2:0]      n
);
    logic [15:0] q;
    csi2_crc #(.NB(NB)) dut (.c(c), .d(d), .n(n), .q(q));
    logic [15:0] qc, qd;
    csi2_crc #(.NB(NB)) dut_c (.c(c), .d('0), .n(n), .q(qc));
    csi2_crc #(.NB(NB)) dut_d (.c(16'h0000), .d(d), .n(n), .q(qd));

    logic [15:0] s;
    integer i;
    always_comb begin
        s = c;
        for (i = 0; i < 8 * NB; i = i + 1)
            if (i < 8 * n) s = (s[0] ^ d[i]) ? ((s >> 1) ^ 16'h8408) : (s >> 1);
    end
    always_comb begin
        assume (n <= NB);
        assert (q == s);
        assert (q == (qc ^ qd));
    end
endmodule
