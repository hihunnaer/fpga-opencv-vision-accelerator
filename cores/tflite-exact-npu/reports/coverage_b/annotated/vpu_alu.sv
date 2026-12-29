//      // verilator_coverage annotation
        // v2.0 vector unit (VPU) arithmetic input stage, 8 lanes: TFLite reference int8 ADD / SUB / MUL.
        // Extends the v1.4 add_unit (unchanged, still used by the CNN programs) with SUB and MUL. The two operands of an
        // output word arrive in consecutive cycles (in_sec = 0: operand 1, in_sec = 1: operand 2), like add_unit:
        //   U1: v  = a + c                       (c = -128 - zp_in: v = q - zp_in, s10)
        //   U2: ADD/SUB: p = v * M (s10 x u31)   MUL: operand 1 -> vh ; operand 2: p = vh * v (s10 x s10)
        //   U3: p registered again (DSP output register)
        //   U4: ADD/SUB: h = (p + 2^10) >>> 11   (== SRDHM(v << 20, M))      MUL: h = p
        //   U5: ADD/SUB: r = RDPOT(h, rs)                                    MUL: r = h
        //   U6: operand 1: hold r ; operand 2: sum = r_hold + r (ADD) / r_hold - r (SUB) / r (MUL), out_valid
        // The s32 result goes to the PPU (bias 0, output multiplier / shift, zp_out, act_min, double rounding).
        // Latency in_valid(operand 2) -> out_valid: 6 cycles (same as add_unit; BIN_LAT 17 in the cycle model).
        module vpu_alu #(
            parameter int SW = 12
        ) (
            input  logic          clk,
            input  logic          rst,
            input  logic          ce,
            input  logic [1:0]    op,            // 0 ADD, 1 SUB, 2 MUL (static during a layer)
            input  logic          in_valid,
            input  logic          in_sec,
            input  logic [63:0]   in_data,
            input  logic [SW-1:0] in_side,
            input  logic [9:0]    c1,
            input  logic [30:0]   m1,
            input  logic [4:0]    rs1,
            input  logic [9:0]    c2,
            input  logic [30:0]   m2,
            input  logic [4:0]    rs2,
            output logic          out_valid,
            output logic [255:0]  out_sum,
            output logic [SW-1:0] out_side
        );
            logic [4:0] vp, sp;
            logic [SW-1:0] sd [0:4];
            logic is_mul, is_sub;
            assign is_mul = (op == 2'd2);
            assign is_sub = (op == 2'd1);
 10627892     always_ff @(posedge clk) begin
 000066         if (rst) begin
 000066             vp <= 5'd0; out_valid <= 1'b0;
 000528         end else if (ce) begin
 10627298             vp <= {vp[3:0], in_valid};
 10627298             out_valid <= vp[4] && sp[4];
                end
            end
 10627892     always_ff @(posedge clk) begin
 000528         if (ce) begin
 10627364             sp <= {sp[3:0], in_sec};
 10627364             sd[0] <= in_side;
 10627364             for (int k = 1; k < 5; k++) sd[k] <= sd[k-1];
 233967             if (vp[4] && sp[4]) out_side <= sd[4];
                end
            end
        
            // timing (v2.0 P&R): RDPOT masks depend only on the static layer shifts rs1 / rs2 (loaded in the 16-cycle
            // prologue), so they are precomputed in registers instead of in the U5 path
            logic [29:0] msk1, msk2;
 10627892     always_ff @(posedge clk) begin
 10627892         msk1 <= (30'd1 << rs1) - 30'd1;
 10627892         msk2 <= (30'd1 << rs2) - 30'd1;
            end
            genvar l;
            generate
                for (l = 0; l < 8; l = l + 1) begin : g_lane
                    logic signed [9:0]  v1, vh;
                    logic signed [40:0] p2, p3;
                    logic signed [29:0] h4;
                    logic signed [29:0] r5, rh;
                    /* verilator lint_off UNUSEDSIGNAL */
                    logic signed [40:0] t4;
                    /* verilator lint_on UNUSEDSIGNAL */
                    logic signed [19:0] pm;
                    logic [4:0]         e5;
                    logic signed [29:0] sh5;
                    logic [29:0]        mask5, rem5, thr5;
                    assign pm    = vh * v1;
                    assign t4    = p3 + 41'sd1024;
                    assign e5    = sp[3] ? rs2 : rs1;
                    assign sh5   = h4 >>> e5;
                    assign mask5 = sp[3] ? msk2 : msk1;
                    assign rem5  = h4 & mask5;
                    assign thr5  = (mask5 >> 1) + {29'd0, h4[29]};
 85023136             always_ff @(posedge clk) begin
 004224                 if (ce) begin
 85018912                     v1 <= $signed({2'b00, in_data[l*8 +: 8]}) + $signed(in_sec ? c2 : c1);
 2595192                     if (!sp[0]) vh <= v1;
 2612576                     if (is_mul) p2 <= {{21{pm[19]}}, pm};
 82406336                     else        p2 <= v1 * $signed({1'b0, (sp[0] ? m2 : m1)});
 85018912                     p3 <= p2;
 85018912                     h4 <= is_mul ? p3[29:0] : t4[40:11];
 85018912                     r5 <= is_mul ? h4 : (sh5 + ((rem5 > thr5) ? 30'sd1 : 30'sd0));
 1871736                     if (vp[4] && !sp[4]) rh <= r5;
 1871736                     if (vp[4] && sp[4])
 1871736                         out_sum[l*32 +: 32] <= is_mul ? {{2{r5[29]}}, r5}
 1871736                                              : (is_sub ? ({{2{rh[29]}}, rh} - {{2{r5[29]}}, r5})
 1871736                                                        : ({{2{rh[29]}}, rh} + {{2{r5[29]}}, r5}));
                        end
                    end
                end
            endgenerate
        endmodule
        
