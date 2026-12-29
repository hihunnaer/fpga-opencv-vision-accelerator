// byte_stuffer: inserts 0x00 after every 0xFF scan byte (T.81 F.1.2.3).
// Registered output; the `last` flag moves to the inserted 0x00 when the final
// scan byte is 0xFF. v4.2: bytes flagged in_raw (an RSTn marker) pass unstuffed.
module byte_stuffer (
  input  logic       clk,
  input  logic       rst,
  input  logic [7:0] in_byte,
  input  logic       in_last,
  input  logic       in_raw,
  input  logic       in_valid,
  output logic       in_ready,
  output logic [7:0] out_byte,
  output logic       out_last,
  output logic       out_valid,
  input  logic       out_ready
);
  logic ov, zero_pend, saved_last;
  logic ce;
  assign ce        = !ov || out_ready;
  assign in_ready  = ce && !zero_pend;
  assign out_valid = ov;

  always_ff @(posedge clk) begin
    if (rst) begin
      ov         <= 1'b0;
      zero_pend  <= 1'b0;
      saved_last <= 1'b0;
      out_last   <= 1'b0;
    end else if (ce) begin
      if (zero_pend) begin
        ov        <= 1'b1;
        out_byte  <= 8'h00;
        out_last  <= saved_last;
        zero_pend <= 1'b0;
      end else if (in_valid) begin
        ov       <= 1'b1;
        out_byte <= in_byte;
        if (in_byte == 8'hFF && !in_raw) begin
          out_last   <= 1'b0;
          zero_pend  <= 1'b1;
          saved_last <= in_last;
        end else begin
          out_last <= in_last;
        end
      end else begin
        ov <= 1'b0;
      end
    end
  end
endmodule
