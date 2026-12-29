// h264_fwd4x4: forward 4x4 integer core transform W = Cf X Cf^T (golden fwd4x4).
// Combinational.  res: 16 x signed 9b (raster), coef: 16 x signed 16b (raster).
// Widths: |res| <= 256 -> horizontal pass |t| <= 6*256 = 1536 -> 12b signed;
// vertical pass |W| <= 36*256 = 9216 -> 15b signed (output sign-extended to 16b).
// Exact for every 9-bit signed input (incl. -256).
module h264_fwd4x4 (
    input  logic [16*9-1:0]  res,
    output logic [16*16-1:0] coef
);
    localparam int TW = 12;   // horizontal intermediate width
    localparam int OW = 16;

    logic [16*TW-1:0] t;

    // horizontal pass (rows)
    for (genvar r = 0; r < 4; r++) begin : g_h
        logic signed [TW-1:0] a, b, c, d, s03, d03, s12, d12;
        assign a   = TW'($signed(res[(4*r+0)*9 +: 9]));
        assign b   = TW'($signed(res[(4*r+1)*9 +: 9]));
        assign c   = TW'($signed(res[(4*r+2)*9 +: 9]));
        assign d   = TW'($signed(res[(4*r+3)*9 +: 9]));
        assign s03 = a + d;
        assign d03 = a - d;
        assign s12 = b + c;
        assign d12 = b - c;
        assign t[(4*r+0)*TW +: TW] = s03 + s12;
        assign t[(4*r+1)*TW +: TW] = (d03 <<< 1) + d12;
        assign t[(4*r+2)*TW +: TW] = s03 - s12;
        assign t[(4*r+3)*TW +: TW] = d03 - (d12 <<< 1);
    end

    // vertical pass (columns)
    for (genvar k = 0; k < 4; k++) begin : g_v
        logic signed [OW-1:0] a, b, c, d, s03, d03, s12, d12;
        assign a   = OW'($signed(t[(0+k)*TW +: TW]));
        assign b   = OW'($signed(t[(4+k)*TW +: TW]));
        assign c   = OW'($signed(t[(8+k)*TW +: TW]));
        assign d   = OW'($signed(t[(12+k)*TW +: TW]));
        assign s03 = a + d;
        assign d03 = a - d;
        assign s12 = b + c;
        assign d12 = b - c;
        assign coef[(0+k)*OW +: OW]  = s03 + s12;
        assign coef[(4+k)*OW +: OW]  = (d03 <<< 1) + d12;
        assign coef[(8+k)*OW +: OW]  = s03 - s12;
        assign coef[(12+k)*OW +: OW] = d03 - (d12 <<< 1);
    end
endmodule
