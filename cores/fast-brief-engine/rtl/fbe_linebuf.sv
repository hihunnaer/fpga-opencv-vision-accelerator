// fbe_linebuf -- generic simple dual-port line buffer (1 write port, 1 read port,
// registered read with read enable).  Infers ECP5 DP16KD / Xilinx BRAM.
//
// Read-during-write to the SAME address returns the old contents (read-first);
// the FAST datapath never does that (write address = previous pin's column).
`default_nettype none
module fbe_linebuf #(
  parameter integer W     = 8,
  parameter integer DEPTH = 1296,
  parameter integer AW    = $clog2(DEPTH)
) (
  input  wire          clk,
  input  wire          we,
  input  wire [AW-1:0] waddr,
  input  wire [W-1:0]  wdata,
  input  wire          re,
  input  wire [AW-1:0] raddr,
  output reg  [W-1:0]  rdata
);
  reg [W-1:0] mem [0:DEPTH-1];

  always @(posedge clk) begin
    if (we) mem[waddr] <= wdata;
    if (re) rdata <= mem[raddr];
  end
endmodule
`default_nettype wire
