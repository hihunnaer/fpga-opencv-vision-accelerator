// bind statements attaching the checkers to every instance of the periphery modules.
bind sd_fifo sd_sva_fifo #(.DEPTH(DEPTH), .LW(LW)) u_sva_fifo (
    .clk(clk), .rst_n(rst_n), .s_valid(s_valid), .s_ready(s_ready),
    .m_valid(m_valid), .m_ready(m_ready), .level(level));
bind sd_fifo sd_sva_stream #(.W(WIDTH), .NAME("sd_fifo.m")) u_sva_m (
    .clk(clk), .rst_n(rst_n), .valid(m_valid), .ready(m_ready), .data(m_data));

bind sd_in_stage sd_sva_stream #(.W(PXW + 2), .NAME("sd_in_stage.m")) u_sva_m (
    .clk(clk), .rst_n(rst_n), .valid(m_valid), .ready(m_ready), .data({m_data, m_sof, m_eol}));
bind sd_in_stage sd_sva_in_stage u_sva_frame (
    .clk(clk), .rst_n(rst_n), .cfg_w(cfg_w), .cfg_h(cfg_h), .m_valid(m_valid), .m_ready(m_ready),
    .m_sof(m_sof), .m_eol(m_eol), .fi_valid(fi_valid), .fi_ready(fi_ready));

bind sd_maxpool2 sd_sva_stream #(.W(C * 8 + 2), .NAME("sd_maxpool2.m")) u_sva_m (
    .clk(clk), .rst_n(rst_n), .valid(m_valid), .ready(m_ready), .data({m_data, m_sof, m_eol}));

bind sd_peak sd_sva_stream #(.W(63), .NAME("sd_peak.m")) u_sva_m (
    .clk(clk), .rst_n(rst_n), .valid(m_valid), .ready(m_ready),
    .data({m_eof, m_y, m_x, m_cls, m_score, m_w, m_h}));

bind sd_det_fmt sd_sva_stream #(.W(65), .NAME("m_axis_det")) u_sva_m (
    .clk(clk), .rst_n(rst_n), .valid(m_axis_tvalid), .ready(m_axis_tready),
    .data({m_axis_tlast, m_axis_tdata}));

bind sd_axil_csr sd_sva_axil u_sva_axil (
    .clk(clk), .rst_n(rst_n), .bvalid(s_axil_bvalid), .bready(s_axil_bready),
    .rvalid(s_axil_rvalid), .rready(s_axil_rready), .rdata(s_axil_rdata));
