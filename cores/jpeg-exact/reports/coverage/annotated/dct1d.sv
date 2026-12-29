//      // verilator_coverage annotation
        // dct1d: 8-point Loeffler-Ligtenberg-Moschytz forward DCT, exactly jfdctint.c
        // (CONST_BITS = 13, PASS1_BITS = 2). PASS = 1 (rows) or 2 (columns).
        // Fully parallel: 12 constant multipliers, one vector per clock, latency 3,
        // no stall (the caller reserves the destination before launching).
        module dct1d #(
          parameter int PASS = 1
        ) (
          input  logic         clk,
          input  logic         in_valid,
          input  logic [127:0] in_vec,    // 8 x s16, element i at [16*i +: 16]
          output logic         out_valid,
          output logic [127:0] out_vec    // 8 x s16
        );
          localparam int SH = (PASS == 1) ? 11 : 15;   // CONST_BITS -/+ PASS1_BITS
        
          logic signed [31:0] d [0:7];
          genvar gi;
          generate
            for (gi = 0; gi < 8; gi++) begin : g_in
              assign d[gi] = {{16{in_vec[16*gi+15]}}, in_vec[16*gi +: 16]};
            end
          endgenerate
        
          // ---- stage 1: butterflies ----
          // 18-bit stage-1 registers: every multiplier operand fits one MULT18X18D
          // (row pass |d| <= 128, column pass |d| < 2^13, so |sum of 4| < 2^15)
          logic signed [17:0] tmp10, tmp11, tmp12, tmp13, tmp4, tmp5, tmp6, tmp7;
          logic signed [17:0] z1, z2, z3, z4, z34, t1213;
          logic               v1;
 18154888   always_ff @(posedge clk) begin
 18154888     v1 <= in_valid;
 18154888     tmp10 <= 18'((d[0] + d[7]) + (d[3] + d[4]));
 18154888     tmp13 <= 18'((d[0] + d[7]) - (d[3] + d[4]));
 18154888     tmp11 <= 18'((d[1] + d[6]) + (d[2] + d[5]));
 18154888     tmp12 <= 18'((d[1] + d[6]) - (d[2] + d[5]));
 18154888     tmp7  <= 18'(d[0] - d[7]);
 18154888     tmp6  <= 18'(d[1] - d[6]);
 18154888     tmp5  <= 18'(d[2] - d[5]);
 18154888     tmp4  <= 18'(d[3] - d[4]);
 18154888     z1    <= 18'((d[3] - d[4]) + (d[0] - d[7]));
 18154888     z2    <= 18'((d[2] - d[5]) + (d[1] - d[6]));
 18154888     z3    <= 18'((d[3] - d[4]) + (d[1] - d[6]));
 18154888     z4    <= 18'((d[2] - d[5]) + (d[0] - d[7]));
 18154888     z34   <= 18'((d[3] - d[4]) + (d[1] - d[6]) + (d[2] - d[5]) + (d[0] - d[7]));
 18154888     t1213 <= 18'(((d[1] + d[6]) - (d[2] + d[5])) + ((d[0] + d[7]) - (d[3] + d[4])));
          end
        
          // ---- stage 2: registered constant products ----
          logic signed [31:0] e1, p2, p6, z5, t4, t5, t6, t7, m1, m2, m3, m4, s3, s4;
          logic signed [31:0] e1_q, p2_q, p6_q, z5_q, t4_q, t5_q, t6_q, t7_q, m1_q, m2_q, m3_q, m4_q;
          logic signed [17:0] a10_q, a11_q;
          logic               v2;
          assign e1 = t1213 * 32'sd4433;     // FIX_0_541196100
          assign p2 = tmp13 * 32'sd6270;               // FIX_0_765366865
          assign p6 = tmp12 * 32'sd15137;              // FIX_1_847759065
          assign z5 = z34 * 32'sd9633;                 // FIX_1_175875602
          assign t4 = tmp4 * 32'sd2446;                // FIX_0_298631336
          assign t5 = tmp5 * 32'sd16819;               // FIX_2_053119869
          assign t6 = tmp6 * 32'sd25172;               // FIX_3_072711026
          assign t7 = tmp7 * 32'sd12299;               // FIX_1_501321110
          assign m1 = z1 * 32'sd7373;                  // FIX_0_899976223
          assign m2 = z2 * 32'sd20995;                 // FIX_2_562915447
          assign m3 = z3 * 32'sd16069;                 // FIX_1_961570560
          assign m4 = z4 * 32'sd3196;                  // FIX_0_390180644
 18154888   always_ff @(posedge clk) begin
 18154888     v2 <= v1;
 18154888     e1_q <= e1; p2_q <= p2; p6_q <= p6; z5_q <= z5;
 18154888     t4_q <= t4; t5_q <= t5; t6_q <= t6; t7_q <= t7;
 18154888     m1_q <= m1; m2_q <= m2; m3_q <= m3; m4_q <= m4;
 18154888     a10_q <= tmp10; a11_q <= tmp11;
          end
        
          // ---- stage 3: sums and descale ----
          assign s3 = z5_q - m3_q;
          assign s4 = z5_q - m4_q;
        
          logic signed [31:0] o [0:7];
          logic signed [31:0] r0, r4;
          localparam logic signed [31:0] RND  = 32'sd1 <<< (SH - 1);
          assign r0 = 32'(a10_q) + 32'(a11_q);
          assign r4 = 32'(a10_q) - 32'(a11_q);
 000519   always_comb begin
 000519     if (PASS == 1) begin
%000000       o[0] = r0 <<< 2;
%000000       o[4] = r4 <<< 2;
 000519     end else begin
 000519       o[0] = (r0 + 32'sd2) >>> 2;
 000519       o[4] = (r4 + 32'sd2) >>> 2;
            end
 000519     o[2] = (e1_q + p2_q + RND) >>> SH;
 000519     o[6] = (e1_q - p6_q + RND) >>> SH;
 000519     o[7] = (t4_q - m1_q + s3 + RND) >>> SH;
 000519     o[5] = (t5_q - m2_q + s4 + RND) >>> SH;
 000519     o[3] = (t6_q - m2_q + s3 + RND) >>> SH;
 000519     o[1] = (t7_q - m1_q + s4 + RND) >>> SH;
          end
        
 18154888   always_ff @(posedge clk) begin
 18154888     out_valid <= v2;
 18154888     for (int i = 0; i < 8; i++) out_vec[16*i +: 16] <= o[i][15:0];
          end
        endmodule
        
