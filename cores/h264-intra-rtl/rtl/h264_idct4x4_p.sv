// h264_idct4x4_p -- same arithmetic as h264_idct4x4 (generated from it by
// tools/gen_idct_p.py) with a register between the horizontal and vertical pass:
// latency 1 cycle from d to r. Equivalence is checked by tb/unit/tq/test_idct4x4_p.py.
// h264_idct4x4: inverse 4x4 core transform, H.264 8.5.12.2 (golden idct4x4):
// horizontal (row) pass, then vertical (column) pass, then r = (h + 32) >> 6.
// ">>" is arithmetic (floor) on negative values.  Combinational.
// d: 16 x signed 16b (raster), r: 16 x signed 12b (raster).
// Widths (exact for EVERY 16-bit input):
//   row pass  e,f : 18b signed (|f| <= 114688 + 32)
//   col pass  g,h : 18b wrap-around (exact h needs 20b, |h| <= 401408, but
//                   r only keeps bits [17:6] of h+32, and every column-pass
//                   operation is add/sub on exact 18b f values (the >>>1 is
//                   applied to the exact f), so mod 2^18 is sufficient)
//   r = low 12 bits of (h+32)>>>6 (the +32 is pre-added to d00, see below) -- exact whenever |r| <= 2047, which always
//   holds when the row-pass outputs f fit int16 (golden RangeCheck):
//   then |h| <= 2^16 + 3*2^14 -> |r| <= 1792.
module h264_idct4x4_p (
    input  logic             clk,
    input  logic [16*16-1:0] d,
    output logic [16*12-1:0] r
);
    localparam int FW = 18;
    localparam int HW = 18;

    logic [16*FW-1:0] f, f_r;
    always_ff @(posedge clk) f_r <= f;    // pipeline register between the two 1-D passes

    for (genvar i = 0; i < 4; i++) begin : g_row
        logic signed [FW-1:0] d0, d1, d2, d3, e0, e1, e2, e3;
        // the +32 rounding offset of (h+32)>>6 is injected into d00 (row 0
        // only): it propagates linearly to every h, exactly like adding it
        // at the end, but keeps every adder 2-input (no LUT carry-save tree)
        if (i == 0) begin : g_rnd
            assign d0 = FW'($signed(d[0 +: 16])) + FW'(32);
        end else begin : g_nrnd
            assign d0 = FW'($signed(d[(4*i+0)*16 +: 16]));
        end
        assign d1 = FW'($signed(d[(4*i+1)*16 +: 16]));
        assign d2 = FW'($signed(d[(4*i+2)*16 +: 16]));
        assign d3 = FW'($signed(d[(4*i+3)*16 +: 16]));
        assign e0 = d0 + d2;
        assign e1 = d0 - d2;
        assign e2 = (d1 >>> 1) - d3;
        assign e3 = d1 + (d3 >>> 1);
        assign f[(4*i+0)*FW +: FW] = e0 + e3;
        assign f[(4*i+1)*FW +: FW] = e1 + e2;
        assign f[(4*i+2)*FW +: FW] = e1 - e2;
        assign f[(4*i+3)*FW +: FW] = e0 - e3;
    end

    for (genvar k = 0; k < 4; k++) begin : g_col
        logic signed [HW-1:0] f0, f1, f2, f3, g0, g1, g2, g3, h0, h1, h2, h3;
        assign f0 = HW'($signed(f_r[(0+k)*FW +: FW]));
        assign f1 = HW'($signed(f_r[(4+k)*FW +: FW]));
        assign f2 = HW'($signed(f_r[(8+k)*FW +: FW]));
        assign f3 = HW'($signed(f_r[(12+k)*FW +: FW]));
        assign g0 = f0 + f2;
        assign g1 = f0 - f2;
        assign g2 = (f1 >>> 1) - f3;
        assign g3 = f1 + (f3 >>> 1);
        assign h0 = g0 + g3;
        assign h1 = g1 + g2;
        assign h2 = g1 - g2;
        assign h3 = g0 - g3;
        assign r[(0+k)*12 +: 12]  = 12'(h0 >>> 6);
        assign r[(4+k)*12 +: 12]  = 12'(h1 >>> 6);
        assign r[(8+k)*12 +: 12]  = 12'(h2 >>> 6);
        assign r[(12+k)*12 +: 12] = 12'(h3 >>> 6);
    end
endmodule
