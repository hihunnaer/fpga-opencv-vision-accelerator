// 32K x 16 single-port buffer from two 16K x 16 SPRAMs (addresses 0..19199 used). Registered read; a write
// cycle does not update the read data.
module spram_pair (
    input  logic        clk,
    input  logic        we,
    input  logic [14:0] addr,
    input  logic [15:0] wd,
    output logic [15:0] rd
);
    logic [15:0] r0, r1;
    logic        sel_q;
    spram16k u0 (.clk(clk), .we(we && !addr[14]), .addr(addr[13:0]), .wd(wd), .rd(r0));
    spram16k u1 (.clk(clk), .we(we && addr[14]), .addr(addr[13:0]), .wd(wd), .rd(r1));
    always_ff @(posedge clk) if (!we) sel_q <= addr[14];
    assign rd = sel_q ? r1 : r0;
endmodule
