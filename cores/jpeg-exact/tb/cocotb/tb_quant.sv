// tb_quant: cocotb wrapper for quantizer. Holds the 2 x 64 quantization table
// (natural order, addr {table, nat}) as a memory with a write port, and serves the
// quantizer's asynchronous read port from it (as jpeg_enc_top does).
module tb_quant (
  input  logic        clk,
  input  logic        rst,
  input  logic        qt_we,
  input  logic [6:0]  qt_waddr,
  input  logic [7:0]  qt_wdata,
  input  logic [24:0] in_data,
  input  logic        in_valid,
  output logic        in_ready,
  output logic [20:0] out_data,
  output logic        out_valid,
  input  logic        out_ready
);
  logic [7:0] qtab [0:127];
  logic [6:0] qt_addr;
  always_ff @(posedge clk) begin
    if (qt_we) qtab[qt_waddr] <= qt_wdata;
  end
  quantizer u_quant (.clk(clk), .rst(rst), .in_data(in_data), .in_valid(in_valid), .in_ready(in_ready),
                     .qt_addr(qt_addr), .qt_data(qtab[qt_addr]),
                     .out_data(out_data), .out_valid(out_valid), .out_ready(out_ready));
endmodule
