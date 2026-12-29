// Two-entry register FIFO. Both handshakes are decodes of registered state, so it cuts every
// combinational path between its two sides.
module axis_fifo2 #(
    parameter DW = 18
) (
    input  wire          clk,
    input  wire          rst,
    input  wire          push,       // only when `room`
    input  wire [DW-1:0] din,
    output wire          room,       // at least one free entry
    output wire          valid,
    input  wire          pop,        // ignored when !valid
    output wire [DW-1:0] dout
);
    reg [1:0]    cnt;
    reg [DW-1:0] e0, e1;
    assign room  = (cnt != 2'd2);
    assign valid = (cnt != 2'd0);
    assign dout  = e0;
    wire do_pop = pop && valid;
    always @(posedge clk) begin
        if (rst) cnt <= 2'd0;
        else     cnt <= cnt + {1'b0, push} - {1'b0, do_pop};
        if (do_pop) e0 <= e1;
        if (push) begin
            if (cnt == 2'd0 || (cnt == 2'd1 && do_pop)) e0 <= din;
            else e1 <= din;
        end
    end
endmodule
