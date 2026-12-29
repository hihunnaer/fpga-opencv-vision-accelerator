// sd_conv_mul4x8 -- int4 (two's complement, [-8,7]) x uint8 -> int12 product, combinational.
//
// Default: LUT shift-add form (no '*', so ECP5 synthesis does not burn MULT18X18D DSPs):
//   w = -8*b3 + 4*b2 + 2*b1 + b0  =>  p = (b0?x:0) + (b1?2x:0) + (b2?4x:0) - (b3?8x:0)
//   (evaluated as lo + hi + carry, see below).
// `define SD_MUL_DSP: plain signed '*' marked use_dsp (for a Vivado DSP48-vs-LUT comparison).
// Both forms are bit-identical (|p| <= 8*255 = 2040 fits int12).
`default_nettype none
module sd_conv_mul4x8 (
    input  wire        [3:0]  w,
    input  wire        [7:0]  x,
    output wire signed [11:0] p
);
`ifdef SD_MUL_DSP
    // 12-bit context is exact: |w*x| <= 8*255 = 2040 < 2^11
    (* use_dsp = "yes" *) wire signed [11:0] prod = $signed(w) * $signed({1'b0, x});
    assign p = prod;
`else
    // p = lo + hi, lo = x*{b1,b0} (unsigned), hi = x*(4*b2 - 8*b3) in {0, 4x, -8x, -4x}.
    // Negative hi is formed as ~(k*x) and the missing +1 enters as the carry-in (b3) of the
    // final add, so one LUT level selects hi and a single carry chain adds lo + hi + b3
    // (measured with yosys synth_ecp5: 6 CCU2C + ~40 LUT4 vs ~65 LUT4 for a 4-term sum).
    wire [11:0] x4 = {2'b0, x, 2'b0};
    wire [11:0] x8 = {1'b0, x, 3'b0};
    reg  [11:0] hi;
    always @(*) begin
        case (w[3:2])
            2'b00:   hi = 12'd0;
            2'b01:   hi = x4;
            2'b10:   hi = ~x8;          // -8x = ~(8x) + 1
            default: hi = ~x4;          // -4x = ~(4x) + 1  (b3=1, b2=1: -8x + 4x)
        endcase
    end
    wire [9:0]  lo = (w[0] ? {2'b0, x} : 10'd0) + (w[1] ? {1'b0, x, 1'b0} : 10'd0);
    assign p = $signed(hi + {2'b0, lo} + {11'd0, w[3]});
`endif
endmodule
`default_nettype wire
