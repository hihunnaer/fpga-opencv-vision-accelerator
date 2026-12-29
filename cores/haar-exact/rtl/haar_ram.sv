/* verilator lint_off DECLFILENAME */
// Generic RAM wrappers written so that Yosys 0.33 infers ECP5 DP16KD block RAM,
// and Icarus 12 / Verilator 5.020 simulate them.
// SPDX-License-Identifier: MIT

// Port A: write OR read (no-change on write), port B: read.  Both outputs registered.
// (* no_rw_check *) lets Yosys map this onto one true-dual-port DP16KD; the design
// relies on port B never reading an address that port A writes in the same cycle: band rows
// are written only ahead of every queued window (see haar_producer band_ok), the frame buffer is
// never read while it is written.  This is an argument, not a simulation check.
module haar_ram_rw_r #(
  parameter integer DW = 18,
  parameter integer DEPTH = 1024,
  parameter integer AW = 10
) (
  input  logic          clk,
  input  logic          we_a,
  input  logic [AW-1:0] addr_a,
  input  logic [DW-1:0] wd_a,
  output logic [DW-1:0] rd_a,
  input  logic [AW-1:0] addr_b,
  output logic [DW-1:0] rd_b
);
  (* no_rw_check *) logic [DW-1:0] mem [0:DEPTH-1];
  always_ff @(posedge clk) begin
    if (we_a) mem[addr_a] <= wd_a;
    else      rd_a <= mem[addr_a];
  end
  always_ff @(posedge clk) rd_b <= mem[addr_b];
endmodule

// Simple dual port: one write port, one registered read port.
module haar_ram_sdp #(
  parameter integer DW = 18,
  parameter integer DEPTH = 1024,
  parameter integer AW = 10
) (
  input  logic          clk,
  input  logic          we,
  input  logic [AW-1:0] waddr,
  input  logic [DW-1:0] wdata,
  input  logic [AW-1:0] raddr,
  output logic [DW-1:0] rdata
);
  (* no_rw_check *) logic [DW-1:0] mem [0:DEPTH-1];
  always_ff @(posedge clk) begin
    if (we) mem[waddr] <= wdata;
  end
  always_ff @(posedge clk) rdata <= mem[raddr];
endmodule
