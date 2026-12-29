// dtof_fifo — small synchronous FIFO (register file), first-word-fall-through.
// in_ready = !full (registered state, no combinational path from out_ready).
// out_data is read from the storage slot of the head entry, so it is stable while out_valid && !out_ready.
module dtof_fifo #(
  parameter int W     = 34,
  parameter int LOG2D = 3
) (
  input  logic         clk,
  input  logic         rst,
  input  logic         in_valid,
  output logic         in_ready,
  input  logic [W-1:0] in_data,
  output logic         out_valid,
  input  logic         out_ready,
  output logic [W-1:0] out_data
);
  localparam int D = 1 << LOG2D;
  logic [W-1:0]     mem [0:D-1];
  logic [LOG2D-1:0] wp, rp;
  logic [LOG2D:0]   cnt;
  logic             push, pop;

  assign in_ready  = (cnt != (LOG2D+1)'(D));
  assign out_valid = (cnt != '0);
  assign out_data  = mem[rp];
  assign push      = in_valid && in_ready;
  assign pop       = out_valid && out_ready;

  always_ff @(posedge clk) begin
    if (push) mem[wp] <= in_data;
  end

  always_ff @(posedge clk) begin
    if (rst) begin
      wp  <= '0;
      rp  <= '0;
      cnt <= '0;
    end else begin
      if (push) wp <= wp + 1'b1;
      if (pop)  rp <= rp + 1'b1;
      cnt <= cnt + (LOG2D+1)'(push) - (LOG2D+1)'(pop);
    end
  end
endmodule
