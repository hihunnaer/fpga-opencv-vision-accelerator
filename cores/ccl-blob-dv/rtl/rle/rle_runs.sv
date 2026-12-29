// rle_runs.sv -- run extractor, 2 pixels per clock (docs/spec_rle.md 3).
// Input: binarized beats {b0 at x, b1 at x+1, eol, eof, abort} (b1 already forced to 0 when it lies outside an
// odd-width row). Output: at most one run entry per beat, pushed straight into the run FIFO:
//   {abort, eof, eor, extra, rv, s, e, sx, sy}
//   rv     a run [s, e] of the current row completed in this beat (sx = sum of x, sy = sum of y over its pixels)
//   extra  a second run completed in the same beat: only possible as the single pixel x+1 = W-1 at the end of
//          a row whose previous run ended at x-1 (pattern ..1 | 0 1 EOL); the labeller builds it from cfg_w and y
//   eor    end of row (every EOL beat pushes an entry, also when no run completes)
//   eof    end of frame (with eor);  abort: the frame is dropped (no other field valid)
// A beat is accepted only when the FIFO has space (i_ready = o_ready), whether or not it pushes an entry.
module rle_runs #(
    parameter int MAX_W = 1024
) (
    input  logic        clk,
    input  logic        rst,
    input  logic        i_valid,
    output logic        i_ready,
    input  logic        i_b0,
    input  logic        i_b1,
    input  logic        i_eol,
    input  logic        i_eof,
    input  logic        i_abort,
    output logic        o_valid,
    input  logic        o_ready,
    output logic [5 + 6*$clog2(MAX_W) - 1:0] o_data
);
    localparam int XB = $clog2(MAX_W);
    localparam int RS = 2 * XB;   // a run lies in one row: sum x < MAX_W^2/2, sum y < MAX_W^2

    logic          r;             // a run is open (it contains the previous pixel)
    logic [XB-1:0] rs, x, y;      // open run start; x = position of b0; y = row
    logic [RS-1:0] rsx, rsy;      // sums of the open run so far

    wire a = i_b0;
    wire b = i_b1;
    wire c1 = r && !a;            // open run ends at x-1
    wire c2 = a && !b;            // run through a ends at x
    wire c3 = b && i_eol;         // run through b ends at x+1 = W-1 (end of row)
    wire [XB-1:0] x1  = x + 1'b1;
    wire [RS-1:0] xr  = {{(RS-XB){1'b0}}, x};
    wire [RS-1:0] x1r = {{(RS-XB){1'b0}}, x1};
    wire [RS-1:0] yr  = {{(RS-XB){1'b0}}, y};
    // run through a (valid when a): start and sums including pixel x
    wire [XB-1:0] s_a  = r ? rs : x;
    wire [RS-1:0] sx_a = (r ? rsx : '0) + xr;
    wire [RS-1:0] sy_a = (r ? rsy : '0) + yr;
    // run through b (valid when b): continues the run through a, or starts at x+1
    wire [XB-1:0] s_b  = a ? s_a : x1;
    wire [RS-1:0] sx_b = (a ? sx_a : '0) + x1r;
    wire [RS-1:0] sy_b = (a ? sy_a : '0) + yr;

    logic [XB-1:0] o_s, o_e;
    logic [RS-1:0] o_sx, o_sy;
    always_comb begin
        if (c1) begin
            o_s = rs; o_e = x - 1'b1; o_sx = rsx; o_sy = rsy;
        end else if (c2) begin
            o_s = s_a; o_e = x; o_sx = sx_a; o_sy = sy_a;
        end else begin   // c3 (or nothing)
            o_s = s_b; o_e = x1; o_sx = sx_b; o_sy = sy_b;
        end
    end
    wire rv    = !i_abort && (c1 || c2 || c3);
    wire extra = !i_abort && c1 && c3;
    assign o_valid = i_valid && (i_abort || rv || i_eol);
    assign o_data  = {i_abort, i_eof && !i_abort, i_eol && !i_abort, extra, rv, o_s, o_e, o_sx, o_sy};
    assign i_ready = o_ready;

    always_ff @(posedge clk) begin
        if (rst) begin
            r <= 1'b0; rs <= '0; rsx <= '0; rsy <= '0; x <= '0; y <= '0;
        end else if (i_valid && o_ready) begin
            if (i_abort) begin
                r <= 1'b0; x <= '0; y <= '0;
            end else begin
                r <= b && !i_eol;
                rs <= s_b; rsx <= sx_b; rsy <= sy_b;   // only meaningful while r
                if (i_eol) begin
                    x <= '0;
                    y <= i_eof ? '0 : y + 1'b1;
                end else x <= x + XB'(2);
            end
        end
    end
endmodule
