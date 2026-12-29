// VGA 640x480@60 timing (800x525 total, negative syncs) + 8-bit luminance test-pattern generator for the iCE40
// demo (rtl/ice40_vga_top.sv). Outputs are registered two cycles after the counters (shape tests, then luminance).
//   sel 0: moving shapes: a bar rectangle, a hollow diamond (blob with a hole), a 4x3 grid of squares, a moving
//          diagonal band (merges and splits with the others), and a dim rectangle below the binarize threshold
//   sel 1: dot lattice, spacing 2 (76,800 one-pixel blobs per frame: stress, see docs/spec_rc.md 7)
//   sel 2: vertical stripes, period 2 (320 runs per row: stress)
//   sel 3: 4x4 blocks on an 8x8 grid scrolling right (4,800 blobs per frame)
module vga_pattern (
    input  logic       clk,
    input  logic       rst,
    input  logic [1:0] sel,
    output logic       o_active,     // pixel in the 640x480 area
    output logic       o_sof,        // first active pixel of a frame
    output logic       o_eof_line,   // last active pixel of the frame
    output logic       o_hsync,      // active low
    output logic       o_vsync,      // active low
    output logic [7:0] o_lum,
    output logic [9:0] o_x,
    output logic [9:0] o_y,
    output logic       o_frame_end   // one cycle at the last counter position of the frame (h=799, v=524)
);
    localparam int H_ACT = 640, H_TOT = 800, H_SS = 656, H_SE = 752;
    localparam int V_ACT = 480, V_TOT = 525, V_SS = 490, V_SE = 492;
    logic [9:0] hc, vc;
    wire        last_h = (hc == 10'(H_TOT - 1));
    wire        last_v = (vc == 10'(V_TOT - 1));
    // per-frame shape positions (bouncing)
    logic [9:0] ax, dx, dy, gx, gy, bo;
    logic       adir, dxdir, dydir, gxdir, gydir, bodir;
    logic [9:0] scroll;

    always_ff @(posedge clk) begin
        if (rst) begin
            hc <= '0; vc <= '0;
            ax <= 10'd20; dx <= 10'd150; dy <= 10'd160; gx <= 10'd40; gy <= 10'd300; bo <= 10'd100;
            adir <= 1'b0; dxdir <= 1'b0; dydir <= 1'b0; gxdir <= 1'b0; gydir <= 1'b0; bodir <= 1'b0;
            scroll <= '0;
        end else begin
            hc <= last_h ? '0 : hc + 1'b1;
            if (last_h) vc <= last_v ? '0 : vc + 1'b1;
            if (last_h && last_v) begin
                scroll <= scroll + 10'd1;
                // rectangle 96x64 at (ax, 40): x in [8, 536]
                if (adir) begin ax <= ax - 10'd4; if (ax <= 10'd12) adir <= 1'b0; end
                else begin ax <= ax + 10'd4; if (ax >= 10'd532) adir <= 1'b1; end
                // diamond, centre (dx, dy), radius 50: dx in [60, 580], dy in [120, 420]
                if (dxdir) begin dx <= dx - 10'd3; if (dx <= 10'd63) dxdir <= 1'b0; end
                else begin dx <= dx + 10'd3; if (dx >= 10'd577) dxdir <= 1'b1; end
                if (dydir) begin dy <= dy - 10'd2; if (dy <= 10'd122) dydir <= 1'b0; end
                else begin dy <= dy + 10'd2; if (dy >= 10'd418) dydir <= 1'b1; end
                // grid of 4x3 squares 20x20 on a 32 px pitch at (gx, gy): gx in [4, 504], gy in [250, 380]
                if (gxdir) begin gx <= gx - 10'd2; if (gx <= 10'd6) gxdir <= 1'b0; end
                else begin gx <= gx + 10'd2; if (gx >= 10'd502) gxdir <= 1'b1; end
                if (gydir) begin gy <= gy - 10'd1; if (gy <= 10'd251) gydir <= 1'b0; end
                else begin gy <= gy + 10'd1; if (gy >= 10'd379) gydir <= 1'b1; end
                // diagonal band offset: bo in [0, 560]
                if (bodir) begin bo <= bo - 10'd5; if (bo <= 10'd5) bodir <= 1'b0; end
                else begin bo <= bo + 10'd5; if (bo >= 10'd555) bodir <= 1'b1; end
            end
        end
    end

    // ---------------------------------------------------------------- shapes (combinational on hc, vc)
    wire        act = (hc < 10'(H_ACT)) && (vc < 10'(V_ACT));
    wire [10:0] ddx = (hc >= dx) ? {1'b0, hc - dx} : {1'b0, dx - hc};
    wire [10:0] ddy = (vc >= dy) ? {1'b0, vc - dy} : {1'b0, dy - vc};
    wire        s_rect = (hc >= ax) && (hc < ax + 10'd96) && (vc >= 10'd40) && (vc < 10'd104);
    wire [9:0]  rgx = hc - gx, rgy = vc - gy;
    wire        s_grid = (hc >= gx) && (vc >= gy) && (rgx[9:5] < 5'd4) && (rgy[9:5] < 5'd3) &&
                         (rgx[4:0] < 5'd20) && (rgy[4:0] < 5'd20);
    wire [10:0] diag = {1'b0, hc} + 11'd200 - {1'b0, vc};     // x - y + 200
    wire        s_band = (vc >= 10'd200) && (vc < 10'd290) && (diag >= {1'b0, bo}) && (diag < {1'b0, bo} + 11'd10);
    wire        s_dim  = (hc >= 10'd480) && (hc < 10'd600) && (vc >= 10'd400) && (vc < 10'd460);
    wire [2:0]  sx = hc[2:0] + scroll[2:0];
    // stage A: shape tests (registered); stage B: |dx|+|dy| compare + luminance (outputs)
    logic       a_act, a_sof, a_eofl, a_hs, a_vs, a_fend, a_rect, a_grid, a_band, a_dim, a_lat, a_str, a_blk;
    logic [10:0] a_ddx, a_ddy;
    logic [9:0] a_x, a_y;
    logic [1:0] sel_q, a_sel;
    wire  [10:0] l1 = a_ddx + a_ddy;
    wire        s_diam = (l1 < 11'd50) && (l1 >= 11'd20);
    logic [7:0] lum;
    always_comb begin
        case (a_sel)
            2'd0: begin
                lum = 8'd16;
                if (a_dim) lum = 8'd100;                     // below THRESH: not a blob
                if (a_band) lum = 8'd180;
                if (a_grid) lum = 8'd200;
                if (s_diam) lum = 8'd220;
                if (a_rect) lum = 8'd240;
            end
            2'd1: lum = a_lat ? 8'd230 : 8'd16;
            2'd2: lum = a_str ? 8'd230 : 8'd16;
            default: lum = a_blk ? 8'd230 : 8'd16;
        endcase
    end

    always_ff @(posedge clk) begin
        if (rst) begin
            sel_q <= '0; a_sel <= '0;
            a_act <= 1'b0; a_sof <= 1'b0; a_eofl <= 1'b0; a_hs <= 1'b1; a_vs <= 1'b1; a_fend <= 1'b0;
            a_rect <= 1'b0; a_grid <= 1'b0; a_band <= 1'b0; a_dim <= 1'b0; a_lat <= 1'b0; a_str <= 1'b0;
            a_blk <= 1'b0; a_ddx <= '0; a_ddy <= '0; a_x <= '0; a_y <= '0;
            o_active <= 1'b0; o_sof <= 1'b0; o_eof_line <= 1'b0; o_hsync <= 1'b1; o_vsync <= 1'b1; o_lum <= '0;
            o_x <= '0; o_y <= '0; o_frame_end <= 1'b0;
        end else begin
            // the pattern select changes only at a frame boundary
            if (last_h && last_v) sel_q <= sel;
            a_sel  <= sel_q;
            a_act  <= act;
            a_sof  <= (hc == '0) && (vc == '0);
            a_eofl <= (hc == 10'(H_ACT - 1)) && (vc == 10'(V_ACT - 1));
            a_hs   <= !((hc >= 10'(H_SS)) && (hc < 10'(H_SE)));
            a_vs   <= !((vc >= 10'(V_SS)) && (vc < 10'(V_SE)));
            a_fend <= last_h && last_v;
            a_rect <= s_rect; a_grid <= s_grid; a_band <= s_band; a_dim <= s_dim;
            a_lat  <= !hc[0] && !vc[0];
            a_str  <= !hc[0];
            a_blk  <= (sx < 3'd4) && (vc[2:0] < 3'd4);
            a_ddx  <= ddx; a_ddy <= ddy;
            a_x    <= hc; a_y <= vc;
            o_active    <= a_act;
            o_sof       <= a_sof;
            o_eof_line  <= a_eofl;
            o_hsync     <= a_hs;
            o_vsync     <= a_vs;
            o_lum       <= a_act ? lum : 8'd0;
            o_x         <= a_x;
            o_y         <= a_y;
            o_frame_end <= a_fend;
        end
    end
endmodule
