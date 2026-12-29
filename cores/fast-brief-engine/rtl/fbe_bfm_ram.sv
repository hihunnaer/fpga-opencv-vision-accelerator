// fbe_bfm_ram -- simple dual-port RAM for the v3 matcher (fbe_bfm): 1 write port, 1 registered read
// port with read enable, no read-during-write forwarding (a read of the address written in the same
// clock returns the old word). Two separate processes so that Yosys synth_ecp5 infers DP16KD
// (or distributed RAM for small instances). Same structure as v1 fbe_match_ram (kept separate so
// that v1 files stay untouched).
`default_nettype none

module fbe_bfm_ram #(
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
