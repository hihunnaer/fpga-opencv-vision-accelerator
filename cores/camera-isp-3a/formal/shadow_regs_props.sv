// Formal-only wrapper for rtl/shadow_regs.sv (SymbiYosys, Yosys 0.33).
// Port-level properties: the shadow copy changes only on the latch strobe
// (or reset), and after a strobe it equals the live value of that cycle;
// reset loads RST.  A non-trivial RST and an odd width are used so that a
// reset / bit-slicing mistake would show.
//
// Macros:
//   SHADOW_COVER : cover statements only
module shadow_regs_props #(
    parameter W = 13,
    parameter [W-1:0] RST = 13'h0A5C
) (
    input  logic         clk,
    input  logic         rst,
    input  logic         latch,
    input  logic [W-1:0] live
);
    logic [W-1:0] shadow;

    shadow_regs #(.W(W), .RST(RST)) dut (
        .clk(clk), .rst(rst), .latch(latch), .live(live), .shadow(shadow)
    );

    reg f_past_valid;
    initial f_past_valid = 1'b0;
    always @(posedge clk) f_past_valid <= 1'b1;
    always @(*) if (!f_past_valid) assume (rst);

    reg         p_rst, p_latch;
    reg [W-1:0] p_live, p_shadow;
    always @(posedge clk) begin
        p_rst    <= rst;
        p_latch  <= latch;
        p_live   <= live;
        p_shadow <= shadow;
    end

`ifndef SHADOW_COVER
    always @(posedge clk) if (f_past_valid) begin
        if (p_rst)        assert (shadow == RST);        // reset value
        else if (p_latch) assert (shadow == p_live);     // strobe: copy of live
        else              assert (shadow == p_shadow);   // otherwise held
        // shadow only ever changes on the strobe (or reset)
        if (shadow != p_shadow) assert (p_latch || p_rst);
    end
`else
    reg p_pv;
    always @(posedge clk) p_pv <= f_past_valid;
    always @(posedge clk) if (f_past_valid && p_pv && !p_rst) begin
        cover (p_latch && shadow != p_shadow);            // a strobe changes the copy
        cover (!p_latch && live != p_live && shadow != live && !rst);   // live moves, copy held
        cover (p_latch && shadow != RST && shadow == live);
    end
`endif
endmodule
