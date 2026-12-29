// Elementwise ADD input stage (v1.4), 8 lanes, TFLite reference int8 ADD (docs/spec.md §1a).
// The two operands of an output word arrive one after the other on the same stream
// (in_sec = 0: input1 word, then in_sec = 1: input2 word; the sequencer issues them in
// consecutive cycles), each goes through the same lane pipeline with its own scalar parameters:
//   U1: v  = a + c                      (a = u8 lane, c = -128 - zp_in in [-255, 0]: v = q - zp_in, s10)
//   U2: p  = v * M                      (s10 x u31 -> s41, registered product)
//   U3: p  registered again (DSP output register)
//   U4: h  = (p + 2^10) >>> 11          (== SaturatingRoundingDoublingHighMul(v << 20, M) exactly:
//                                        SRDHM(x, M) = trunc0((x*M + nudge) / 2^31) with x = v*2^20)
//   U5: r  = RoundingDivideByPOT(h, rs)  (rs <= 27, checked by the compiler)
//   U6: in1: hold r ; in2: sum = r_hold + r, out_valid
// The s32 sum goes to the PPU (bias 0, output multiplier / shift, zp_out, act_min, double
// rounding), which applies the output MultiplyByQuantizedMultiplierSmallerThanOneExp and clamp.
// Latency: in_valid of the input2 word at cycle c -> out_valid at c + 6 (ADD_LAT in
// compiler/cycle_model.py = 3 (issue reg, ASRAM, read-data reg) + 6 + PPU 8 = 17).
module add_unit #(
    parameter int SW = 12      // sideband width (blast, dst address), travels with input2
) (
    input  logic          clk,
    input  logic          rst,
    input  logic          ce,
    input  logic          in_valid,
    input  logic          in_sec,
    input  logic [63:0]   in_data,       // 8 x u8
    input  logic [SW-1:0] in_side,
    // layer parameters (static during a layer)
    input  logic [9:0]    c1,            // s10: -128 - zp_in1
    input  logic [30:0]   m1,
    input  logic [4:0]    rs1,
    input  logic [9:0]    c2,
    input  logic [30:0]   m2,
    input  logic [4:0]    rs2,
    output logic          out_valid,
    output logic [255:0]  out_sum,       // 8 x s32
    output logic [SW-1:0] out_side
);
    logic [4:0] vp, sp;               // valid / second-operand tag per stage U1..U5
    logic [SW-1:0] sd [0:4];
    always_ff @(posedge clk) begin
        if (rst) begin
            vp <= 5'd0; out_valid <= 1'b0;
        end else if (ce) begin
            vp <= {vp[3:0], in_valid};
            out_valid <= vp[4] && sp[4];
        end
    end
    always_ff @(posedge clk) begin
        if (ce) begin
            sp <= {sp[3:0], in_sec};
            sd[0] <= in_side;
            for (int k = 1; k < 5; k++) sd[k] <= sd[k-1];
            if (vp[4] && sp[4]) out_side <= sd[4];
        end
    end

    genvar l;
    generate
        for (l = 0; l < 8; l = l + 1) begin : g_lane
            logic signed [9:0]  v1;
            logic signed [40:0] p2, p3;
            logic signed [29:0] h4;
            logic signed [29:0] r5, rh;
            // U4 / U5 combinational parts
            /* verilator lint_off UNUSEDSIGNAL */
            logic signed [40:0] t4;     // only t4 >>> 11 is used
            /* verilator lint_on UNUSEDSIGNAL */
            logic [4:0]         e5;
            logic signed [29:0] sh5;
            logic [29:0]        mask5, rem5, thr5;
            assign t4    = p3 + 41'sd1024;
            assign e5    = sp[3] ? rs2 : rs1;
            assign sh5   = h4 >>> e5;
            assign mask5 = (30'd1 << e5) - 30'd1;
            assign rem5  = h4 & mask5;
            assign thr5  = (mask5 >> 1) + {29'd0, h4[29]};
            always_ff @(posedge clk) begin
                if (ce) begin
                    // U1
                    v1 <= $signed({2'b00, in_data[l*8 +: 8]}) + $signed(in_sec ? c2 : c1);
                    // U2: product (sp[0] = tag of the U1 element)
                    p2 <= v1 * $signed({1'b0, (sp[0] ? m2 : m1)});
                    // U3
                    p3 <= p2;
                    // U4
                    h4 <= t4[40:11];
                    // U5
                    r5 <= sh5 + ((rem5 > thr5) ? 30'sd1 : 30'sd0);
                    // U6
                    if (vp[4] && !sp[4]) rh <= r5;
                    if (vp[4] && sp[4]) out_sum[l*32 +: 32] <= {{2{rh[29]}}, rh} + {{2{r5[29]}}, r5};
                end
            end
        end
    endgenerate
endmodule
