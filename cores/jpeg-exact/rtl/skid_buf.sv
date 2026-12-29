// skid_buf: 2-entry register slice. in_ready is a flop, so no combinational
// ready path crosses this boundary. Full throughput (1 beat/clk).
module skid_buf #(
  parameter int W = 8
) (
  input  logic         clk,
  input  logic         rst,
  input  logic [W-1:0] in_data,
  input  logic         in_valid,
  output logic         in_ready,
  output logic [W-1:0] out_data,
  output logic         out_valid,
  input  logic         out_ready
);
  logic [W-1:0] d0, d1;
  logic         v0, v1;

  assign in_ready  = !v1;
  assign out_valid = v0;
  assign out_data  = d0;

  always_ff @(posedge clk) begin
    if (rst) begin
      v0 <= 1'b0;
      v1 <= 1'b0;
    end else if (out_ready || !v0) begin
      // output slot is free this cycle
      if (v1) begin
        d0 <= d1;
        v0 <= 1'b1;
        v1 <= 1'b0;
      end else begin
        v0 <= in_valid;
        if (in_valid) d0 <= in_data;
      end
    end else if (in_valid && !v1) begin
      d1 <= in_data;
      v1 <= 1'b1;
    end
  end
endmodule
