// Simple dual-port RAM for the front-end MB-row buffers.
// 1 write port, 1 read port, registered read data (1-cycle latency).
// Written so that Yosys synth_ecp5 infers DP16KD block RAM.
// Read-during-write to the same address returns the OLD data (don't care
// for the front-end: it never reads a location in the cycle it writes it).
module h264_fe_sdpram #(
    parameter int DW = 32,
    parameter int AW = 10
) (
    input  logic          clk,
    input  logic          we,
    input  logic [AW-1:0] waddr,
    input  logic [DW-1:0] wdata,
    input  logic [AW-1:0] raddr,
    output logic [DW-1:0] rdata
);
    logic [DW-1:0] mem [0:(1<<AW)-1];

    always_ff @(posedge clk) begin
        if (we) mem[waddr] <= wdata;
    end

    always_ff @(posedge clk) begin
        rdata <= mem[raddr];
    end
endmodule
