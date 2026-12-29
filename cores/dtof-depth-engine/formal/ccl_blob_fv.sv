// Formal harness for rtl/ccl_blob.sv (stretch 5). Port-level properties only (the RTL is unmodified).
// Small parameters (formal/ccl_blob.sby): MAX_W = 3, MAX_H = 2, MAX_LABELS = 2 (base) or 1 (ovf: label
// overflow on a '1 0 1' line). Inputs (mask stream, cfg_h <= 3, cfg_min_area <= 3, m_axis_tready) are
// free; the input master obeys AXI4-Stream hold.
//   P1 m_axis: TVALID / TDATA / TUSER / TLAST held while stalled
//   P2 TLAST <=> trailer record (TDATA[63])
//   P3 TUSER <=> first record of a packet
//   P4 box count consistency: trailer n_box == number of box records transferred in that packet
//   P5 trailer: n_box <= n_comp <= n_labels <= MAX_LABELS, bits 58:48 zero, too_tall (bit 59) ==
//      cfg_h > MAX_H at the frame's SOF (shadow)
//   P6 box record sanity: xmin <= xmax < MAX_W, ymin <= ymax < MAX_H, 1 <= count <= box area,
//      count >= the min_area latched at the frame's SOF (shadow of cfg_min_area at SOF acceptance)
//   P7 a packet never has more than MAX_LABELS box records
// Covers: 2-box packet, truncated frame, too_tall (base); label overflow (ovf). The first union (merge) is
// reachable at step 29 (task reach_union witness); a packet holding a merged component ends
// beyond the BMC depth 32. The abc pdr task (unbounded, informational) covers all reachable states.
module ccl_blob_fv #(
  parameter int MAX_W = 3, parameter int MAX_H = 2, parameter int MAX_LABELS = 2
) (
  input logic        clk,
  input logic [15:0] cfg_h,
  input logic [15:0] cfg_min_area,
  input logic [7:0]  s_tdata,
  input logic        s_tuser,
  input logic        s_tlast,
  input logic        s_tvalid,
  input logic        m_tready
);
  logic        rst;
  logic        s_tready;
  logic [63:0] m_tdata;
  logic        m_tuser, m_tlast, m_tvalid;

  ccl_blob #(.MAX_W(MAX_W), .MAX_H(MAX_H), .MAX_LABELS(MAX_LABELS)) dut (
    .clk(clk), .rst(rst), .cfg_h(cfg_h), .cfg_min_area(cfg_min_area),
    .s_axis_tdata(s_tdata), .s_axis_tuser(s_tuser), .s_axis_tlast(s_tlast), .s_axis_tvalid(s_tvalid),
    .s_axis_tready(s_tready), .m_axis_tdata(m_tdata), .m_axis_tuser(m_tuser), .m_axis_tlast(m_tlast),
    .m_axis_tvalid(m_tvalid), .m_axis_tready(m_tready));

`ifdef FORMAL
  logic init = 1'b1;
  always_ff @(posedge clk) init <= 1'b0;
  assign rst = init;

  // configuration kept small (reduces the solver load; the RTL treats cfg_h = 0 / > MAX_H alike)
  always_comb begin
    assume (cfg_h <= 16'd3);
    assume (cfg_min_area <= 16'd3);
  end

  // input master: hold while stalled
  always_ff @(posedge clk) begin
    if (!init && $past(s_tvalid && !s_tready && !rst)) begin
      assume (s_tvalid);
      assume (s_tdata == $past(s_tdata) && s_tuser == $past(s_tuser) && s_tlast == $past(s_tlast));
    end
  end

  // shadows
  logic [3:0]  nb_cnt;       // box records transferred in the current packet
  logic        in_pkt;       // a record of the current packet was transferred
  logic [1:0]  mina_sh;      // cfg_min_area at the last SOF acceptance
  logic        tall_sh;      // cfg_h > MAX_H at the last SOF acceptance
  logic        tall_prev;    // ... at the SOF before it
  logic        sof_pend;     // a SOF was accepted after the frame whose trailer is pending (the trailer
                             // can still sit in the output register when the next SOF is accepted)
  always_ff @(posedge clk) begin
    if (rst) begin
      nb_cnt  <= '0;
      in_pkt  <= 1'b0;
      mina_sh <= '0;
      tall_sh <= 1'b0;
      tall_prev <= 1'b0;
      sof_pend <= 1'b0;
    end else begin
      if (m_tvalid && m_tready && m_tlast) sof_pend <= 1'b0;
      if (s_tvalid && s_tready && s_tuser) begin
        mina_sh <= cfg_min_area[1:0];
        tall_sh <= (cfg_h > 16'(MAX_H));
        tall_prev <= tall_sh;
        sof_pend <= m_tvalid && !(m_tready && m_tlast);
      end
      if (m_tvalid && m_tready) begin
        in_pkt <= !m_tlast;
        nb_cnt <= m_tlast ? 4'd0 : nb_cnt + 4'd1;
      end
    end
  end

  wire        trl  = m_tdata[63];
  wire [11:0] xn   = m_tdata[11:0], xx = m_tdata[23:12], yn = m_tdata[35:24], yx = m_tdata[47:36];
  wire [14:0] cnt  = m_tdata[62:48];
  wire [15:0] t_nb = m_tdata[47:32], t_nc = m_tdata[31:16], t_nl = m_tdata[15:0];

  always_ff @(posedge clk) begin
    if (!init && !rst) begin
      if (!$past(rst) && $past(m_tvalid && !m_tready)) begin
        assert (m_tvalid);                                                       // P1
        assert (m_tdata == $past(m_tdata) && m_tuser == $past(m_tuser) && m_tlast == $past(m_tlast));
      end
      if (m_tvalid) begin
        assert (m_tlast == trl);                                                 // P2
        assert (m_tuser == !in_pkt);                                             // P3
        if (trl) begin
          assert (t_nb == 16'(nb_cnt));                                               // P4
          assert (t_nb <= t_nc && t_nc <= t_nl && t_nl <= 16'(MAX_LABELS));      // P5
          assert (m_tdata[58:48] == 11'd0);
          assert (m_tdata[59] == (sof_pend ? tall_prev : tall_sh));
        end else begin
          assert (xn <= xx && xx < 12'(MAX_W) && yn <= yx && yx < 12'(MAX_H));    // P6
          assert (cnt >= 15'd1 && 32'(cnt) <= (32'(xx - xn) + 1) * (32'(yx - yn) + 1));
          assert (16'(cnt) >= 16'(mina_sh));
          assert (16'(nb_cnt) < 16'(MAX_LABELS));                                     // P7
        end
      end
`ifdef FV_OVF
      cover (m_tvalid && m_tready && trl && m_tdata[62]);                       // label overflow
      cover (m_tvalid && m_tready && trl && m_tdata[62] && t_nb == 16'd1);
`else
      cover (m_tvalid && m_tready && trl && t_nb == 16'd2);                     // 2-box packet
      cover (m_tvalid && m_tready && trl && m_tdata[61]);                       // truncated frame
      cover (m_tvalid && m_tready && trl && m_tdata[59] && t_nb == 16'd1);     // too_tall with a box
`endif
    end
  end
`else
  assign rst = 1'b0;
`endif
endmodule
