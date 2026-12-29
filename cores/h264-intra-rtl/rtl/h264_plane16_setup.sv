// h264_plane16_setup: Intra16x16 plane prediction parameters (golden pred_luma16):
//   H = sum_{x=0..7} (x+1) * (top[8+x] - (x<7 ? top[6-x] : tl))
//   V = sum_{y=0..7} (y+1) * (left[8+y] - (y<7 ? left[6-y] : tl))
//   a = 16 * (left[15] + top[15]);  b = (5*H + 32) >> 6;  c = (5*V + 32) >> 6
// Combinational, constant multiplies as explicit shift-add (yosys would map
// "diff * const" onto MULT18X18D otherwise).
// Widths: diffs 9b signed; weighted terms |(x+1)*d| <= 2040 -> 13b;
//         |H|,|V| <= 36*255 = 9180 -> 15b signed (tree in 15b);
//         5H+32 <= 45932 -> 17b signed; |b|,|c| <= 717 (11b) -> 12b out;
//         a <= 8160 (13b), output 15b unsigned (zero-extended).
module h264_plane16_setup (
    // top[7] / left[7] (sample index 7) are not used by the plane formula
    /* verilator lint_off UNUSEDSIGNAL */
    input  logic [16*8-1:0] top,
    input  logic [16*8-1:0] left,
    /* verilator lint_on UNUSEDSIGNAL */
    input  logic [7:0]      tl,
    output logic [14:0]     a,
    output logic signed [11:0] b,
    output logic signed [11:0] c
);
    logic [2*15-1:0] sums;      // [0] = H, [1] = V

    for (genvar e = 0; e < 2; e++) begin : g_edge
        /* verilator lint_off UNUSEDSIGNAL */   // sample 7 unused (see ports)
        logic [16*8-1:0] p;
        /* verilator lint_on UNUSEDSIGNAL */
        assign p = (e == 0) ? top : left;

        logic signed [8:0] d0, d1, d2, d3, d4, d5, d6, d7;
        assign d0 = $signed({1'b0, p[ 8*8 +: 8]}) - $signed({1'b0, p[6*8 +: 8]});
        assign d1 = $signed({1'b0, p[ 9*8 +: 8]}) - $signed({1'b0, p[5*8 +: 8]});
        assign d2 = $signed({1'b0, p[10*8 +: 8]}) - $signed({1'b0, p[4*8 +: 8]});
        assign d3 = $signed({1'b0, p[11*8 +: 8]}) - $signed({1'b0, p[3*8 +: 8]});
        assign d4 = $signed({1'b0, p[12*8 +: 8]}) - $signed({1'b0, p[2*8 +: 8]});
        assign d5 = $signed({1'b0, p[13*8 +: 8]}) - $signed({1'b0, p[1*8 +: 8]});
        assign d6 = $signed({1'b0, p[14*8 +: 8]}) - $signed({1'b0, p[0*8 +: 8]});
        assign d7 = $signed({1'b0, p[15*8 +: 8]}) - $signed({1'b0, tl});

        // (x+1)*d[x], 13b signed.
        logic signed [12:0] w1, w2, w3, w4, w5, w6, w7, w8;
        assign w1 = 13'(d0);
        assign w2 = 13'(d1) <<< 1;
        assign w3 = 13'(d2) + (13'(d2) <<< 1);
        assign w4 = 13'(d3) <<< 2;
        assign w5 = 13'(d4) + (13'(d4) <<< 2);
        assign w6 = (13'(d5) <<< 1) + (13'(d5) <<< 2);
        assign w7 = (13'(d6) <<< 3) - 13'(d6);
        assign w8 = 13'(d7) <<< 3;

        logic signed [14:0] s01, s23, s45, s67, s03, s47;
        assign s01 = 15'(w1) + 15'(w2);
        assign s23 = 15'(w3) + 15'(w4);
        assign s45 = 15'(w5) + 15'(w6);
        assign s67 = 15'(w7) + 15'(w8);
        assign s03 = s01 + s23;
        assign s47 = s45 + s67;
        assign sums[e*15 +: 15] = s03 + s47;
    end

    logic signed [16:0] h5, v5;
    assign h5 = 17'($signed(sums[0 +: 15])) + (17'($signed(sums[0 +: 15])) <<< 2) + 17'sd32;
    assign v5 = 17'($signed(sums[15 +: 15])) + (17'($signed(sums[15 +: 15])) <<< 2) + 17'sd32;
    assign b  = 12'(h5 >>> 6);
    assign c  = 12'(v5 >>> 6);
    assign a  = {2'b00, ({1'b0, left[15*8 +: 8]} + {1'b0, top[15*8 +: 8]}), 4'b0000};
endmodule
