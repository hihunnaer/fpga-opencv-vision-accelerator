// h264_luma_dc_scale.sv -- scaling half of the Intra16x16 luma DC dequant (8.5.10),
// one coefficient (the core runs 4 instances over 4 cycles).  Pipelined (timing): V0 and qp/6
// are registered from qp (constant per MB), the product f*V0 is registered; dc is the
// combinational shift/round of that register -> dc is valid 1 clock after f (qp >= 2 clocks earlier).
//   f   : inverse-Hadamard output (only bits [17:0] matter)
//   dcY = qp>=36 ? (f*LS) << (qp/6-6) : (f*LS + 2^(5-qp/6)) >> (6-qp/6),  LS = 16*V0[qp%6]
//       == (((f*V0) << qp/6) + 2) >>> 2      (exact; result taken mod 2^16)
module h264_luma_dc_scale (
    input  logic        clk,
    input  logic [17:0] f,
    input  logic [5:0]  qp,
    output logic [15:0] dc
);
    logic [3:0]  q6;
    logic [2:0]  m6;
    logic [4:0]  v0, v0_r;
    logic [3:0]  q6_r;
    logic [17:0] xx_r, yy;
    h264_qp_divmod u_dm (.qp(qp), .div6(q6), .mod6(m6));
    always_comb
        case (m6)
            3'd0: v0 = 5'd10; 3'd1: v0 = 5'd11; 3'd2: v0 = 5'd13;
            3'd3: v0 = 5'd14; 3'd4: v0 = 5'd16; default: v0 = 5'd18;
        endcase
    always_ff @(posedge clk) begin
        v0_r <= v0;
        q6_r <= q6;
        xx_r <= f * 18'(v0_r);
    end
    always_comb begin
        yy = (xx_r << q6_r) + 18'd2;
        dc = 16'(yy >> 2);
    end
endmodule
