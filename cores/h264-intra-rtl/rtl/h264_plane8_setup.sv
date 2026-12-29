// h264_plane8_setup: 8x8 chroma plane prediction parameters (golden pred_chroma8):
//   H = sum_{x=0..3} (x+1) * (top[4+x] - (x<3 ? top[2-x] : tl))
//   V = sum_{y=0..3} (y+1) * (left[4+y] - (y<3 ? left[2-y] : tl))
//   a = 16 * (left[7] + top[7]);  b = (34*H + 32) >> 6;  c = (34*V + 32) >> 6
// Combinational, constant multiplies as explicit shift-add (no DSP).
// Widths: diffs 9b signed; |(x+1)*d| <= 1020 -> 11b; |H|,|V| <= 10*255 = 2550
//         -> 13b signed; 34H+32 <= 86732 -> 18b signed; |b|,|c| <= 1355 -> 12b
//         signed out; a <= 8160 (13b), output 14b unsigned (zero-extended).
module h264_plane8_setup (
    // top[3] / left[3] (sample index 3) are not used by the plane formula
    /* verilator lint_off UNUSEDSIGNAL */
    input  logic [8*8-1:0] top,
    input  logic [8*8-1:0] left,
    /* verilator lint_on UNUSEDSIGNAL */
    input  logic [7:0]     tl,
    output logic [13:0]    a,
    output logic signed [11:0] b,
    output logic signed [11:0] c
);
    logic [2*13-1:0] sums;      // [0] = H, [1] = V

    for (genvar e = 0; e < 2; e++) begin : g_edge
        /* verilator lint_off UNUSEDSIGNAL */   // sample 3 unused (see ports)
        logic [8*8-1:0] p;
        /* verilator lint_on UNUSEDSIGNAL */
        assign p = (e == 0) ? top : left;

        logic signed [8:0] d0, d1, d2, d3;
        assign d0 = $signed({1'b0, p[4*8 +: 8]}) - $signed({1'b0, p[2*8 +: 8]});
        assign d1 = $signed({1'b0, p[5*8 +: 8]}) - $signed({1'b0, p[1*8 +: 8]});
        assign d2 = $signed({1'b0, p[6*8 +: 8]}) - $signed({1'b0, p[0*8 +: 8]});
        assign d3 = $signed({1'b0, p[7*8 +: 8]}) - $signed({1'b0, tl});

        logic signed [10:0] w1, w2, w3, w4;
        assign w1 = 11'(d0);
        assign w2 = 11'(d1) <<< 1;
        assign w3 = 11'(d2) + (11'(d2) <<< 1);
        assign w4 = 11'(d3) <<< 2;

        logic signed [12:0] s01, s23;
        assign s01 = 13'(w1) + 13'(w2);
        assign s23 = 13'(w3) + 13'(w4);
        assign sums[e*13 +: 13] = s01 + s23;
    end

    logic signed [17:0] h34, v34;
    assign h34 = (18'($signed(sums[0 +: 13])) <<< 5) + (18'($signed(sums[0 +: 13])) <<< 1) + 18'sd32;
    assign v34 = (18'($signed(sums[13 +: 13])) <<< 5) + (18'($signed(sums[13 +: 13])) <<< 1) + 18'sd32;
    assign b   = 12'(h34 >>> 6);
    assign c   = 12'(v34 >>> 6);
    assign a   = {1'b0, ({1'b0, left[7*8 +: 8]} + {1'b0, top[7*8 +: 8]}), 4'b0000};
endmodule
