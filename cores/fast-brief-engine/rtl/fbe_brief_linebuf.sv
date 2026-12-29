// fbe_brief_linebuf -- pixel-clocked multi-line delay for the BRIEF engine.
//
// N line delays of DW bits each, packed into one simple dual-port RAM of
// width N*DW and depth DEPTH (1 write port, 1 registered read port -> ECP5
// DP16KD).  Addressed by the padded column, so the delay is exactly one
// padded row (Wp pins) whatever the frame width.
//
// The RAM is read one pin AHEAD (raddr = column of the next pin, supplied by
// the parent) and its output is re-registered in rq on the next adv, so the
// outputs are plain flip-flops (no RAM clock-to-out in the consumer's path)
// at no extra latency:
//   after the en cycle of pin p:  dout[0 +: DW]       = din(p)
//                                 dout[k*DW +: DW]    = din(p - k*Wp), k=1..N
// The column of pin p is written one en later (address register), so the
// read and write addresses of one cycle never collide (Wp > 2).
`default_nettype none
module fbe_brief_linebuf #(
  parameter DW    = 8,      // bits per line entry
  parameter N     = 4,      // number of line delays
  parameter DEPTH = 1296,   // >= MAX_W + PADX
  parameter AW    = 11
) (
  input  wire                clk,
  input  wire                en,
  input  wire [AW-1:0]       addr,    // column of the current pin (write side)
  input  wire [AW-1:0]       raddr,   // column of the next pin (read ahead)
  input  wire [DW-1:0]       din,
  output wire [(N+1)*DW-1:0] dout
);
  (* no_rw_check *)
  reg [N*DW-1:0] mem [0:DEPTH-1];

  reg [N*DW-1:0] rd;      // RAM read register: next pin's column, rows above
  reg [N*DW-1:0] rq;      // re-registered: rows p-Wp .. p-N*Wp
  reg [DW-1:0]   din_q;   // row p
  reg [AW-1:0]   addr_q;

  wire [N*DW-1:0] wdata;
  generate
    if (N > 1) begin : g_wd
      assign wdata = {rq[(N-1)*DW-1:0], din_q};
    end else begin : g_wd1
      assign wdata = din_q;
    end
  endgenerate

  // write port (address/data of the previous pin)
  always @(posedge clk) begin
    if (en) mem[addr_q] <= wdata;
  end

  // read port (registered, clock-enabled), one column ahead
  always @(posedge clk) begin
    if (en) rd <= mem[raddr];
  end

  always @(posedge clk) begin
    if (en) begin
      rq     <= rd;
      din_q  <= din;
      addr_q <= addr;
    end
  end

  assign dout = {rq, din_q};
endmodule
`default_nettype wire
