// sd_ram_sdp -- simple dual-port RAM: 1 write port, 1 registered read port (separate addresses).
//
// * rdata is updated only when re=1 (it holds otherwise), 1 cycle read latency.
// * Read and write of the SAME address in the same cycle returns undefined data on hardware
//   (old data in simulation); all users in streamdet guarantee this never happens.
// * STYLE: 0 = let the synthesis tool choose, 1 = block RAM (ECP5 DP16KD),
//          2 = distributed LUT-RAM (ECP5 TRELLIS_DPR16X4).
// Only 1W/1R memories are used anywhere in the design (true dual-port blows up on ECP5).
`default_nettype none
module sd_ram_sdp #(
    parameter int DW    = 8,
    parameter int DEPTH = 16,
    parameter int AW    = (DEPTH > 1) ? $clog2(DEPTH) : 1,
    parameter int STYLE = 0
) (
    input  wire          clk,
    input  wire          we,
    input  wire [AW-1:0] waddr,
    input  wire [DW-1:0] wdata,
    input  wire          re,
    input  wire [AW-1:0] raddr,
    output reg  [DW-1:0] rdata
);
    generate
        if (STYLE == 1) begin : g_block
            (* ram_style = "block" *) reg [DW-1:0] mem [0:DEPTH-1];
            always @(posedge clk) begin
                if (we) mem[waddr] <= wdata;
                if (re) rdata <= mem[raddr];
            end
        end else if (STYLE == 2) begin : g_dist
            (* ram_style = "distributed" *) reg [DW-1:0] mem [0:DEPTH-1];
            always @(posedge clk) begin
                if (we) mem[waddr] <= wdata;
                if (re) rdata <= mem[raddr];
            end
        end else begin : g_auto
            reg [DW-1:0] mem [0:DEPTH-1];
            always @(posedge clk) begin
                if (we) mem[waddr] <= wdata;
                if (re) rdata <= mem[raddr];
            end
        end
    endgenerate
endmodule
`default_nettype wire
