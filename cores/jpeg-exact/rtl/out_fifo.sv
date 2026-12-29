// out_fifo: generic 2^AW x W synchronous FIFO (default 2048 x 9 = 1 DP16KD), first-word-fall-through via
// the EBR output register. in_ready (= !full) is a flop-derived signal.
module out_fifo #(
  parameter int AW = 11,
  parameter int W  = 9
) (
  input  logic       clk,
  input  logic       rst,
  input  logic [W-1:0] in_data,
  input  logic       in_valid,
  output logic       in_ready,
  output logic [W-1:0] out_data,
  output logic       out_valid,
  input  logic       out_ready,
  output logic [AW:0] level
);
  logic [W-1:0]  mem [0:(1<<AW)-1];
  logic [AW-1:0] wp, rp;
  logic [AW:0]   cnt;             // entries in mem (excluding the output register)
  logic          wr, rd;

  assign in_ready = (cnt != (1 << AW));
  assign wr       = in_valid && in_ready;
  assign rd       = (cnt != 0) && (!out_valid || out_ready);
  assign level    = cnt;

  always_ff @(posedge clk) begin
    if (wr) mem[wp] <= in_data;
  end
  always_ff @(posedge clk) begin
    if (rd) out_data <= mem[rp];
  end
  always_ff @(posedge clk) begin
    if (rst) begin
      wp <= '0;
      rp <= '0;
      cnt <= '0;
      out_valid <= 1'b0;
    end else begin
      if (wr) wp <= wp + 1'b1;
      if (rd) rp <= rp + 1'b1;
      cnt <= cnt + {{AW{1'b0}}, wr} - {{AW{1'b0}}, rd};
      if (rd) out_valid <= 1'b1;
      else if (out_ready) out_valid <= 1'b0;
    end
  end
endmodule
