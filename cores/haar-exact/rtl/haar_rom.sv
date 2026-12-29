/* verilator lint_off DECLFILENAME */
// Cascade parameter ROM (one 159-bit word per stump, generated from the OpenCV XML by
// scripts/gen_rom.py) and its time-division sharing between engines.
// SPDX-License-Identifier: MIT

// Two registered read ports (maps onto true-dual-port DP16KD as a ROM).
module haar_cascade_rom #(
  parameter integer NSTUMPS = 2913,
  parameter         ROM_FILE = "rtl/gen/cascade_rom.hex"
) (
  input  logic         clk,
  input  logic [11:0]  addr_a,
  output logic [158:0] data_a,
  input  logic [11:0]  addr_b,
  output logic [158:0] data_b
);
  logic [158:0] rom [0:NSTUMPS-1];
  initial $readmemh(ROM_FILE, rom);
  always_ff @(posedge clk) data_a <= rom[addr_a];
  always_ff @(posedge clk) data_b <= rom[addr_b];
endmodule

// Each ROM read port is shared by SHARE engines in fixed time slots.  An engine that
// requests in its slot is granted and receives the word one cycle later.  Engines
// prefetch two words ahead, so with >= 2 cycles per stump (NCOPY=2, two-rectangle
// stump) and SHARE=2 the ROM never limits throughput in steady state.
module haar_rom_arb #(
  parameter integer NENG  = 4,
  parameter integer SHARE = 2,
  parameter integer NSTUMPS = 2913,
  parameter         ROM_FILE = "rtl/gen/cascade_rom.hex"
) (
  input  logic               clk,
  input  logic               rst,
  input  logic [NENG-1:0]    req,
  input  logic [NENG*12-1:0] addr,
  output logic [NENG-1:0]    gnt,
  output logic [NENG-1:0]    rvalid,
  output logic [NENG*159-1:0] rdata
);
  localparam integer NPORT = (NENG + SHARE - 1) / SHARE;
  localparam integer NROM  = (NPORT + 1) / 2;

  logic [7:0] ph;
  always_ff @(posedge clk) begin
    if (rst) ph <= 8'd0;
    else if (ph == SHARE[7:0] - 8'd1) ph <= 8'd0;
    else ph <= ph + 8'd1;
  end

  logic [11:0]  paddr [0:2*NROM-1];
  logic [158:0] pdata [0:2*NROM-1];

  genvar p, e;
  generate
    for (p = 0; p < 2 * NROM; p = p + 1) begin : g_port
      always @* begin
        paddr[p] = 12'd0;
        for (int s = 0; s < SHARE; s++) begin
          if (p * SHARE + s < NENG && ph == s[7:0]) paddr[p] = addr[(p * SHARE + s) * 12 +: 12];
        end
      end
    end
    for (p = 0; p < NROM; p = p + 1) begin : g_rom
      haar_cascade_rom #(.NSTUMPS(NSTUMPS), .ROM_FILE(ROM_FILE)) u_rom (
        .clk(clk), .addr_a(paddr[2*p]), .data_a(pdata[2*p]),
        .addr_b(paddr[2*p+1]), .data_b(pdata[2*p+1]));
    end
    for (e = 0; e < NENG; e = e + 1) begin : g_eng
      localparam integer SLOT = e % SHARE;
      assign gnt[e] = req[e] && (ph == SLOT[7:0]);
      always_ff @(posedge clk) begin
        if (rst) rvalid[e] <= 1'b0;
        else rvalid[e] <= gnt[e];
      end
      assign rdata[e*159 +: 159] = pdata[e / SHARE];
    end
  endgenerate
endmodule
