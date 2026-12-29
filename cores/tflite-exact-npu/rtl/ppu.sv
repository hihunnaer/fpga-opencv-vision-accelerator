// Post-processing unit, 8 lanes, PPU_LAT = 8 cycles, fully pipelined (1 vector/lane/clock).
// Implements docs/spec.md section 1 exactly. All parameters are per lane and travel
// with the data, so every clock may carry a different (acc, bias, M, rs, mode, zp, act_min).
//   s1: x = acc + bias                       (s33)
//   s2: 4 partial products x[32:17]/x[16:0] x M[30:17]/M[16:0]  (4 x MULT18X18D)
//   s3: mid = xh*Ml + xl*Mh                  (s34)
//   s4: p = {xh*Mh, xl*Ml} + (mid << 17)     (s64)
//   s5: s = p + (mode ? 2^(30+rs) : 2^30)
//   s6: h = s >>> 31 ; hs = h >>> rs ; inc = !mode & ((h & mask) > (mask>>1) + (h<0))
//       (DOUBLE: SRDHM nudge + truncation == (p + 2^30) >>> 31 for every p; SINGLE: hs = y)
//   s7: y = hs + inc + zp_out
//   s8: q = clamp(y, act_min, 127)
// Output: q_s8 (int8) and q_u8 = q + 128.
module ppu #(
    parameter int COLS = 8     // lanes
) (
    input  logic         clk,
    input  logic         rst,
    input  logic         ce,
    input  logic         in_valid,
    input  logic [COLS*32-1:0] acc,      // COLS x s32
    input  logic [COLS*32-1:0] bias,     // COLS x s32
    input  logic [COLS*31-1:0] mult,     // COLS x u31
    input  logic [COLS*5-1:0]  rs,       // COLS x u5
    input  logic [COLS-1:0]   mode,     // COLS x 1 (0 double, 1 single)
    input  logic [COLS*8-1:0]  zp_out,   // COLS x s8
    input  logic [COLS*8-1:0]  act_min,  // COLS x s8
    output logic         out_valid,
    output logic [COLS*8-1:0]  q_s8,
    output logic [COLS*8-1:0]  q_u8
);
    localparam int LAT = 8;
    logic [LAT-1:0] vp;

    always_ff @(posedge clk) begin
        if (rst) vp <= '0;
        else if (ce) vp <= {vp[LAT-2:0], in_valid};
    end
    assign out_valid = vp[LAT-1];

    genvar l;
    generate
        for (l = 0; l < COLS; l = l + 1) begin : g_lane
            // ---------------- stage 1
            logic signed [32:0] x1;
            logic [30:0] m1;
            logic [4:0]  rs1;
            logic        md1;
            logic [7:0]  zp1, am1;
            // ---------------- stage 2
            logic [33:0]        ll2;   // u17*u17
            logic signed [31:0] lh2;   // u17*u14 (non-negative)
            logic signed [32:0] hl2;   // s16*u17
            logic signed [29:0] hh2;   // s16*u14
            logic [4:0]  rs2;
            logic        md2;
            logic [7:0]  zp2, am2;
            // ---------------- stage 3
            logic [33:0]        ll3;
            logic signed [29:0] hh3;
            logic signed [33:0] mid3;
            logic [4:0]  rs3;
            logic        md3;
            logic [7:0]  zp3, am3;
            // ---------------- stage 4
            logic signed [63:0] p4;
            logic [4:0]  rs4;
            logic        md4;
            logic [7:0]  zp4, am4;
            // ---------------- stage 5
            /* verilator lint_off UNUSEDSIGNAL */
            logic signed [63:0] s5;   // low 31 bits only feed the carry
            /* verilator lint_on UNUSEDSIGNAL */
            logic [4:0]  rs5;
            logic [31:0] mask5, hm5, hm5p;   // 2^rs-1, (2^rs-1)>>1, ((2^rs-1)>>1)+1 (from rs4)
            logic        md5;
            logic [7:0]  zp5, am5;
            // ---------------- stage 6
            logic signed [32:0] hs6;
            logic        inc6;
            logic [7:0]  zp6, am6;
            // ---------------- stage 7
            logic signed [33:0] y7;
            logic [7:0]  am7;
            // ---------------- stage 8
            logic [7:0]  q8;

            // combinational helpers
            logic signed [63:0] rnd5;
            logic signed [32:0] h6;
            logic signed [32:0] hs6_c;
            logic [31:0] rem6;
            logic signed [33:0] lo7, hi7;

            always_comb begin
                rnd5 = 64'sd1 <<< (md4 ? (6'd30 + {1'b0, rs4}) : 6'd30);
            end
            always_comb begin
                h6    = s5[63:31];
                hs6_c = h6 >>> rs5;
                rem6  = h6[31:0] & mask5;
            end
            always_comb begin
                lo7 = {{26{am7[7]}}, am7};
                hi7 = 34'sd127;
            end

            always_ff @(posedge clk) begin
                if (ce) begin
                    // s1
                    x1  <= $signed({acc[l*32+31], acc[l*32 +: 32]}) + $signed({bias[l*32+31], bias[l*32 +: 32]});
                    m1  <= mult[l*31 +: 31];
                    rs1 <= rs[l*5 +: 5];
                    md1 <= mode[l];
                    zp1 <= zp_out[l*8 +: 8];
                    am1 <= act_min[l*8 +: 8];
                    // s2 (registered products)
                    ll2 <= x1[16:0] * m1[16:0];
                    lh2 <= $signed({1'b0, x1[16:0]}) * $signed({1'b0, m1[30:17]});
                    hl2 <= $signed(x1[32:17]) * $signed({1'b0, m1[16:0]});
                    hh2 <= $signed(x1[32:17]) * $signed({1'b0, m1[30:17]});
                    rs2 <= rs1; md2 <= md1; zp2 <= zp1; am2 <= am1;
                    // s3
                    ll3  <= ll2;
                    hh3  <= hh2;
                    mid3 <= $signed({hl2[32], hl2}) + $signed({2'b00, lh2});
                    rs3 <= rs2; md3 <= md2; zp3 <= zp2; am3 <= am2;
                    // s4
                    p4  <= $signed({hh3, ll3}) + $signed({{13{mid3[33]}}, mid3, 17'd0});
                    rs4 <= rs3; md4 <= md3; zp4 <= zp3; am4 <= am3;
                    // s5
                    s5  <= p4 + rnd5;
                    rs5 <= rs4; md5 <= md4; zp5 <= zp4; am5 <= am4;
                    // RDPOT mask / threshold depend only on rs: registered here so stage 6 is
                    // one AND + two parallel compares (timing closure; was shift-subtract-add-compare)
                    mask5 <= (32'd1 << rs4) - 32'd1;
                    hm5   <= ((32'd1 << rs4) - 32'd1) >> 1;
                    hm5p  <= (((32'd1 << rs4) - 32'd1) >> 1) + 32'd1;
                    // s6
                    hs6  <= hs6_c;
                    // rem > (mask >> 1) + (h < 0)
                    inc6 <= !md5 && (h6[32] ? (rem6 > hm5p) : (rem6 > hm5));
                    zp6 <= zp5; am6 <= am5;
                    // s7
                    y7  <= $signed({hs6[32], hs6}) + $signed({33'd0, inc6}) + $signed({{26{zp6[7]}}, zp6});
                    am7 <= am6;
                    // s8
                    if (y7 > hi7)      q8 <= 8'd127;
                    else if (y7 < lo7) q8 <= am7;
                    else               q8 <= y7[7:0];
                end
            end

            assign q_s8[l*8 +: 8] = q8;
            assign q_u8[l*8 +: 8] = {~q8[7], q8[6:0]};
        end
    endgenerate
endmodule
