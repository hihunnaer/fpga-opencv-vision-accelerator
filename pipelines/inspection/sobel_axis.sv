// 8-bit AXI video. Hold the dimensions constant until the output frame drains.
// One synthetic column/row flushes the right/bottom border, including on stalls.
module sobel_axis (
    input wire clk, rst,
    input wire [10:0] width, height,
    input wire [7:0] s_data,
    input wire s_valid, s_user, s_last,
    output wire s_ready,
    output reg [7:0] m_data,
    output reg m_valid, m_user, m_last,
    input wire m_ready,
    output reg framing_error
);
    reg [10:0] x, y;
    wire pad = x == width || y == height;
    wire advance = !m_valid || m_ready;
    assign s_ready = advance && !pad && !framing_error;
    wire step = advance && !framing_error && (pad || s_valid);
    wire real_pixel = step && !pad;
    wire first = x == 0 && y == 0;
    wire eol = x == width-1;
    // Read-before-write line RAM. No array reset, the first two rows are masked.
    reg [7:0] line0 [0:1023];
    reg [7:0] line1 [0:1023];
    wire [9:0] col = x[9:0];
    wire [7:0] u = line1[col], v = line0[col], w = s_data;
    always @(posedge clk) begin
        if (real_pixel) begin
            line0[col] <= w;
            line1[col] <= v;
        end
    end
    reg [7:0] a,b,d,e,g,h;
    function automatic [9:0] sum3(input [7:0] p, q, r);
        sum3 = {2'b0,p} + {1'b0,q,1'b0} + {2'b0,r};
    endfunction
    function automatic [9:0] diff(input [9:0] p, q);
        diff = (p >= q) ? p-q : q-p;
    endfunction
    // Pipeline the weighted sums and absolute differences. A blocked sink
    // freezes RAM addressing, window contents and all sidebands together.
    reg [9:0] col_r, col_l, row_b, row_t, gx, gy;
    reg [1:0] val, user_bit, last_bit, zero;
    wire [10:0] mag = {1'b0,gx} + {1'b0,gy};
    wire border = x == 1 || x == width || y == 1 || y == height;
    always @(posedge clk) begin
        if (rst) begin
            x <= 0; y <= 0; framing_error <= 0; m_valid <= 0;
            val <= 0; user_bit <= 0; last_bit <= 0; zero <= 0;
            m_user <= 0; m_last <= 0; m_data <= 0;
        end else if (advance) begin
            val <= {val[0],step && x != 0 && y != 0};
            user_bit <= {user_bit[0],x == 1 && y == 1};
            last_bit <= {last_bit[0],x == width};
            zero <= {zero[0],border};
            col_r <= sum3(u,v,w); col_l <= sum3(a,d,g);
            row_b <= sum3(g,h,w); row_t <= sum3(a,b,u);
            gx <= diff(col_r,col_l); gy <= diff(row_b,row_t);
            m_valid <= val[1];
            m_user <= user_bit[1]; m_last <= last_bit[1];
            m_data <= zero[1] ? 0 : (|mag[10:8] ? 8'hff : mag[7:0]);
            if (step) begin
                if (!pad && ((first != s_user) || (eol != s_last)))
                    framing_error <= 1;
                a <= b; b <= u; d <= e; e <= v; g <= h; h <= w;
                if (x == width) begin
                    x <= 0;
                    y <= y == height ? 0 : y + 1;
                end else x <= x + 1;
            end
        end
    end
endmodule
