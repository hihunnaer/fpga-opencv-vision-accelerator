// Shadow register set: `shadow` takes `live` on the latch strobe (frame_guard
// accepting the SOF of a frame, when the pipeline is empty) and holds it
// otherwise.  Reset value = RST.
module shadow_regs #(
    parameter W = 8,
    parameter [W-1:0] RST = {W{1'b0}}
) (
    input  logic         clk,
    input  logic         rst,
    input  logic         latch,
    input  logic [W-1:0] live,
    output logic [W-1:0] shadow
);
    always_ff @(posedge clk) begin
        if (rst)        shadow <= RST;
        else if (latch) shadow <= live;
    end

`ifdef FORMAL
    reg f_init = 1'b1;
    always @(posedge clk) f_init <= 1'b0;
    always @(*) if (f_init) assume (rst);

    reg         f_pv = 1'b0;   // previous cycle was a valid (post-init) cycle
    reg         f_platch, f_prst;
    reg [W-1:0] f_plive, f_pshadow;
    always @(posedge clk) begin
        f_pv      <= !f_init;
        f_platch  <= latch;
        f_prst    <= rst;
        f_plive   <= live;
        f_pshadow <= shadow;
    end
    always @(posedge clk) if (f_pv) begin
        if (f_prst)            assert (shadow == RST);
        else if (f_platch)     assert (shadow == f_plive);
        else                   assert (shadow == f_pshadow);   // only changes on the strobe
    end
`endif
endmodule
