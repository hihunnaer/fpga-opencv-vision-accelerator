// depth_threshold: depth-word AXI4-Stream -> 1-bit obstacle-mask AXI4-Stream (CCL chain demo, stretch 5).
//
// Input  : the engine's m_axis_depth word, TDATA = {valid[31], 7'b0, conf[23:16], depth_mm[15:0]}
//          (docs/spec.md §3.2), TUSER[0] = SOF, TLAST = EOL.
// Output : TDATA[7:0] = {7'b0, mask} (LSB-aligned, one byte), TUSER / TLAST passed through unchanged.
//          mask = valid && conf >= cfg_conf_th && depth_mm <= cfg_depth_th.
//
// Purely combinational (no register slice): TVALID / TREADY / TUSER / TLAST pass straight through,
// so the SOF beat seen here is the SOF beat seen by ccl_blob in the same cycle (the chain's
// configuration is then applied per frame consistently, see rtl/ccl_blob.sv). Thresholds are
// quasi-static inputs: change them only while no frame is in flight (or between a frame's last
// pixel and the next SOF). Bit 30 (the top-2 second-word marker) is not interpreted: the chain
// consumes the default one-word-per-pixel stream (CTRL.bit2 = 0).
module depth_threshold (
  input  logic [7:0]  cfg_conf_th,
  input  logic [15:0] cfg_depth_th,
  input  logic [31:0] s_axis_tdata,
  input  logic        s_axis_tuser,
  input  logic        s_axis_tlast,
  input  logic        s_axis_tvalid,
  output logic        s_axis_tready,
  output logic [7:0]  m_axis_tdata,
  output logic        m_axis_tuser,
  output logic        m_axis_tlast,
  output logic        m_axis_tvalid,
  input  logic        m_axis_tready
);
  /* verilator lint_off UNUSEDSIGNAL */
  logic [6:0] unused_bits;   // TDATA[30:24]: reserved / top-2 marker, not interpreted
  /* verilator lint_on UNUSEDSIGNAL */
  assign unused_bits = s_axis_tdata[30:24];

  logic mask;
  assign mask = s_axis_tdata[31] && (s_axis_tdata[23:16] >= cfg_conf_th)
                && (s_axis_tdata[15:0] <= cfg_depth_th);

  assign m_axis_tdata  = {7'd0, mask};
  assign m_axis_tuser  = s_axis_tuser;
  assign m_axis_tlast  = s_axis_tlast;
  assign m_axis_tvalid = s_axis_tvalid;
  assign s_axis_tready = m_axis_tready;
endmodule
