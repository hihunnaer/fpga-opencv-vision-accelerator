// Yosys exposes the input of R5 as v before reading this wrapper. Prove
// saturation for every bit pattern at that boundary, independent of R1-R4.
module fv_head_clamp #(parameter integer ACCW=33) (
    input wire clk, input wire [ACCW+16:0] v, output wire ok
);
    wire [15:0] y;
    sd_conv_requant dut (.clk(clk), .v(v), .y(y), .acc({ACCW{1'b0}}), .sm1(6'd0), .m0(16'd0));

    // A signed value fits exactly when all the high bits copy its bit 15.
    wire signed_fits = (&v[ACCW+16:15]) || !(|v[ACCW+16:15]);
    reg [15:0] expected;
    always @(posedge clk)
        expected <= signed_fits ? v[15:0] : (v[ACCW+16] ? 16'h8000 : 16'h7fff);
    assign ok = (y == expected);
endmodule
