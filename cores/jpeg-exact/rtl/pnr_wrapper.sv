// pnr_wrapper: place-and-route harness for jpeg_enc_top (PPA flow only, not part of the IP).
//
// nextpnr has no out-of-context mode, so every core input is driven from an on-chip LFSR
// (one per interface: AXI4-Lite, pixel AXI4-Stream, m_axis tready) and every core output is
// registered and XOR-folded into a 4-bit signature register on output pins. Nothing in the
// core is constant from the synthesiser's point of view, so nothing is optimised away.
// Functional behaviour of the stimulus is irrelevant here; it only has to be non-constant.
module pnr_wrapper (
  input  logic       clk,
  input  logic       rst,
  input  logic       seed,   // mixed into all LFSR feedback paths
  input  logic       en,     // freezes the stimulus when low
  output logic [3:0] sig
);
  // ---------------- stimulus LFSRs (Fibonacci, maximal-length taps) ----------------
  // AXI-Lite: 64-bit, x^64 + x^63 + x^61 + x^60 + 1
  logic [63:0] l_axi;
  // pixel stream: 32-bit, x^32 + x^22 + x^2 + x + 1
  logic [31:0] l_pix;
  // output ready: 16-bit, x^16 + x^15 + x^13 + x^4 + 1
  logic [15:0] l_rdy;

  always_ff @(posedge clk) begin
    if (rst) begin
      l_axi <= 64'h0123_4567_89AB_CDEF;
      l_pix <= 32'hDEAD_BEEF;
      l_rdy <= 16'hACE1;
    end else if (en) begin
      l_axi <= {l_axi[62:0], l_axi[63] ^ l_axi[62] ^ l_axi[60] ^ l_axi[59] ^ seed};
      l_pix <= {l_pix[30:0], l_pix[31] ^ l_pix[21] ^ l_pix[1] ^ l_pix[0] ^ seed};
      l_rdy <= {l_rdy[14:0], l_rdy[15] ^ l_rdy[14] ^ l_rdy[12] ^ l_rdy[3] ^ seed};
    end
  end

  // AXI-Lite stimulus (address bits and data bits taken from different LFSR taps)
  logic [7:0]  awaddr, araddr;
  logic [31:0] wdata;
  logic [3:0]  wstrb;
  logic        awvalid, wvalid, bready, arvalid, rready;
  assign awaddr  = l_axi[7:0];
  assign araddr  = l_axi[15:8];
  assign wdata   = l_axi[47:16];
  assign wstrb   = l_axi[51:48];
  assign awvalid = l_axi[52] & l_axi[53];
  assign wvalid  = l_axi[54] & l_axi[55];
  assign bready  = l_axi[56];
  assign arvalid = l_axi[57] & l_axi[58];
  assign rready  = l_axi[59];

  // pixel stream stimulus
  logic [23:0] tdata;
  logic        tuser, tlast, tvalid;
  assign tdata  = l_pix[23:0];
  assign tuser  = l_pix[24] & l_pix[25] & l_pix[26] & l_pix[27];  // rare SOF
  assign tlast  = l_pix[28] & l_pix[29] & l_pix[30];
  assign tvalid = l_pix[31] | l_pix[0];

  logic m_tready;
  assign m_tready = l_rdy[15] | l_rdy[7];

  // ---------------- DUT ----------------
  logic        awready, wready, bvalid, arready, rvalid, s_tready, m_tlast, m_tvalid;
  logic [1:0]  bresp, rresp;
  logic [31:0] rdata;
  logic [7:0]  m_tdata;

  jpeg_enc_top u_dut (
    .clk(clk), .rst(rst),
    .s_axil_awaddr(awaddr), .s_axil_awvalid(awvalid), .s_axil_awready(awready),
    .s_axil_wdata(wdata), .s_axil_wstrb(wstrb), .s_axil_wvalid(wvalid), .s_axil_wready(wready),
    .s_axil_bresp(bresp), .s_axil_bvalid(bvalid), .s_axil_bready(bready),
    .s_axil_araddr(araddr), .s_axil_arvalid(arvalid), .s_axil_arready(arready),
    .s_axil_rdata(rdata), .s_axil_rresp(rresp), .s_axil_rvalid(rvalid), .s_axil_rready(rready),
    .s_axis_tdata(tdata), .s_axis_tuser(tuser), .s_axis_tlast(tlast), .s_axis_tvalid(tvalid),
    .s_axis_tready(s_tready),
    .m_axis_tdata(m_tdata), .m_axis_tlast(m_tlast), .m_axis_tvalid(m_tvalid),
    .m_axis_tready(m_tready));

  // ---------------- output capture + XOR fold ----------------
  // 52 output bits, registered, then folded 13:1 onto 4 lanes and accumulated (MISR-like).
  logic [51:0] obus, obus_q;
  assign obus = {awready, wready, bresp, bvalid, arready, rdata, rresp, rvalid,
                 s_tready, m_tdata, m_tlast, m_tvalid};

  logic [3:0] fold;
  always_comb begin
    fold = 4'd0;
    for (int i = 0; i < 13; i++) fold = fold ^ obus_q[i*4 +: 4];
  end

  always_ff @(posedge clk) begin
    if (rst) begin
      obus_q <= 52'd0;
      sig    <= 4'd0;
    end else begin
      obus_q <= obus;
      sig    <= {sig[2:0], sig[3]} ^ fold;
    end
  end
endmodule
