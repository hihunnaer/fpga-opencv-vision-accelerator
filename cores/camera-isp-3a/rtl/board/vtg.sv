// 640x480 @ 60 Hz video timing (25.175 MHz nominal; 25 MHz on the ULX3S oscillator):
// 800 x 525 total; hsync 96 (after 16 front porch), back porch 48; vsync 2 lines
// (after 10 front porch), back porch 33.  Sync polarity negative (VGA mode).
module vtg (
    input  logic       clk,
    input  logic       rst,
    output logic [9:0] x,            // 0..799
    output logic [9:0] y,            // 0..524
    output logic       de,           // active 640 x 480
    output logic       hs_n,
    output logic       vs_n,
    output logic       frame_start   // one pulse at (0, 0): start of an active frame
);
    always_ff @(posedge clk) begin
        if (rst) begin
            x <= '0; y <= '0;
        end else if (x == 10'd799) begin
            x <= '0;
            y <= (y == 10'd524) ? 10'd0 : y + 10'd1;
        end else begin
            x <= x + 10'd1;
        end
    end
    assign de   = (x < 10'd640) && (y < 10'd480);
    assign hs_n = !((x >= 10'd656) && (x < 10'd752));
    assign vs_n = !((y >= 10'd490) && (y < 10'd492));
    assign frame_start = (x == 10'd0) && (y == 10'd0);
endmodule
