// fbe_orb_lb -- 35-line raw line buffer of one pyramid level for fbe_orb_desc.
//
// One simple dual-port RAM (1 write port, 1 registered read port -> ECP5 DP16KD), depth
// DEPTH >= MAX_W + 16, word = 35 bytes.  Shift-in-RAM organisation (as v1 fbe_brief_linebuf):
//   after the adv of pin (c, r):  mem[c] byte k = raw pixel (c, r - k), k = 0..34
// i.e. writing column c in row r stores {old word bytes 0..33, pix}.
//
// Read port, shared by two users that are never active in the same cycle:
//   * stream (adv = 1): reads the column of the NEXT pin (raddr = px_nxt), so that at the next adv
//     rq already holds that column's old word; the write data {rq[271:0], pix} therefore comes
//     straight from the RAM output register (no extra 280-bit register);
//   * sequencer (sre = 1, adv = 0 guaranteed by the stall contract): arbitrary column reads.
// The sequencer clobbers rq; it must re-read the saved read-ahead address (`ra_save`, the column
// of the pin after the last adv) before adv may be asserted again.  The RAM contents do not change
// while adv = 0, so the re-read restores rq exactly (stalls never change results).
`default_nettype none
module fbe_orb_lb #(
  parameter integer DEPTH = 1296,
  parameter integer AW    = 11
) (
  input  wire          clk,
  input  wire          adv,
  input  wire [7:0]    pix,
  input  wire [AW-1:0] waddr,     // column of the current pin (px)
  input  wire [AW-1:0] raddr,     // column of the next pin (px_nxt)
  input  wire          sre,       // sequencer read (only while adv = 0)
  input  wire [AW-1:0] saddr,
  output wire [279:0]  rq         // registered RAM output
);
  // The 280-bit word is stored in NS width slices of SW bits, SW chosen so that one slice of
  // DEPTH words fits ONE ECP5 block RAM (2048x9 / 1024x18 / 512x36): no depth cascade, hence no
  // output multiplexer between the RAM read data and the shift-in write data (timing; v2 top).
  // Functionally identical to a single 280-bit memory.
  localparam integer SW = (DEPTH > 1024) ? 9 : (DEPTH > 512) ? 18 : 36;
  localparam integer NS = (280 + SW - 1) / SW;

  reg  [279:0]   q;
  wire [279:0]   wd = {q[271:0], pix};
  wire           re = adv || sre;
  wire [AW-1:0]  ra = adv ? raddr : saddr;

  genvar k;
  generate
    for (k = 0; k < NS; k = k + 1) begin : g_sl
      localparam integer LO = k * SW;
      localparam integer WK = (LO + SW > 280) ? (280 - LO) : SW;
      (* no_rw_check *)
      reg [WK-1:0] mem [0:DEPTH-1];
      always @(posedge clk) begin
        if (adv) mem[waddr] <= wd[LO +: WK];
      end
      always @(posedge clk) begin
        if (re) q[LO +: WK] <= mem[ra];
      end
    end
  endgenerate

  assign rq = q;
endmodule
`default_nettype wire
