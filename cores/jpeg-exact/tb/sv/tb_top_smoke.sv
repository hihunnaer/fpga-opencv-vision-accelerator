// tb_top_smoke: self-checking SystemVerilog smoke test for jpeg_enc_top (second-simulator check).
//
// Plain SV (no classes, no UVM): runs unchanged under Icarus Verilog 12 (-g2012) and Vivado xsim.
// Vectors come from scripts/gen_sv_vectors.py (golden/jpeg_ref.py + scripts/cases.py):
//   <VEC>.meta.hex  4 x 32-bit: n_cfg, n_px, n_exp, case id (informational)
//   <VEC>.cfg.hex   n_cfg x 40-bit {addr[7:0], data[31:0]} AXI4-Lite writes
//   <VEC>.px.hex    n_px  x 26-bit {tlast, tuser, tdata[23:0]} pixel beats
//   <VEC>.exp.hex   n_exp x  9-bit {tlast, byte} expected .jpg bytes (golden model)
// Plusargs: +VEC=<path prefix> (default tb/sv/vectors/smoke_c444), +SEED=<n> (default 1),
//           +READY_PCT=<0..100> m_axis TREADY probability (default 70),
//           +GAP_PCT=<0..100> s_axis TVALID gap probability (default 20).
// Prints "TB_RESULT: PASS" / "TB_RESULT: FAIL"; a failure also ends with $fatal.
`timescale 1ns / 1ps
module tb_top_smoke;
  localparam int MAX_CFG = 1024;
  localparam int MAX_PX  = 65536;
  localparam int MAX_EXP = 65536;

  logic clk = 1'b0;
  logic rst = 1'b1;
  always #5 clk = ~clk;  // 100 MHz nominal (time scale only)

  // ---------------- DUT ----------------
  logic [7:0]  awaddr = 8'd0, araddr = 8'd0;
  logic        awvalid = 1'b0, wvalid = 1'b0, bready = 1'b0, arvalid = 1'b0, rready = 1'b0;
  logic [31:0] wdata = 32'd0;
  logic        awready, wready, bvalid, arready, rvalid;
  logic [1:0]  bresp, rresp;
  logic [31:0] rdata;
  logic [23:0] s_tdata = 24'd0;
  logic        s_tuser = 1'b0, s_tlast = 1'b0, s_tvalid = 1'b0;
  logic        s_tready;
  logic [7:0]  m_tdata;
  logic        m_tlast, m_tvalid;
  logic        m_tready = 1'b0;

  jpeg_enc_top dut (
    .clk(clk), .rst(rst),
    .s_axil_awaddr(awaddr), .s_axil_awvalid(awvalid), .s_axil_awready(awready),
    .s_axil_wdata(wdata), .s_axil_wstrb(4'hF), .s_axil_wvalid(wvalid), .s_axil_wready(wready),
    .s_axil_bresp(bresp), .s_axil_bvalid(bvalid), .s_axil_bready(bready),
    .s_axil_araddr(araddr), .s_axil_arvalid(arvalid), .s_axil_arready(arready),
    .s_axil_rdata(rdata), .s_axil_rresp(rresp), .s_axil_rvalid(rvalid), .s_axil_rready(rready),
    .s_axis_tdata(s_tdata), .s_axis_tuser(s_tuser), .s_axis_tlast(s_tlast), .s_axis_tvalid(s_tvalid),
    .s_axis_tready(s_tready),
    .m_axis_tdata(m_tdata), .m_axis_tlast(m_tlast), .m_axis_tvalid(m_tvalid),
    .m_axis_tready(m_tready));

  // ---------------- vectors ----------------
  logic [31:0] meta [0:3];
  logic [39:0] cfg  [0:MAX_CFG-1];
  logic [25:0] px   [0:MAX_PX-1];
  logic [8:0]  expv [0:MAX_EXP-1];
  int n_cfg, n_px, n_exp;
  string vec;
  int seed_arg, ready_pct, gap_pct;

  // deterministic xorshift32 streams (identical in every simulator)
  logic [31:0] rs_in, rs_out;
  function automatic logic [31:0] xs32(input logic [31:0] s);
    logic [31:0] x;
    x = s;
    x = x ^ (x << 13);
    x = x ^ (x >> 17);
    x = x ^ (x << 5);
    xs32 = x;
  endfunction

  int errors = 0;
  int got = 0;
  int stall_cycles = 0;
  logic done_in = 1'b0;

  task automatic fail(input string msg);
    errors++;
    if (errors <= 20) $display("ERROR @%0t: %s", $time, msg);
  endtask

  // Timing discipline: the TB drives inputs just after the falling edge and samples the
  // handshakes 1 ns later; the values sampled there are what the next rising edge sees.
  task automatic axil_write(input logic [7:0] a, input logic [31:0] d);
    logic aw_ok, w_ok, b_ok;
    int t;
    aw_ok = 1'b0; w_ok = 1'b0; b_ok = 1'b0;
    @(negedge clk);
    awaddr = a; wdata = d; awvalid = 1'b1; wvalid = 1'b1; bready = 1'b1;
    t = 0;
    while (!b_ok) begin
      #1;
      if (bvalid && bready) begin
        b_ok = 1'b1;
        if (!(aw_ok && w_ok)) fail("BVALID before AW/W handshakes");
        if (bresp != 2'b00) fail($sformatf("BRESP=%0d on write to 0x%02h", bresp, a));
      end
      if (awvalid && awready) aw_ok = 1'b1;
      if (wvalid && wready) w_ok = 1'b1;
      @(negedge clk);
      if (aw_ok) awvalid = 1'b0;
      if (w_ok) wvalid = 1'b0;
      if (b_ok) bready = 1'b0;
      if (++t > 1000) begin fail("AXI-Lite write timeout"); b_ok = 1'b1; end
    end
  endtask

  task automatic axil_read(input logic [7:0] a, output logic [31:0] d);
    logic ar_ok, r_ok;
    int t;
    ar_ok = 1'b0; r_ok = 1'b0;
    d = 32'hDEADBEEF;
    @(negedge clk);
    araddr = a; arvalid = 1'b1; rready = 1'b1;
    t = 0;
    while (!r_ok) begin
      #1;
      if (rvalid && rready) begin
        r_ok = 1'b1;
        d = rdata;
        if (rresp != 2'b00) fail($sformatf("RRESP=%0d on read of 0x%02h", rresp, a));
      end
      if (arvalid && arready) ar_ok = 1'b1;
      @(negedge clk);
      if (ar_ok) arvalid = 1'b0;
      if (r_ok) rready = 1'b0;
      if (++t > 1000) begin fail("AXI-Lite read timeout"); r_ok = 1'b1; end
    end
  endtask

  // ---------------- stream source + sink + checker ----------------
  // TVALID never drops once asserted (AXI4-Stream rule); TREADY is random.
  int pi = 0;
  logic stream_go = 1'b0;
  logic s_fire = 1'b0;
  logic prev_stall = 1'b0;
  logic [8:0] prev_beat = 9'd0;
  always @(negedge clk) begin
    if (stream_go) begin
      if (s_fire) pi = pi + 1;
      if (!(s_tvalid && !s_fire)) begin   // previous beat (if any) accepted: present the next one
        if (pi < n_px) begin
          rs_in = xs32(rs_in);
          if ((rs_in % 100) >= gap_pct) begin
            s_tvalid = 1'b1;
            {s_tlast, s_tuser, s_tdata} = px[pi];
          end else begin
            s_tvalid = 1'b0;
            {s_tlast, s_tuser} = 2'b00;
          end
        end else begin
          s_tvalid = 1'b0;
          {s_tlast, s_tuser} = 2'b00;
          done_in  = 1'b1;
        end
      end
      rs_out = xs32(rs_out);
      m_tready = (rs_out % 100) < ready_pct;
      #1;
      s_fire = s_tvalid && s_tready;
      if (s_tvalid && !s_tready) stall_cycles++;
      if (prev_stall) begin
        if (!m_tvalid) fail("m_axis_tvalid dropped while stalled");
        else if ({m_tlast, m_tdata} != prev_beat) fail("m_axis payload changed while stalled");
      end
      prev_stall = m_tvalid && !m_tready;
      prev_beat  = {m_tlast, m_tdata};
      if (m_tvalid && m_tready) begin
        if (got >= n_exp) fail($sformatf("extra output byte %02h at index %0d", m_tdata, got));
        else if ({m_tlast, m_tdata} != expv[got])
          fail($sformatf("byte %0d: got %02h (tlast %0b), expected %02h (tlast %0b)",
                         got, m_tdata, m_tlast, expv[got][7:0], expv[got][8]));
        got++;
      end
    end else if (m_tvalid && !rst) begin
      fail("m_axis_tvalid before any pixel was sent");
    end
  end

  // ---------------- main sequence ----------------
  logic [31:0] rd;
  int timeout;
  initial begin
    if (!$value$plusargs("VEC=%s", vec)) vec = "tb/sv/vectors/smoke_c444";
    if (!$value$plusargs("SEED=%d", seed_arg)) seed_arg = 1;
    if (!$value$plusargs("READY_PCT=%d", ready_pct)) ready_pct = 70;
    if (!$value$plusargs("GAP_PCT=%d", gap_pct)) gap_pct = 20;
    rs_in  = 32'h9E3779B9 ^ seed_arg;
    rs_out = 32'h7F4A7C15 ^ (seed_arg * 3);
    $readmemh({vec, ".meta.hex"}, meta);
    n_cfg = meta[0]; n_px = meta[1]; n_exp = meta[2];
    if (n_cfg < 1 || n_cfg > MAX_CFG || n_px < 1 || n_px > MAX_PX || n_exp < 4 || n_exp > MAX_EXP) begin
      $display("TB_RESULT: FAIL (bad or missing vectors %s: n_cfg=%0d n_px=%0d n_exp=%0d)", vec, n_cfg, n_px, n_exp);
      $fatal(1, "bad vectors");
    end
    $readmemh({vec, ".cfg.hex"}, cfg, 0, n_cfg - 1);
    $readmemh({vec, ".px.hex"}, px, 0, n_px - 1);
    $readmemh({vec, ".exp.hex"}, expv, 0, n_exp - 1);
    $display("tb_top_smoke: %s: %0d register writes, %0d pixels, %0d expected bytes, seed %0d, ready %0d%%, gap %0d%%",
             vec, n_cfg, n_px, n_exp, seed_arg, ready_pct, gap_pct);

    repeat (16) @(posedge clk);
    @(negedge clk) rst = 1'b0;
    repeat (4) @(posedge clk);

    axil_read(8'h00, rd);
    if (rd != 32'h4A504758) fail($sformatf("ID register = %08h, expected 4A504758", rd));
    for (int i = 0; i < n_cfg; i++) axil_write(cfg[i][39:32], cfg[i][31:0]);

    stream_go = 1'b1;
    timeout = 0;
    while (!(got >= n_exp && done_in) && timeout >= 0) begin
      @(posedge clk);
      if (++timeout > 200 * n_px + 200000) begin
        fail($sformatf("timeout: %0d/%0d pixels accepted, %0d/%0d bytes out", pi, n_px, got, n_exp));
        timeout = -1;
      end
    end
    repeat (200) @(posedge clk);  // anything extra would be flagged by the checker
    axil_read(8'h24, rd);
    if (rd != n_exp) fail($sformatf("BYTES_OUT = %0d, expected %0d", rd, n_exp));
    axil_read(8'h30, rd);
    if (rd != 1) fail($sformatf("FRAMES = %0d, expected 1", rd));
    axil_read(8'h34, rd);
    if (rd != 0) fail($sformatf("ERRORS = %0d, expected 0", rd));
    axil_read(8'h20, rd);
    if (rd[0] != 1'b0) fail("STATUS.busy still set after the file");

    if (errors == 0) begin
      $display("tb_top_smoke: %0d bytes match the golden model (input stall cycles %0d)", got, stall_cycles);
      $display("TB_RESULT: PASS");
      $finish;
    end else begin
      $display("TB_RESULT: FAIL (%0d errors)", errors);
      $fatal(1, "tb_top_smoke failed");
    end
  end
endmodule
