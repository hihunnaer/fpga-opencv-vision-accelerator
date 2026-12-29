// frac_divp — fully pipelined form of frac_div (spec §4.7), one division per clock.
//
// Same algorithm and result as frac_div: q = 0 if d == 0; q = 128 if 2*a >= d; otherwise the 7
// restoring steps of 256*a against d<<6 .. d<<0. Stage 0 registers the operands (and the big / zero
// flags), stages 1..7 each perform one restoring step. `in_v` at edge t -> `out_v` with `q` in the cycle
// after edge t+7 (8 register stages). Side information travels in the caller's pipeline.
module frac_divp (
  input  logic        clk,
  input  logic        rst,
  input  logic        in_v,
  input  logic [26:0] a,
  input  logic [29:0] d,
  output logic        out_v,
  output logic [7:0]  q
);
  logic [35:0] r  [0:7];
  logic [35:0] dd [0:7];
  logic [6:0]  qb [0:7];
  logic [7:0]  v, big, dz;

  always_ff @(posedge clk) begin
    if (rst) v <= '0;
    else     v <= {v[6:0], in_v};
    r[0]   <= {1'b0, a, 8'd0};
    dd[0]  <= {d, 6'd0};
    qb[0]  <= 7'd0;
    big[0] <= ({3'b0, a, 1'b0} >= {1'b0, d});
    dz[0]  <= (d == 30'd0);
    for (int i = 1; i < 8; i++) begin
      r[i]   <= (r[i-1] >= dd[i-1]) ? r[i-1] - dd[i-1] : r[i-1];
      qb[i]  <= {qb[i-1][5:0], (r[i-1] >= dd[i-1])};
      dd[i]  <= {1'b0, dd[i-1][35:1]};
      big[i] <= big[i-1];
      dz[i]  <= dz[i-1];
    end
  end

  assign out_v = v[7];
  assign q     = dz[7] ? 8'd0 : (big[7] ? 8'd128 : {1'b0, qb[7]});

  /* verilator lint_off UNUSEDSIGNAL */
  logic unused_ok;
  assign unused_ok = ^{r[7], dd[7]};
  /* verilator lint_on UNUSEDSIGNAL */
endmodule
