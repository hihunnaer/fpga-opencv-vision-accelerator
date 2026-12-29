// depth_ccl_chain: depth-word AXI4-Stream -> depth_threshold -> ccl_blob -> obstacle-box records
// (CCL chain demo, stretch 5). Formats: rtl/depth_threshold.sv (input), rtl/ccl_blob.sv (output).
module depth_ccl_chain #(
  parameter int MAX_W      = 64,
  parameter int MAX_H      = 64,
  parameter int MAX_LABELS = 255
) (
  input  logic        clk,
  input  logic        rst,
  input  logic [7:0]  cfg_conf_th,     // mask = valid && conf >= cfg_conf_th && depth_mm <= cfg_depth_th
  input  logic [15:0] cfg_depth_th,
  input  logic [15:0] cfg_h,           // lines per frame (sampled at SOF; 0 -> MAX_H)
  input  logic [15:0] cfg_min_area,    // boxes with fewer pixels are counted but not emitted
  input  logic [31:0] s_axis_tdata,
  input  logic        s_axis_tuser,
  input  logic        s_axis_tlast,
  input  logic        s_axis_tvalid,
  output logic        s_axis_tready,
  output logic [63:0] m_axis_tdata,
  output logic        m_axis_tuser,
  output logic        m_axis_tlast,
  output logic        m_axis_tvalid,
  input  logic        m_axis_tready
);
  logic [7:0] k_tdata;
  logic       k_tuser, k_tlast, k_tvalid, k_tready;

  depth_threshold u_th (
    .cfg_conf_th(cfg_conf_th), .cfg_depth_th(cfg_depth_th),
    .s_axis_tdata(s_axis_tdata), .s_axis_tuser(s_axis_tuser), .s_axis_tlast(s_axis_tlast),
    .s_axis_tvalid(s_axis_tvalid), .s_axis_tready(s_axis_tready),
    .m_axis_tdata(k_tdata), .m_axis_tuser(k_tuser), .m_axis_tlast(k_tlast),
    .m_axis_tvalid(k_tvalid), .m_axis_tready(k_tready));

  ccl_blob #(.MAX_W(MAX_W), .MAX_H(MAX_H), .MAX_LABELS(MAX_LABELS)) u_ccl (
    .clk(clk), .rst(rst), .cfg_h(cfg_h), .cfg_min_area(cfg_min_area),
    .s_axis_tdata(k_tdata), .s_axis_tuser(k_tuser), .s_axis_tlast(k_tlast),
    .s_axis_tvalid(k_tvalid), .s_axis_tready(k_tready),
    .m_axis_tdata(m_axis_tdata), .m_axis_tuser(m_axis_tuser), .m_axis_tlast(m_axis_tlast),
    .m_axis_tvalid(m_axis_tvalid), .m_axis_tready(m_axis_tready));
endmodule
