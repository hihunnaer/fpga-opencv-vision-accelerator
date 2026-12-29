// Simple-dual-port RAM bank: 1 write port, 1 registered read port.
// Written so Yosys synth_ecp5 infers one DP16KD per 1024 x 18 bank.
// Never instantiate a two-write-port RAM (it explodes into LUTs on ECP5).
module sdp_ram #(
    parameter DW = 18,
    parameter AW = 10
) (
    input  wire          clk,
    input  wire          we,
    input  wire [AW-1:0] waddr,
    input  wire [DW-1:0] wdata,
    input  wire          re,
    input  wire [AW-1:0] raddr,
    output reg  [DW-1:0] rdata
);
    reg [DW-1:0] mem [0:(1<<AW)-1];
    always @(posedge clk) begin
        if (we) mem[waddr] <= wdata;
        if (re) rdata <= mem[raddr];
    end
endmodule

