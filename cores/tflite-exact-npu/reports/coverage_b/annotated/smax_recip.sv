//      // verilator_coverage annotation
        // v2.0 softmax reciprocal: tflite GetReciprocal(x, 12, &num_bits_over_unit) on the Q12 sum of exponentials,
        // bit-exact with the gemmlowp fixed-point code used by the TF 2.22 reference SOFTMAX (golden/int_ref.py):
        //   clz = CountLeadingZeros(x) ; nbo = 12 - clz ; a = (x << clz) - 2^31
        //   half_den = RoundingHalfSum(a, 2^31 - 1)
        //   r = 48/17 + half_den * (-32/17)                              (F2 constants 1515870810, -1010580540)
        //   3 x { t = 2^29 - half_den * r ; r = r + SatMulPOT<2>(r * t) } (Newton-Raphson, F2)
        //   recip = SatMulPOT<1>(r)                                      (F0)
        // '*' = SaturatingRoundingDoublingHighMul on one shared 32 x 32 multiplier, pipelined for timing: every SRDHM
        // takes 4 cycles (P: four registered 17/16-bit partial products, S: their registered sum, R: registered
        // rounding toward zero, U: the dependent update). A reciprocal takes LAT = 30 cycles from the start cycle to the
        // first cycle recip / nbo are valid (done pulses in that cycle). One reciprocal at a time.
        module smax_recip (
            input  logic        clk,
            input  logic        rst,
            input  logic        ce,
            input  logic        start,
            input  logic [31:0] x,           // Q12 sum of exponentials, > 0
            output logic        done,
            output logic [31:0] recip,       // F0 raw
            output logic signed [6:0] nbo    // num_bits_over_unit
        );
            localparam logic signed [31:0] ONE_F2 = 32'sd536870912;   // 2^29
            logic [4:0] st;
            logic signed [31:0] hd, r, t, ma, mb, q;
            logic signed [63:0] p;
            logic [5:0] clz;
        
 000003     always_comb begin
 000003         clz = 6'd32;
 000003         for (int i = 0; i < 32; i++) if (x[i]) clz = 6'd31 - i[5:0];
            end
 020928     function automatic logic signed [31:0] sat_x4(input logic signed [31:0] v);
                logic signed [33:0] w;
 020928         w = {{2{v[31]}}, v} <<< 2;
%000000         if (w > 34'sh07fffffff) sat_x4 = 32'sh7fffffff;
 020928         else if (w < -34'sh080000000) sat_x4 = 32'sh80000000;
 020928         else sat_x4 = w[31:0];
            endfunction
 006976     function automatic logic signed [31:0] sat_x2(input logic signed [31:0] v);
                logic signed [32:0] w;
 006976         w = {v[31], v} <<< 1;
%000000         if (w > 33'sh07fffffff) sat_x2 = 32'sh7fffffff;
 006976         else if (w < -33'sh080000000) sat_x2 = 32'sh80000000;
 006976         else sat_x2 = w[31:0];
            endfunction
            // operand select (P states): 1 x0, 5/13/21 half_den * r, 9/17/25 r * t
 000003     always_comb begin
 000003         ma = hd; mb = -32'sd1010580540;
 000003         case (st)
 020928             5'd5, 5'd13, 5'd21: begin ma = hd; mb = r; end
 020928             5'd9, 5'd17, 5'd25: begin ma = r; mb = t; end
 10586039             default: ;
                endcase
            end
            // P: partial products a = ah*2^16 + al (ah signed, al unsigned), each fits a MULT18X18D
            /* verilator lint_off UNUSEDSIGNAL */
            logic signed [33:0] phh;     // signed 16 x 16: fits 32 bits
            /* verilator lint_on UNUSEDSIGNAL */
            logic signed [33:0] phl, plh;
            /* verilator lint_off UNUSEDSIGNAL */
            logic signed [33:0] pll;     // < 2^32 (unsigned 16 x 16): bits [31:0] used; phh fits 32 bits
            /* verilator lint_on UNUSEDSIGNAL */
            logic signed [63:0] pmid;
            assign pmid = $signed({{30{phl[33]}}, phl}) + $signed({{30{plh[33]}}, plh});
            // R: SRDHM rounding: q = trunc0((p + nudge) / 2^31) = (s >>> 31) + (s < 0 && s[30:0] != 0)
            logic signed [63:0] sn;
            /* verilator lint_off UNUSEDSIGNAL */
            logic signed [63:0] qf;      // |q| < 2^31: only the low 32 bits are used
            /* verilator lint_on UNUSEDSIGNAL */
 000003     always_comb begin
 000003         sn = p + ((p >= 0) ? 64'sd1073741824 : (64'sd1 - 64'sd1073741824));
 000003         qf = (sn >>> 31) + {63'd0, (sn[63] && (sn[30:0] != 31'd0))};
            end
 10627892     always_ff @(posedge clk) begin
 000066         if (rst) begin
 000066             st <= 5'd0; done <= 1'b0;
 000528         end else if (ce) begin
 10627298             done <= 1'b0;
 10627298             phh <= $signed(ma[31:16]) * $signed(mb[31:16]);
 10627298             phl <= $signed(ma[31:16]) * $signed({1'b0, mb[15:0]});
 10627298             plh <= $signed({1'b0, ma[15:0]}) * $signed(mb[31:16]);
 10627298             pll <= $signed({1'b0, ma[15:0]}) * $signed({1'b0, mb[15:0]});
                    // hh and ll do not overlap (ll < 2^32): one 64-bit add of the concatenation and the middle terms
 10627298             p <= $signed({phh[31:0], pll[31:0]}) + (pmid <<< 16);
 10627298             q <= qf[31:0];
 10627298             case (st)
 006976                 5'd0: if (start) begin
                            // a = (x << clz) - 2^31 >= 0 ; half_den = (a + 2^31 - 1 + 1) / 2 = (a >> 1) + 2^30
 006976                     hd <= $signed(32'h40000000 + (((x << clz[4:0]) - 32'h80000000) >> 1));
 006976                     nbo <= 7'sd12 - $signed({1'b0, clz});
 006976                     st <= 5'd1;
                        end
 006976                 5'd4: begin r <= 32'sd1515870810 + q; st <= st + 5'd1; end
 020928                 5'd8, 5'd16, 5'd24: begin t <= ONE_F2 - q; st <= st + 5'd1; end
 020928                 5'd12, 5'd20, 5'd28: begin r <= r + sat_x4(q); st <= st + 5'd1; end
 006976                 5'd29: begin recip <= sat_x2(r); done <= 1'b1; st <= 5'd0; end
 146496                 default: st <= st + 5'd1;
                    endcase
                end
            end
        endmodule
        
