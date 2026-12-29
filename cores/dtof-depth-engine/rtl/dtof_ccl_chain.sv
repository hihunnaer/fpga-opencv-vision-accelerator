// dtof_ccl_chain: photons to obstacle boxes (CCL chain demo, stretch 5).
//   s_axis_evt -> dtof_top (default build) -> m_axis_depth -> depth_ccl_chain -> m_axis_box
// The engine's AXI4-Lite port is exposed unchanged (W/H/... registers, docs/spec.md §2); the debug
// histogram stream is consumed internally (TREADY = 1). mon_depth_* observes the depth stream
// between the engine and the threshold (handshake = TVALID && TREADY), for tests and figures.
// Run the engine with CTRL.bit2 = 0 (one depth word per pixel; TOP2_P is 0 in this build anyway).
// cfg_h MUST equal the H of the frame whose depth words are entering the CCL (for a fixed sensor:
// the engine's H register, a constant; the AXI-Lite bus is not snooped). It is sampled when the CCL
// accepts the frame's SOF depth word (mon_depth_tvalid && mon_depth_tuser shows that word waiting).
// With cfg_h > H a frame is emitted only at the next SOF (truncated = 1) and the last one never; with
// cfg_h < H it is split (docs/spec.md §9.3).
module dtof_ccl_chain #(
  parameter int LOG2B_P    = 10,
  parameter int MAX_W      = 64,
  parameter int MAX_H      = 64,
  parameter int MAX_LABELS = 255
) (
  input  logic        clk,
  input  logic        rst,
  input  logic        s_axil_awvalid,
  output logic        s_axil_awready,
  input  logic [7:0]  s_axil_awaddr,
  input  logic        s_axil_wvalid,
  output logic        s_axil_wready,
  input  logic [31:0] s_axil_wdata,
  input  logic [3:0]  s_axil_wstrb,
  output logic        s_axil_bvalid,
  input  logic        s_axil_bready,
  output logic [1:0]  s_axil_bresp,
  input  logic        s_axil_arvalid,
  output logic        s_axil_arready,
  input  logic [7:0]  s_axil_araddr,
  output logic        s_axil_rvalid,
  input  logic        s_axil_rready,
  output logic [31:0] s_axil_rdata,
  output logic [1:0]  s_axil_rresp,
  input  logic [15:0] s_axis_evt_tdata,
  input  logic        s_axis_evt_tuser,
  input  logic        s_axis_evt_tlast,
  input  logic        s_axis_evt_tvalid,
  output logic        s_axis_evt_tready,
  input  logic [7:0]  cfg_conf_th,
  input  logic [15:0] cfg_depth_th,
  input  logic [15:0] cfg_h,
  input  logic [15:0] cfg_min_area,
  output logic [63:0] m_axis_box_tdata,
  output logic        m_axis_box_tuser,
  output logic        m_axis_box_tlast,
  output logic        m_axis_box_tvalid,
  input  logic        m_axis_box_tready,
  output logic [31:0] mon_depth_tdata,
  output logic        mon_depth_tuser,
  output logic        mon_depth_tlast,
  output logic        mon_depth_tvalid,
  output logic        mon_depth_fire
);
  logic [31:0] d_tdata;
  logic        d_tuser, d_tlast, d_tvalid, d_tready;
  /* verilator lint_off UNUSEDSIGNAL */
  logic [15:0] h_tdata;            // debug histogram stream: drained, not used
  logic        h_tlast, h_tvalid;
  /* verilator lint_on UNUSEDSIGNAL */

  dtof_top #(.LOG2B_P(LOG2B_P)) u_eng (
    .clk(clk), .rst(rst),
    .s_axil_awvalid(s_axil_awvalid), .s_axil_awready(s_axil_awready), .s_axil_awaddr(s_axil_awaddr),
    .s_axil_wvalid(s_axil_wvalid), .s_axil_wready(s_axil_wready), .s_axil_wdata(s_axil_wdata),
    .s_axil_wstrb(s_axil_wstrb), .s_axil_bvalid(s_axil_bvalid), .s_axil_bready(s_axil_bready),
    .s_axil_bresp(s_axil_bresp), .s_axil_arvalid(s_axil_arvalid), .s_axil_arready(s_axil_arready),
    .s_axil_araddr(s_axil_araddr), .s_axil_rvalid(s_axil_rvalid), .s_axil_rready(s_axil_rready),
    .s_axil_rdata(s_axil_rdata), .s_axil_rresp(s_axil_rresp),
    .s_axis_evt_tdata(s_axis_evt_tdata), .s_axis_evt_tuser(s_axis_evt_tuser),
    .s_axis_evt_tlast(s_axis_evt_tlast), .s_axis_evt_tvalid(s_axis_evt_tvalid),
    .s_axis_evt_tready(s_axis_evt_tready),
    .m_axis_depth_tdata(d_tdata), .m_axis_depth_tuser(d_tuser), .m_axis_depth_tlast(d_tlast),
    .m_axis_depth_tvalid(d_tvalid), .m_axis_depth_tready(d_tready),
    .m_axis_hist_tdata(h_tdata), .m_axis_hist_tlast(h_tlast), .m_axis_hist_tvalid(h_tvalid),
    .m_axis_hist_tready(1'b1));

  depth_ccl_chain #(.MAX_W(MAX_W), .MAX_H(MAX_H), .MAX_LABELS(MAX_LABELS)) u_chain (
    .clk(clk), .rst(rst), .cfg_conf_th(cfg_conf_th), .cfg_depth_th(cfg_depth_th), .cfg_h(cfg_h),
    .cfg_min_area(cfg_min_area),
    .s_axis_tdata(d_tdata), .s_axis_tuser(d_tuser), .s_axis_tlast(d_tlast),
    .s_axis_tvalid(d_tvalid), .s_axis_tready(d_tready),
    .m_axis_tdata(m_axis_box_tdata), .m_axis_tuser(m_axis_box_tuser), .m_axis_tlast(m_axis_box_tlast),
    .m_axis_tvalid(m_axis_box_tvalid), .m_axis_tready(m_axis_box_tready));

  assign mon_depth_tdata = d_tdata;
  assign mon_depth_tuser = d_tuser;
  assign mon_depth_tlast = d_tlast;
  assign mon_depth_tvalid = d_tvalid;
  assign mon_depth_fire  = d_tvalid && d_tready;
endmodule
