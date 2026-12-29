// Icarus 12 testbench for fbe_match (used by tb/match_unit/run.py --icarus).
// in.hex: one line per input beat {tlast, tdata} (17 hex digits); +N=<beats> +F=<footers>.
// out.hex: '<tlast> <tdata>' per output beat. Random tvalid gaps / tready stalls (seed +SEED).
`timescale 1ns/1ps
module tb;
  reg clk = 0, rst_n = 0;
  always #5 clk = ~clk;
  reg [64:0] mem [0:200000];
  integer n, ip, fo, seed, cyc, nf, ftrs;
  reg [63:0] td; reg tv, tl, mr;
  wire tr, mv, ml; wire [63:0] md;
  fbe_match dut(.clk(clk), .rst_n(rst_n), .s_axis_tdata(td), .s_axis_tvalid(tv), .s_axis_tready(tr),
    .s_axis_tlast(tl), .m_axis_tdata(md), .m_axis_tvalid(mv), .m_axis_tready(mr), .m_axis_tlast(ml));
  initial begin
    $readmemh("in.hex", mem);
    if (!$value$plusargs("N=%d", n)) n = 0;
    if (!$value$plusargs("F=%d", nf)) nf = 0;
    fo = $fopen("out.hex", "w"); if (!$value$plusargs("SEED=%d", seed)) seed = 7; ip = 0; ftrs = 0;
    tv = 0; td = 0; tl = 0; mr = 0;
    repeat (4) @(posedge clk);
    rst_n <= 1;
    for (cyc = 0; cyc < 3000000 && ftrs < nf; cyc = cyc + 1) begin
      @(negedge clk);
      if (!tv && ip < n && ($random(seed) & 3) != 0) begin tv = 1; {tl, td} = mem[ip]; end
      mr = ($random(seed) & 3) != 0;
      #1;
      if (mv && mr) begin $fwrite(fo, "%0d %h\n", ml, md); if (ml) ftrs = ftrs + 1; end
      if (tv && tr) begin ip = ip + 1; @(posedge clk); tv = 0; end
      else @(posedge clk);
    end
    $fclose(fo); $display("done cyc=%0d in=%0d footers=%0d", cyc, ip, ftrs); $finish;
  end
endmodule
