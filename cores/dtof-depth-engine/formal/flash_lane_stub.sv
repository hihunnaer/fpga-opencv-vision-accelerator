// Abstract lane for task prove_glue of formal/flash.sby: a module named dtof_top with the real port list whose
// stream / read-data outputs are free ($anyseq), constrained only by rules that the real dtof_top is proven
// to satisfy (formal/dtof_streams.sby: S1/S2 output hold, L2 read-data hold, no output VALID in reset).
// The AXI-Lite handshake follows axil_regs' ready/valid rules (AWREADY = !aw_have && !BVALID, WREADY =
// !w_have && !BVALID, B one cycle after both are held, ARREADY = !RVALID); it depends only on the AXI-Lite
// inputs, which are shared by all lanes, as in the real design. Read with -formal (task prove_glue only).
module dtof_top #(
  parameter int LOG2B_P = 10, parameter int OFIFO_LOG2 = 3, parameter int COATES_P = 1,
  parameter int FOURIER_P = 0, parameter int BPC_P = 1, parameter int TOP2_P = 0
) (
  input  logic clk, input logic rst,
  input  logic s_axil_awvalid, output logic s_axil_awready, input logic [7:0] s_axil_awaddr,
  input  logic s_axil_wvalid, output logic s_axil_wready, input logic [31:0] s_axil_wdata,
  input  logic [3:0] s_axil_wstrb,
  output logic s_axil_bvalid, input logic s_axil_bready, output logic [1:0] s_axil_bresp,
  input  logic s_axil_arvalid, output logic s_axil_arready, input logic [7:0] s_axil_araddr,
  output logic s_axil_rvalid, input logic s_axil_rready, output logic [31:0] s_axil_rdata,
  output logic [1:0] s_axil_rresp,
  input  logic [15:0] s_axis_evt_tdata, input logic s_axis_evt_tuser, input logic s_axis_evt_tlast,
  input  logic s_axis_evt_tvalid, output logic s_axis_evt_tready,
  output logic [31:0] m_axis_depth_tdata, output logic m_axis_depth_tuser, output logic m_axis_depth_tlast,
  output logic m_axis_depth_tvalid, input logic m_axis_depth_tready,
  output logic [15:0] m_axis_hist_tdata, output logic m_axis_hist_tlast, output logic m_axis_hist_tvalid,
  input  logic m_axis_hist_tready
);
  (* anyseq *) logic        a_tready, a_dv, a_du, a_dl, a_hv, a_hl;
  (* anyseq *) logic [31:0] a_dd, a_rd;
  (* anyseq *) logic [15:0] a_hd;
  assign s_axis_evt_tready = a_tready;
  assign m_axis_depth_tvalid = a_dv; assign m_axis_depth_tdata = a_dd;
  assign m_axis_depth_tuser = a_du;  assign m_axis_depth_tlast = a_dl;
  assign m_axis_hist_tvalid = a_hv;  assign m_axis_hist_tdata = a_hd; assign m_axis_hist_tlast = a_hl;
  assign s_axil_rdata = a_rd;
  assign s_axil_bresp = 2'b00;
  assign s_axil_rresp = 2'b00;

  logic aw_have, w_have;
  assign s_axil_awready = !aw_have && !s_axil_bvalid;
  assign s_axil_wready  = !w_have && !s_axil_bvalid;
  assign s_axil_arready = !s_axil_rvalid;
  always_ff @(posedge clk) begin
    if (rst) begin
      aw_have <= 1'b0; w_have <= 1'b0; s_axil_bvalid <= 1'b0; s_axil_rvalid <= 1'b0;
    end else begin
      if (s_axil_awvalid && s_axil_awready) aw_have <= 1'b1;
      if (s_axil_wvalid && s_axil_wready)   w_have  <= 1'b1;
      if ((aw_have || (s_axil_awvalid && s_axil_awready)) && (w_have || (s_axil_wvalid && s_axil_wready))) begin
        aw_have <= 1'b0; w_have <= 1'b0; s_axil_bvalid <= 1'b1;
      end
      if (s_axil_bvalid && s_axil_bready) s_axil_bvalid <= 1'b0;
      if (s_axil_arvalid && s_axil_arready) s_axil_rvalid <= 1'b1;
      else if (s_axil_rvalid && s_axil_rready) s_axil_rvalid <= 1'b0;
    end
  end

  logic        p_dv, p_dr, p_du, p_dl, p_hv, p_hr, p_hl, p_rv, p_rr, p_rst;
  logic [31:0] p_dd, p_rd;
  logic [15:0] p_hd;
  logic        init = 1'b1;
  always @(posedge clk) begin
    init <= 1'b0; p_rst <= rst;
    p_dv <= a_dv; p_dr <= m_axis_depth_tready; p_du <= a_du; p_dl <= a_dl; p_dd <= a_dd;
    p_hv <= a_hv; p_hr <= m_axis_hist_tready; p_hl <= a_hl; p_hd <= a_hd;
    p_rv <= s_axil_rvalid; p_rr <= s_axil_rready; p_rd <= a_rd;
  end
  always @(*) begin
    if (rst || init || p_rst) assume (!a_dv && !a_hv && !a_tready);
    if (!init && !p_rst) begin
      if (p_dv && !p_dr) assume (a_dv && a_dd == p_dd && a_du == p_du && a_dl == p_dl);   // S1
      if (p_hv && !p_hr) assume (a_hv && a_hd == p_hd && a_hl == p_hl);                   // S2
      if (p_rv && !p_rr) assume (a_rd == p_rd);                                           // L2
    end
  end
endmodule
