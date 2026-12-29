// Colour-space conversion, BT.601 full range (== cv2.COLOR_RGB2YCrCb):
//   Y  = (4899 R + 9617 G + 1868 B + 8192) >> 14
//   Cr = clip(((R - Y) * 11682 + (128 << 14) + 8192) >> 14, 0, 255)
//   Cb = clip(((B - Y) *  9241 + (128 << 14) + 8192) >> 14, 0, 255)
// Output packing (UG934): YCbCr 4:4:4 {Cr, Cb, Y}; RGB (mode 1 or bypass) {R, B, G};
// YCbCr 4:2:2 (mode 2, stretch goal): {8'h00, C, Y} with C = Cb of the even pixel
// on even x and Cr of the preceding even pixel on odd x (BT.601 co-sited chroma,
// UG934: [7:0]=Y, [15:8]=Cb/Cr alternating, starting with Cb).  The x parity is
// tracked from the sideband (SBW >= 3: [1] = SOF, [2] = EOL).
// Latency 5, advances on ce (stage 2b registers R-Y / B-Y before the chroma
// multipliers: timing of the 2 px/clk wrapper).
module csc #(
    parameter SBW = 4
) (
    input  logic           clk,
    input  logic           rst,
    input  logic           ce,
    input  logic           in_valid,
    input  logic [23:0]    in_rgb,      // {R, G, B} u8
    input  logic [SBW-1:0] in_sb,
    input  logic           rgb_mode,    // CSC_MODE==1 or bypass
    input  logic           ycc422,      // CSC_MODE==2 (and not bypass)
    output logic           out_valid,
    output logic [23:0]    out_tdata,
    output logic [SBW-1:0] out_sb,
    // stage-2 luma tap (AE histogram): Y of the input pixel, also in RGB mode
    output logic           luma_valid,
    output logic [7:0]     luma,
    output logic [SBW-1:0] luma_sb
);
    logic [4:0]     v;
    logic [SBW-1:0] sb1, sb2, sb3;
    logic [23:0]    d1, d2, d3;          // {R,G,B} delay line
    logic [20:0]    pr1, pb1;            // stage 1 products (255*4899, 255*1868 < 2^21)
    logic [21:0]    pg1;                 // 255*9617 = 2452335 needs 22 bits
    logic [7:0]     y2;                  // stage 2 luma
    logic signed [23:0] dcr3, dcb3;      // stage 3 products
    logic [7:0]     y3;
    logic           m1, m2, m3;
    logic           h1, h2, h3;          // 4:2:2 mode per stage
    logic           odd_r;               // x parity of the next stage-3 pixel
    logic [7:0]     cr_hold;             // Cr of the last even pixel

    always_ff @(posedge clk) begin
        if (rst)     v <= 5'd0;
        else if (ce) v <= {v[3:0], in_valid};
    end
    logic x_odd3;                        // x parity of the stage-3 pixel
    assign x_odd3 = sb3[1] ? 1'b0 : odd_r;
    always_ff @(posedge clk) begin
        if (rst)               odd_r <= 1'b0;
        else if (ce && v[3])   odd_r <= sb3[2] ? 1'b0 : !x_odd3;   // EOL -> next pixel is x = 0
    end
    assign out_valid = v[4];
    assign luma_valid = v[1];
    assign luma       = y2;
    assign luma_sb    = sb2;

    /* verilator lint_off UNUSEDSIGNAL */
    logic [22:0] ysum;           // only [21:14] used (>> 14)
    /* verilator lint_on UNUSEDSIGNAL */
    assign ysum = {2'b00, pr1} + {1'b0, pg1} + {2'b00, pb1} + 23'd8192;

    logic signed [9:0] dr, db, drb, dbb;
    assign dr = $signed({2'b00, d2[23:16]}) - $signed({2'b00, y2});
    assign db = $signed({2'b00, d2[7:0]})   - $signed({2'b00, y2});
    logic [7:0]     y2b;
    logic [23:0]    d2b;
    logic [SBW-1:0] sb2b;
    logic           m2b, h2b;

    // The lower clip of the reference (clip(.., 0, 255)) can never act:
    // (R-Y) >= -0.701*255 -> (R-Y)*11682 >= -2091078 > -2105344, and
    // (B-Y) >= -0.886*255 -> (B-Y)*9241  >= -2088466 > -2105344, so s >= 0
    // (s == 0 is reached, e.g. R=0, G=B=255: (-179*11682 + 2105344) >> 14 = 0).
    function automatic [7:0] clip8(input logic signed [23:0] p);
        logic signed [24:0] s;
        s = (p + 25'sd2105344) >>> 14;    // (128 << 14) + 8192
        clip8 = (s > 255) ? 8'd255 : s[7:0];
    endfunction

`ifndef SYNTHESIS
    always_ff @(posedge clk) if (!rst && ce && v[4]) begin
        assert (!dcr3[23] || (dcr3 + 24'sd2105344) >= 0);
        assert (!dcb3[23] || (dcb3 + 24'sd2105344) >= 0);
    end
`endif

    always_ff @(posedge clk) begin
        if (ce) begin
            // stage 1
            pr1 <= in_rgb[23:16] * 13'd4899;
            pg1 <= in_rgb[15:8]  * 14'd9617;
            pb1 <= in_rgb[7:0]   * 11'd1868;
            d1  <= in_rgb; sb1 <= in_sb; m1 <= rgb_mode; h1 <= ycc422;
            // stage 2
            y2  <= ysum[21:14];
            d2  <= d1; sb2 <= sb1; m2 <= m1; h2 <= h1;
            // stage 2b
            drb <= dr; dbb <= db; y2b <= y2; d2b <= d2; sb2b <= sb2; m2b <= m2; h2b <= h2;
            // stage 3
            dcr3 <= drb * 24'sd11682;
            dcb3 <= dbb * 24'sd9241;
            y3   <= y2b;
            d3   <= d2b; sb3 <= sb2b; m3 <= m2b; h3 <= h2b;
            // stage 4
            out_tdata <= m3 ? {d3[23:16], d3[7:0], d3[15:8]} :
                         !h3 ? {clip8(dcr3), clip8(dcb3), y3} :
                         (x_odd3 ? {8'd0, cr_hold, y3} : {8'd0, clip8(dcb3), y3});
            if (v[3] && !x_odd3) cr_hold <= clip8(dcr3);
            out_sb    <= sb3;
        end
    end
endmodule
