// h264_hadamard4x4 #(IW, OW): 4x4 Hadamard (golden hadamard4x4), no shift.
// Combinational.  x: 16 x signed IW (raster), y: 16 x signed OW (raster).
// Internally exact at IW+4 bits (each 1-D pass adds 2 bits); the output is the
// exact result sign-extended (OW > IW+4) or its low OW bits (OW < IW+4,
// modular -- fine for users that only need low bits).
// Typical use: luma DC forward IW=13 (|W00| <= 4080), OW=18 (|y| <= 65280);
//              luma DC inverse  IW=16, OW=20 (|y| <= 16*32768).
module h264_hadamard4x4 #(
    parameter int IW = 16,
    parameter int OW = 20
) (
    input  logic [16*IW-1:0] x,
    output logic [16*OW-1:0] y
);
    localparam int TW = IW + 2;
    localparam int YW = IW + 4;
    localparam int CW = (OW > YW) ? OW : YW;   // column-pass width

    logic [16*TW-1:0] t;

    for (genvar r = 0; r < 4; r++) begin : g_h
        // butterflies (every intermediate has fanout 2, so yosys keeps
        // them as CCU2C adders instead of a LUT carry-save tree)
        logic signed [TW-1:0] a, b, c, d, p, q, m, n;
        assign a = TW'($signed(x[(4*r+0)*IW +: IW]));
        assign b = TW'($signed(x[(4*r+1)*IW +: IW]));
        assign c = TW'($signed(x[(4*r+2)*IW +: IW]));
        assign d = TW'($signed(x[(4*r+3)*IW +: IW]));
        assign p = a + b;
        assign q = c + d;
        assign m = a - b;
        assign n = c - d;
        assign t[(4*r+0)*TW +: TW] = p + q;     // a+b+c+d
        assign t[(4*r+1)*TW +: TW] = p - q;     // a+b-c-d
        assign t[(4*r+2)*TW +: TW] = m - n;     // a-b-c+d
        assign t[(4*r+3)*TW +: TW] = m + n;     // a-b+c-d
    end

    for (genvar k = 0; k < 4; k++) begin : g_v
        logic signed [CW-1:0] a, b, c, d, p, q, m, n;
        assign a = CW'($signed(t[(0+k)*TW +: TW]));
        assign b = CW'($signed(t[(4+k)*TW +: TW]));
        assign c = CW'($signed(t[(8+k)*TW +: TW]));
        assign d = CW'($signed(t[(12+k)*TW +: TW]));
        assign p = a + b;
        assign q = c + d;
        assign m = a - b;
        assign n = c - d;
        // exact at CW >= IW+4 bits; OW < IW+4 keeps the low OW bits
        assign y[(0+k)*OW +: OW]  = OW'(p + q);
        assign y[(4+k)*OW +: OW]  = OW'(p - q);
        assign y[(8+k)*OW +: OW]  = OW'(m - n);
        assign y[(12+k)*OW +: OW] = OW'(m + n);
    end
endmodule
