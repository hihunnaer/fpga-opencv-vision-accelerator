// frac_div — sequential restoring divider for the sub-bin fraction (spec §4.7).
//
// Computes q = min(floor(256*a / d), 128) on magnitudes (a = |ym1 - yp1|, d = |den|), and
// q = 0 when d == 0. Since the result is clamped to 128, only 7 quotient bits are needed:
//   pre-check  big = (256*a >= 128*d)  <=>  (2*a >= d)   -> q = 128
//   otherwise  256*a < 128*d, so q < 128: 7 restoring steps on r = 256*a against d<<6 .. d<<0.
// Latency: `start` at edge t -> `done` high in the cycle after edge t+8 (1 setup + 7 steps).
// The sign fix-up (truncation toward zero) is done by the caller.
module frac_div (
  input  logic        clk,
  input  logic        rst,
  input  logic        start,
  input  logic [26:0] a,
  input  logic [29:0] d,
  output logic        busy,
  output logic        done,
  output logic [7:0]  q
);
  logic [35:0] r, dd;
  logic [6:0]  qb;
  logic [2:0]  it;
  logic        big, dz, ge;
  logic        run;

  assign ge   = (r >= dd);
  assign busy = run;
  assign q    = dz ? 8'd0 : (big ? 8'd128 : {1'b0, qb});

  always_ff @(posedge clk) begin
    if (rst) begin
      run  <= 1'b0;
      done <= 1'b0;
      it   <= 3'd0;
    end else begin
      done <= 1'b0;
      if (start) begin
        run <= 1'b1;
        it  <= 3'd7;
      end else if (run) begin
        it <= it - 3'd1;
        if (it == 3'd1) begin
          run  <= 1'b0;
          done <= 1'b1;
        end
      end
    end
  end

  always_ff @(posedge clk) begin
    if (start) begin
      r   <= {1'b0, a, 8'd0};
      dd  <= {d, 6'd0};
      big <= ({3'b0, a, 1'b0} >= {1'b0, d});
      dz  <= (d == 30'd0);
      qb  <= 7'd0;
    end else if (run) begin
      if (ge) r <= r - dd;
      qb <= {qb[5:0], ge};
      dd <= {1'b0, dd[35:1]};
    end
  end
endmodule
