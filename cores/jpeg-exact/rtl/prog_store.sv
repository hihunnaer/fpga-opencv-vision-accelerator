// prog_store: v4.1 progressive coefficient buffer (on-chip EBR).
// Write side: the quantizer stream {last_blk, comp[1:0], nat[5:0], q[11:0]} in MCU order, one
// coefficient per clock; block b, zig-zag position k is stored at {b, k}. A 4:2:0 dummy Y block
// (comp 3) is stored as libjpeg's jccoefct makes it: DC = the previous Y block's DC, AC = 0.
// `full` rises after the frame's last block (last_blk) and stays until `clear`.
// Read side: banks of 4096 x 12 (3 DP16KD each); every bank's output is registered next to its
// EBR, then the bank mux is registered: 3 clocks of latency (the direct 29:1 mux behind the EBR
// outputs limited the encoder to ~59 MHz).
module prog_store #(parameter int CAPB = 1800, parameter int AW = 17) (
  input  logic          clk,
  input  logic          rst,
  input  logic          clear,          // frame start
  input  logic [20:0]   in_data,
  input  logic          in_valid,
  output logic          in_ready,
  output logic          full,
  output logic [AW-7:0] nblocks,        // blocks stored
  input  logic [AW-1:0] raddr,
  output logic [11:0]   rdata
);
  `include "gen/zigzag.svh"
  localparam int NB = (CAPB * 64 + 4095) / 4096;      // banks
  localparam int SW = (AW > 12) ? AW - 12 : 1;        // bank select width
  logic [AW-7:0] wblk;
  logic [5:0]  wcnt;
  logic [11:0] lastydc;
  logic        lastb;
  logic [1:0]  comp;
  logic [5:0]  nat;
  logic [11:0] q, wd;
  assign {lastb, comp, nat, q} = in_data;
  assign in_ready = !full;
  assign wd = (comp == 2'd3) ? ((nat == 6'd0) ? lastydc : 12'd0) : q;
  logic we;
  assign we = in_valid && in_ready && (32'(wblk) < CAPB);
  logic [AW-1:0] wa;
  assign wa = {wblk, zz_of_nat(nat)};

  logic [11:0] bq [0:NB-1];             // registered bank outputs
  logic [SW-1:0] rsel1, rsel2;
  genvar gb;
  generate for (gb = 0; gb < NB; gb++) begin : g_bank
    logic [11:0] mem [0:4095];
    logic [11:0] q1;
    always_ff @(posedge clk) begin
      if (we && wa[AW-1:12] == SW'(gb)) mem[wa[11:0]] <= wd;
      q1 <= mem[raddr[11:0]];
      bq[gb] <= q1;
    end
  end endgenerate
  always_ff @(posedge clk) begin
    rsel1 <= raddr[AW-1:12];
    rsel2 <= rsel1;
    rdata <= bq[rsel2];
  end

  always_ff @(posedge clk) begin
    if (rst || clear) begin
      wblk <= '0; wcnt <= 6'd0; full <= 1'b0; lastydc <= 12'd0;
    end else if (in_valid && in_ready) begin
      if ((comp == 2'd0) && nat == 6'd0) lastydc <= q;
      wcnt <= wcnt + 6'd1;
      if (wcnt == 6'd63) begin
        wblk <= wblk + 1'b1;
        if (lastb) full <= 1'b1;
      end
    end
  end
  assign nblocks = wblk;
endmodule
