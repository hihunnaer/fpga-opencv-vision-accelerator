// fbe_match_ram -- one reference lane of the Hamming matcher.
//
// Simple dual-port RAM: 1 write port, 1 registered read port (read enable), no
// read-during-write forwarding (the matcher never reads the bank it is writing),
// written as two separate processes so that Yosys synth_ecp5 infers DP16KD.
`default_nettype none

module fbe_match_ram #(
  parameter W  = 256,
  parameter AW = 7
) (
  input  wire          clk,
  input  wire          we,
  input  wire [AW-1:0] waddr,
  input  wire [W-1:0]  wdata,
  input  wire          re,
  input  wire [AW-1:0] raddr,
  output reg  [W-1:0]  rdata
);
  reg [W-1:0] mem [0:(1<<AW)-1];

  always @(posedge clk) begin
    if (we) mem[waddr] <= wdata;
  end

  always @(posedge clk) begin
    if (re) rdata <= mem[raddr];
  end
endmodule

`default_nettype wire
