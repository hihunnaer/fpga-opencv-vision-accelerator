// sd_maxpool2 -- 2x2 / stride-2 max pool on uint8 pixel vectors (C channels, raster order).
//
//   even input row : even col -> hold register h = px
//                    odd  col -> line buffer[col/2] = max(h, px)
//   odd  input row : even col -> h = px, issue line-buffer read of [col/2]
//                    odd  col -> out = max(h, px, lb_q)  (one output pixel)
// The line buffer is W/2 x C x 8 bit, simple dual port with a registered read port.
// Input is accepted every clock unless the output register is occupied and not drained.
// Row/col are tracked with own counters (cfg_w x cfg_h = INPUT dims, both even);
// s_sof/s_eol are only checked (simulation assertions).
`default_nettype none
module sd_maxpool2 #(
    parameter int C     = 8,
    parameter int MAX_W = 128
) (
    input  wire           clk,
    input  wire           rst_n,
    input  wire [10:0]    cfg_w,
    input  wire [10:0]    cfg_h,
    input  wire           s_valid,
    output wire           s_ready,
    input  wire [C*8-1:0] s_data,
    input  wire           s_sof,
    input  wire           s_eol,
    output reg            m_valid,
    input  wire           m_ready,
    output reg  [C*8-1:0] m_data,
    output reg            m_sof,
    output reg            m_eol
);
    localparam int LBD = MAX_W / 2;
    localparam int AW  = (LBD > 1) ? $clog2(LBD) : 1;

    reg [10:0] col, row;
    reg [C*8-1:0] h;
    reg [C*8-1:0] lb [0:LBD-1];
    reg [C*8-1:0] lb_q;

    wire odd_row = row[0];
    wire odd_col = col[0];
    wire produce = odd_row && odd_col;
    assign s_ready = !produce || !m_valid || m_ready;
    wire fire    = s_valid && s_ready;
    // v2.3 (timing): registered limits of the quasi-static frame size, as in sd_conv3x3
    reg  [10:0] wm1, hm1;
    always @(posedge clk) begin
        wm1 <= cfg_w - 11'd1;
        hm1 <= cfg_h - 11'd1;
    end
    wire last_col = (col == wm1);
    wire last_row = (row == hm1);
    wire [AW-1:0] addr = AW'(col[10:1]);

    // lane-wise maxima
    reg [C*8-1:0] mx2, mx3;
    integer i;
    always @* begin
        for (i = 0; i < C; i = i + 1) begin
            mx2[8*i +: 8] = (h[8*i +: 8] > s_data[8*i +: 8]) ? h[8*i +: 8] : s_data[8*i +: 8];
            mx3[8*i +: 8] = (lb_q[8*i +: 8] > mx2[8*i +: 8]) ? lb_q[8*i +: 8] : mx2[8*i +: 8];
        end
    end

    // line buffer (simple dual port)
    always @(posedge clk) begin
        if (fire && !odd_row && odd_col) lb[addr] <= mx2;
    end
    always @(posedge clk) begin
        if (fire && odd_row && !odd_col) lb_q <= lb[addr];
    end
    always @(posedge clk) begin
        if (fire && !odd_col) h <= s_data;
    end

    always @(posedge clk) begin
        if (!rst_n) begin
            col <= '0; row <= '0;
            m_valid <= 1'b0; m_sof <= 1'b0; m_eol <= 1'b0; m_data <= '0;
        end else begin
            if (fire) begin
                if (last_col) begin
                    col <= '0;
                    row <= last_row ? 11'd0 : row + 11'd1;
                end else begin
                    col <= col + 11'd1;
                end
            end
            if (fire && produce) begin
                m_valid <= 1'b1;
                m_data  <= mx3;
                m_sof   <= (row == 11'd1) && (col == 11'd1);
                m_eol   <= last_col;
            end else if (m_ready) begin
                m_valid <= 1'b0;
            end
        end
    end

`ifndef SYNTHESIS
    always @(posedge clk) begin
        if (rst_n && fire) begin
            if (s_sof != (row == 0 && col == 0))
                $error("sd_maxpool2: sof mismatch at row %0d col %0d", row, col);
            if (s_eol != last_col)
                $error("sd_maxpool2: eol mismatch at row %0d col %0d", row, col);
        end
    end
`endif
endmodule
`default_nettype wire
