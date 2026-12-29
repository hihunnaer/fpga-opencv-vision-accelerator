//      // verilator_coverage annotation
        // Colour-space conversion, BT.601 full range (== cv2.COLOR_RGB2YCrCb):
        //   Y  = (4899 R + 9617 G + 1868 B + 8192) >> 14
        //   Cr = clip(((R - Y) * 11682 + (128 << 14) + 8192) >> 14, 0, 255)
        //   Cb = clip(((B - Y) *  9241 + (128 << 14) + 8192) >> 14, 0, 255)
        // Output packing (UG934): YCbCr {Cr, Cb, Y}; RGB (mode 1 or bypass) {R, B, G}.
        // Latency 4, advances on ce.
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
            output logic           out_valid,
            output logic [23:0]    out_tdata,
            output logic [SBW-1:0] out_sb
        );
            logic [3:0]     v;
            logic [SBW-1:0] sb1, sb2, sb3;
            logic [23:0]    d1, d2, d3;          // {R,G,B} delay line
            logic [20:0]    pr1, pb1;            // stage 1 products (255*4899, 255*1868 < 2^21)
            logic [21:0]    pg1;                 // 255*9617 = 2452335 needs 22 bits
            logic [7:0]     y2;                  // stage 2 luma
            logic signed [23:0] dcr3, dcb3;      // stage 3 products
            logic [7:0]     y3;
            logic           m1, m2, m3;
        
 7858694     always_ff @(posedge clk) begin
 003531         if (rst)     v <= 4'd0;
 888306         else if (ce) v <= {v[2:0], in_valid};
            end
            assign out_valid = v[3];
        
            /* verilator lint_off UNUSEDSIGNAL */
            logic [22:0] ysum;           // only [21:14] used (>> 14)
            /* verilator lint_on UNUSEDSIGNAL */
            assign ysum = {2'b00, pr1} + {1'b0, pg1} + {2'b00, pb1} + 23'd8192;
        
            logic signed [9:0] dr, db;
            assign dr = $signed({2'b00, d2[23:16]}) - $signed({2'b00, y2});
            assign db = $signed({2'b00, d2[7:0]})   - $signed({2'b00, y2});
        
 13566732     function automatic [7:0] clip8(input logic signed [23:0] p);
                logic signed [24:0] s;
 13566732         s = (p + 25'sd2105344) >>> 14;    // (128 << 14) + 8192
%000000         if (s < 0)          clip8 = 8'd0;
 367285         else if (s > 255)   clip8 = 8'd255;
 13199447         else                clip8 = s[7:0];
            endfunction
        
 7858694     always_ff @(posedge clk) begin
 888406         if (ce) begin
                    // stage 1
 6970288             pr1 <= in_rgb[23:16] * 13'd4899;
 6970288             pg1 <= in_rgb[15:8]  * 14'd9617;
 6970288             pb1 <= in_rgb[7:0]   * 11'd1868;
 6970288             d1  <= in_rgb; sb1 <= in_sb; m1 <= rgb_mode;
                    // stage 2
 6970288             y2  <= ysum[21:14];
 6970288             d2  <= d1; sb2 <= sb1; m2 <= m1;
                    // stage 3
 6970288             dcr3 <= dr * 24'sd11682;
 6970288             dcb3 <= db * 24'sd9241;
 6970288             y3   <= y2;
 6970288             d3   <= d2; sb3 <= sb2; m3 <= m2;
                    // stage 4
 6970288             out_tdata <= m3 ? {d3[23:16], d3[7:0], d3[15:8]} : {clip8(dcr3), clip8(dcb3), y3};
 6970288             out_sb    <= sb3;
                end
            end
        endmodule
        
