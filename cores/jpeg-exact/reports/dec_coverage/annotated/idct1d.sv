//      // verilator_coverage annotation
        // idct1d: 8-point islow inverse DCT with the arithmetic of libjpeg-turbo's AVX2 code
        // (jidctint-avx2.asm, CONST_BITS 13, PASS1_BITS 2), which is what Pillow runs on x86-64:
        //   * inputs are 16-bit values; in0 +/- in4 and the odd pre-sums in7 + in3, in5 + in1 wrap to
        //     16 bits (vpaddw); all products are exact; the output sums wrap to 32 bits;
        //   * PASS 1: (x + 2^10) >> 11, saturated to 16 bits (vpackssdw) -> workspace;
        //   * PASS 2: (x + 2^17) >> 18, saturated to -128..127, + 128 (vpacksswb, vpaddb) -> 8 bits.
        // For every block a quantising encoder can produce this equals jidctint.c (B34).
        // 12 constant multipliers, one vector per clock, latency 4, no stall.
        module idct1d #(
          parameter int PASS = 1
        ) (
          input  logic         clk,
          input  logic         in_valid,
          input  logic [143:0] in_vec,     // 8 x s18, element i at [18*i +: 18]
          output logic         out_valid,
          output logic [143:0] out_vec     // PASS 1: 8 x s18; PASS 2: 8 x u8 in [18*i +: 8]
        );
          logic signed [17:0] v [0:7];
          genvar gi;
          generate
            for (gi = 0; gi < 8; gi++) begin : g_in
              assign v[gi] = in_vec[18*gi +: 18];
            end
          endgenerate
        
          // ---- stage 1: input sums ----
          logic signed [18:0] s26, z1, z2;
          logic signed [15:0] s04, d04, z3, z4;     // 16-bit lanes (wrap)
          logic signed [17:0] e2, e6, t0, t1, t2, t3;
          logic               v1;
          logic signed [15:0] w04p, w04m, w73, w51;
          assign w04p = 16'(v[0] + v[4]);
          assign w04m = 16'(v[0] - v[4]);
          assign w73  = 16'(v[7] + v[3]);
          assign w51  = 16'(v[5] + v[1]);
 8891937   always_ff @(posedge clk) begin
 8891937     v1  <= in_valid;
 8891937     s26 <= 19'(v[2]) + 19'(v[6]);
 8891937     e2  <= v[2];
 8891937     e6  <= v[6];
 8891937     s04 <= w04p;
 8891937     d04 <= w04m;
 8891937     t0  <= v[7];
 8891937     t1  <= v[5];
 8891937     t2  <= v[3];
 8891937     t3  <= v[1];
 8891937     z1  <= 19'(v[7]) + 19'(v[1]);
 8891937     z2  <= 19'(v[5]) + 19'(v[3]);
 8891937     z3  <= w73;
 8891937     z4  <= w51;
          end
          logic signed [16:0] z34;
          assign z34 = 17'(z3) + 17'(z4);
        
          // ---- stage 2: constant products ----
          logic signed [39:0] pz1, p2, p3, pz5, pt0, pt1, pt2, pt3, pm1, pm2, pm3, pm4, b0, b1;
          logic               v2;
 8891937   always_ff @(posedge clk) begin
 8891937     v2  <= v1;
 8891937     pz1 <= 40'(s26) * 40'sd4433;        // FIX_0_541196100
 8891937     p2  <= 40'(e6) * -40'sd15137;       // -FIX_1_847759065
 8891937     p3  <= 40'(e2) * 40'sd6270;         // FIX_0_765366865
 8891937     pz5 <= 40'(z34) * 40'sd9633;        // FIX_1_175875602
 8891937     pt0 <= 40'(t0) * 40'sd2446;         // FIX_0_298631336
 8891937     pt1 <= 40'(t1) * 40'sd16819;        // FIX_2_053119869
 8891937     pt2 <= 40'(t2) * 40'sd25172;        // FIX_3_072711026
 8891937     pt3 <= 40'(t3) * 40'sd12299;        // FIX_1_501321110
 8891937     pm1 <= 40'(z1) * -40'sd7373;        // -FIX_0_899976223
 8891937     pm2 <= 40'(z2) * -40'sd20995;       // -FIX_2_562915447
 8891937     pm3 <= 40'(z3) * -40'sd16069;       // -FIX_1_961570560
 8891937     pm4 <= 40'(z4) * -40'sd3196;        // -FIX_0_390180644
 8891937     b0  <= 40'(s04) <<< 13;
 8891937     b1  <= 40'(d04) <<< 13;
          end
        
          // ---- stage 3: even part and odd part sums ----
          logic signed [39:0] tmp2, tmp3, zz3, zz4;
          logic signed [39:0] tmp10, tmp11, tmp12, tmp13, o0, o1, o2, o3;
          logic               v3;
          assign tmp2  = pz1 + p2;
          assign tmp3  = pz1 + p3;
          assign zz3   = pm3 + pz5;
          assign zz4   = pm4 + pz5;
 8891937   always_ff @(posedge clk) begin
 8891937     v3    <= v2;
 8891937     tmp10 <= b0 + tmp3;
 8891937     tmp13 <= b0 - tmp3;
 8891937     tmp11 <= b1 + tmp2;
 8891937     tmp12 <= b1 - tmp2;
 8891937     o0    <= pt0 + pm1 + zz3;     // tmp0
 8891937     o1    <= pt1 + pm2 + zz4;     // tmp1
 8891937     o2    <= pt2 + pm2 + zz3;     // tmp2 (odd)
 8891937     o3    <= pt3 + pm1 + zz4;     // tmp3 (odd)
          end
        
          // ---- stage 4: butterflies, descale, range limit ----
          logic signed [39:0] r [0:7];
          assign r[0] = tmp10 + o3;
          assign r[7] = tmp10 - o3;
          assign r[1] = tmp11 + o2;
          assign r[6] = tmp11 - o2;
          assign r[2] = tmp12 + o1;
          assign r[5] = tmp12 - o1;
          assign r[3] = tmp13 + o0;
          assign r[4] = tmp13 - o0;
        
          // 32-bit wrap (vpaddd), rounding, arithmetic shift, saturation
%000000   function automatic [17:0] p1out(input logic signed [31:0] x);   // x: the 32-bit lane (wrap)
            logic signed [31:0] y;
            logic signed [20:0] d;
%000000     y = x + 32'sd1024;
%000000     d = 21'(y >>> 11);
%000000     if (d > 21'sd32767)       p1out = 18'(16'sh7fff);
%000000     else if (d < -21'sd32768) p1out = {2'b11, 16'h8000};
%000000     else                      p1out = 18'(d);
          endfunction
 71135496   function automatic [7:0] p2out(input logic signed [31:0] x);
            logic signed [31:0] y;
            logic signed [13:0] d;
 71135496     y = x + 32'sd131072;
 71135496     d = 14'(y >>> 18);
 1476884     if (d > 14'sd127)       p2out = 8'd255;
 67914482     else if (d < -14'sd128) p2out = 8'd0;
 67914482     else                    p2out = 8'(d + 14'sd128);
          endfunction
        
 8891937   always_ff @(posedge clk) begin
 8891937     out_valid <= v3;
 8891937     for (int i = 0; i < 8; i++) begin
 71135496       if (PASS == 1) out_vec[18*i +: 18] <= p1out(32'(r[i]));
 71135496       else           out_vec[18*i +: 18] <= {10'd0, p2out(32'(r[i]))};
            end
          end
        endmodule
        
