// dtof_flash_top — flash-array mode (stretch 4): FLASH_P pixel lanes in parallel, each lane a full,
// unmodified dtof_top (default scan path: BPC_P = 1, TOP2_P = 0, FOURIER_P = 0; COATES_P passed through).
//
// Input  s_axis_evt: FLASH_P independent AXI4-Stream channels packed side by side (one handshake per lane):
//   lane k: TDATA[16k +: 16], TUSER[k] (SOF, first beat of a pixel), TLAST[k] (end of pixel), TVALID[k],
//   TREADY[k] — exactly the single-pixel conventions of docs/spec.md §3.1, per lane. The handshakes are
//   independent, but the lanes are COUPLED through the output join: a lane can run ahead of the slowest lane
//   only by the slack of its own pipeline (output FIFO 1 << OFIFO_LOG2 = 8 words + the pixel being scanned +
//   the one filling the other bank: ~10 pixels, measured); then its TREADY stays low until the slow lane
//   catches up. A lane that stops sending therefore stops every lane.
// Output m_axis_depth: one P-wide beat = the next depth word of every lane (lane k in TDATA[32k +: 32],
//   TUSER[k] / TLAST[k] = that lane's SOF / EOL bits, §3.2: TUSER and TLAST are P bits wide; a standard
//   1-bit consumer uses TUSER[0] as SOF and TLAST[P-1] as the image EOL). One TVALID / TREADY: the beat is valid when
//   every lane has a word (join); a lane whose word is waiting holds it (its output FIFO then back-pressures
//   its own input), so all lanes must carry the same number of pixels. With column interleaving
//   (image column c -> lane c mod P, lane-local column c div P; W divisible by P; frame registers hold the
//   per-lane geometry W/P x H) beat i is pixels P*i .. P*i+P-1 of the full image in raster order.
// m_axis_hist: FLASH_P independent debug channels (lane k: TDATA[16k +: 16], TLAST[k], TVALID[k], TREADY[k]).
// AXI4-Lite: writes are broadcast to every lane (awaddr[7:0] = the single-pixel register map); a read
//   returns lane araddr[8 +: LW]'s register (lane index >= FLASH_P reads lane 0). All lanes see identical
//   AXI-Lite inputs and their AXI-Lite handshake logic does not depend on the data path, so the handshake
//   outputs of lane 0 are used (SIM_ASSERT checks that all lanes agree).
// FLASH_P = 1 is a plain dtof_top with the same ports (araddr has one extra, ignored bit).
module dtof_flash_top #(
  parameter int FLASH_P    = 4,
  parameter int LOG2B_P    = 10,
  parameter int OFIFO_LOG2 = 3,
  parameter int COATES_P   = 1,
  localparam int LW        = (FLASH_P > 1) ? $clog2(FLASH_P) : 1
) (
  input  logic                   clk,
  input  logic                   rst,
  // AXI4-Lite slave
  input  logic                   s_axil_awvalid,
  output logic                   s_axil_awready,
  input  logic [7:0]             s_axil_awaddr,
  input  logic                   s_axil_wvalid,
  output logic                   s_axil_wready,
  input  logic [31:0]            s_axil_wdata,
  input  logic [3:0]             s_axil_wstrb,
  output logic                   s_axil_bvalid,
  input  logic                   s_axil_bready,
  output logic [1:0]             s_axil_bresp,
  input  logic                   s_axil_arvalid,
  output logic                   s_axil_arready,
  input  logic [8+LW-1:0]        s_axil_araddr,
  output logic                   s_axil_rvalid,
  input  logic                   s_axil_rready,
  output logic [31:0]            s_axil_rdata,
  output logic [1:0]             s_axil_rresp,
  // event input: FLASH_P lanes
  input  logic [16*FLASH_P-1:0]  s_axis_evt_tdata,
  input  logic [FLASH_P-1:0]     s_axis_evt_tuser,
  input  logic [FLASH_P-1:0]     s_axis_evt_tlast,
  input  logic [FLASH_P-1:0]     s_axis_evt_tvalid,
  output logic [FLASH_P-1:0]     s_axis_evt_tready,
  // depth output: one P-wide beat
  output logic [32*FLASH_P-1:0]  m_axis_depth_tdata,
  output logic [FLASH_P-1:0]     m_axis_depth_tuser,
  output logic [FLASH_P-1:0]     m_axis_depth_tlast,
  output logic                   m_axis_depth_tvalid,
  input  logic                   m_axis_depth_tready,
  // debug histogram output: FLASH_P lanes
  output logic [16*FLASH_P-1:0]  m_axis_hist_tdata,
  output logic [FLASH_P-1:0]     m_axis_hist_tlast,
  output logic [FLASH_P-1:0]     m_axis_hist_tvalid,
  input  logic [FLASH_P-1:0]     m_axis_hist_tready
);
  generate
    if (FLASH_P < 1 || FLASH_P > 64) begin : g_bad_params
      dtof_flash_top_unsupported_parameter u_bad ();
    end
  endgenerate

  logic [FLASH_P-1:0] awready, wready, bvalid, arready, rvalid;
  logic [2*FLASH_P-1:0]  bresp, rresp;
  logic [32*FLASH_P-1:0] rdata;
  logic [FLASH_P-1:0] d_valid, d_ready;

  // ---------------------------------------------------------------- lanes
  for (genvar k = 0; k < FLASH_P; k++) begin : g_lane
    dtof_top #(.LOG2B_P(LOG2B_P), .OFIFO_LOG2(OFIFO_LOG2), .COATES_P(COATES_P)) u_lane (
      .clk(clk), .rst(rst),
      .s_axil_awvalid(s_axil_awvalid), .s_axil_awready(awready[k]), .s_axil_awaddr(s_axil_awaddr),
      .s_axil_wvalid(s_axil_wvalid), .s_axil_wready(wready[k]), .s_axil_wdata(s_axil_wdata),
      .s_axil_wstrb(s_axil_wstrb),
      .s_axil_bvalid(bvalid[k]), .s_axil_bready(s_axil_bready), .s_axil_bresp(bresp[2*k +: 2]),
      .s_axil_arvalid(s_axil_arvalid), .s_axil_arready(arready[k]), .s_axil_araddr(s_axil_araddr[7:0]),
      .s_axil_rvalid(rvalid[k]), .s_axil_rready(s_axil_rready), .s_axil_rdata(rdata[32*k +: 32]),
      .s_axil_rresp(rresp[2*k +: 2]),
      .s_axis_evt_tdata(s_axis_evt_tdata[16*k +: 16]), .s_axis_evt_tuser(s_axis_evt_tuser[k]),
      .s_axis_evt_tlast(s_axis_evt_tlast[k]), .s_axis_evt_tvalid(s_axis_evt_tvalid[k]),
      .s_axis_evt_tready(s_axis_evt_tready[k]),
      .m_axis_depth_tdata(m_axis_depth_tdata[32*k +: 32]), .m_axis_depth_tuser(m_axis_depth_tuser[k]),
      .m_axis_depth_tlast(m_axis_depth_tlast[k]), .m_axis_depth_tvalid(d_valid[k]),
      .m_axis_depth_tready(d_ready[k]),
      .m_axis_hist_tdata(m_axis_hist_tdata[16*k +: 16]), .m_axis_hist_tlast(m_axis_hist_tlast[k]),
      .m_axis_hist_tvalid(m_axis_hist_tvalid[k]), .m_axis_hist_tready(m_axis_hist_tready[k])
    );
    // join: a lane's word leaves only together with the words of all other lanes
    assign d_ready[k] = m_axis_depth_tready && (&d_valid);
  end

  assign m_axis_depth_tvalid = &d_valid;

  // ---------------------------------------------------------------- AXI4-Lite
  logic [LW-1:0] rsel_q;            // lane of the outstanding read (captured at the AR handshake)
  logic [LW-1:0] rsel;
  assign rsel = (FLASH_P > 1 && 32'(s_axil_araddr[8 +: LW]) < FLASH_P) ? s_axil_araddr[8 +: LW] : '0;
  always_ff @(posedge clk) begin
    if (rst) rsel_q <= '0;
    else if (s_axil_arvalid && s_axil_arready) rsel_q <= rsel;
  end

  assign s_axil_awready = awready[0];
  assign s_axil_wready  = wready[0];
  assign s_axil_bvalid  = bvalid[0];
  assign s_axil_bresp   = bresp[1:0];
  assign s_axil_arready = arready[0];
  assign s_axil_rvalid  = rvalid[0];
  assign s_axil_rresp   = rresp[2*rsel_q +: 2];
  assign s_axil_rdata   = rdata[32*rsel_q +: 32];

`ifdef SIM_ASSERT
  always @(posedge clk) begin
    if (!rst) begin
      assert (awready == {FLASH_P{awready[0]}} && wready == {FLASH_P{wready[0]}} &&
              bvalid == {FLASH_P{bvalid[0]}} && arready == {FLASH_P{arready[0]}} &&
              rvalid == {FLASH_P{rvalid[0]}})
        else $fatal(1, "dtof_flash_top: lanes disagree on the AXI-Lite handshake");
    end
  end
`endif

  /* verilator lint_off UNUSEDSIGNAL */
  logic unused_fl;
  assign unused_fl = ^{awready, wready, bvalid, arready, rvalid, bresp};
  /* verilator lint_on UNUSEDSIGNAL */
endmodule
