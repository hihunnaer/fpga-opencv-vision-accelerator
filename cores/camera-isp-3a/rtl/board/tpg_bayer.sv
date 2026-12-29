// RAW12 RGGB test-pattern source for the ULX3S demo (stretch goal).
// Frame f (counter mod 160), pixel (x, y), xs = (x + 4 f) mod 640:
//   y <  240 : 8 colour bars (xs / 80): W Y C G M R B K, channel level 3000 or 200
//   y >= 240 : grey ramp, every channel 6 * xs
//   raw = level of the CFA channel at (y[0], x[0]) (RGGB) + 64 (black level)
// Streams one 640x480 frame per `start` pulse (AXI4-Stream, TUSER = SOF, TLAST = EOL).
// Model: tb/board/tmds_decode.py::tpg().
module tpg_bayer (
    input  logic        clk,
    input  logic        rst,
    input  logic        start,
    output logic        busy,
    output logic [15:0] tdata,
    output logic        tuser,
    output logic        tlast,
    output logic        tvalid,
    input  logic        tready
);
    logic [9:0] x, y;
    logic [7:0] f;
    logic [9:0] xs;
    logic [10:0] xsum;
    assign xsum = {1'b0, x} + {1'b0, f, 2'b00};
    /* verilator lint_off UNUSEDSIGNAL */
    logic [10:0] xdiff;               // [10] is 0 whenever it is used (xsum >= 640)
    /* verilator lint_on UNUSEDSIGNAL */
    assign xdiff = xsum - 11'd640;
    assign xs   = (xsum >= 11'd640) ? xdiff[9:0] : xsum[9:0];

    logic [2:0] bar;
    always_comb begin
        if      (xs < 10'd80)  bar = 3'd0;
        else if (xs < 10'd160) bar = 3'd1;
        else if (xs < 10'd240) bar = 3'd2;
        else if (xs < 10'd320) bar = 3'd3;
        else if (xs < 10'd400) bar = 3'd4;
        else if (xs < 10'd480) bar = 3'd5;
        else if (xs < 10'd560) bar = 3'd6;
        else                   bar = 3'd7;
    end
    logic [2:0] rgb;   // {R, G, B} on/off per bar: W Y C G M R B K
    always_comb begin
        case (bar)
            3'd0: rgb = 3'b111; 3'd1: rgb = 3'b110; 3'd2: rgb = 3'b011; 3'd3: rgb = 3'b010;
            3'd4: rgb = 3'b101; 3'd5: rgb = 3'b100; 3'd6: rgb = 3'b001; default: rgb = 3'b000;
        endcase
    end
    logic [1:0] ch;    // 0 R, 1 G, 2 B
    assign ch = (!y[0] && !x[0]) ? 2'd0 : (y[0] && x[0]) ? 2'd2 : 2'd1;
    logic on;
    assign on = (ch == 2'd0) ? rgb[2] : (ch == 2'd1) ? rgb[1] : rgb[0];
    logic [11:0] lvl;
    assign lvl = (y < 10'd240) ? (on ? 12'd3000 : 12'd200) : ({2'b00, xs} << 2) + ({2'b00, xs} << 1);

    assign tdata  = {4'd0, lvl + 12'd64};
    assign tuser  = (x == 10'd0) && (y == 10'd0);
    assign tlast  = (x == 10'd639);
    assign tvalid = busy;

    always_ff @(posedge clk) begin
        if (rst) begin
            busy <= 1'b0; x <= '0; y <= '0; f <= '0;
        end else if (!busy) begin
            if (start) begin busy <= 1'b1; x <= '0; y <= '0; end
        end else if (tready) begin
            if (x == 10'd639) begin
                x <= '0;
                if (y == 10'd479) begin y <= '0; busy <= 1'b0; f <= (f == 8'd159) ? 8'd0 : f + 8'd1; end
                else y <= y + 10'd1;
            end else x <= x + 10'd1;
        end
    end
endmodule
