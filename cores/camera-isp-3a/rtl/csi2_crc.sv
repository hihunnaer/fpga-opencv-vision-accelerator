// CSI-2 payload CRC-16 update for 0..NB bytes per cycle (NB = 1, 2 or 4),
// combinational.  x^16 + x^12 + x^5 + 1, LSB first (reflected 0x8408); the
// caller seeds 0xFFFF and compares without final XOR.  Byte k = d[8k+7:8k] is
// processed before byte k+1; n = number of valid bytes.
// Equivalence with the bit-serial definition: formal/csi2_crc.sby (NB = 1, 2, 4).
module csi2_crc #(
    parameter NB = 4
) (
    input  logic [15:0]     c,
    input  logic [8*NB-1:0] d,
    input  logic [2:0]      n,
    output logic [15:0]     q
);
    function automatic [15:0] crc_byte(input logic [15:0] ci, input logic [7:0] b);
        logic [15:0] x;
        integer j;
        x = ci;
        for (j = 0; j < 8; j = j + 1)
            x = (x[0] ^ b[j]) ? ((x >> 1) ^ 16'h8408) : (x >> 1);
        crc_byte = x;
    endfunction

    // CRC after exactly k bytes (k constant at each call): a mux-free XOR network that synthesis
    // flattens; the byte count only selects among the NB results (timing, bug_log #37)
    function automatic [15:0] crc_k(input logic [15:0] ci, input logic [8*NB-1:0] dd, input integer kk);
        logic [15:0] x;
        integer m;
        x = ci;
        for (m = 0; m < NB; m = m + 1)
            if (m < kk) x = crc_byte(x, dd[8*m +: 8]);
        crc_k = x;
    endfunction
    integer k;
    always_comb begin
        q = c;
        for (k = 1; k <= NB; k = k + 1)
            if (n == k[2:0]) q = crc_k(c, d, k);
    end
endmodule
