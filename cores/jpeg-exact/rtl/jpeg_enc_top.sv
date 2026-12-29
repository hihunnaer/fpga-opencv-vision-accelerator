// jpeg_enc_top: streaming baseline (SOF0) JPEG encoder, grayscale, 4:4:4 and 4:2:0.
// AXI4-Stream video pixels in, complete .jpg bytes out. See docs/spec.md.
// v4.0 CTRL.OPTIMIZE: libjpeg optimize_coding in two passes over the same frame. The source
// sends each frame twice: pass 1 runs the pipeline up to symbol_gen and counts the symbols
// (huff_opt), then the tables are generated; pass 2 encodes with them and emits the file
// (header with the generated DHT segments). With OPTIMIZE = 0 the output is unchanged.
module jpeg_enc_top #(
  // v4.1 progressive coefficient buffer: blocks (1800 = 320x240 4:2:0) and address width
  // (6 + block index bits); a simulation build enlarges it for the EOBRUN 0x7FFF stress test
  parameter int PROG_CAPB = 1800,
  parameter int PROG_AW   = 17
) (
  input  logic        clk,
  input  logic        rst,
  // AXI4-Lite
  input  logic [7:0]  s_axil_awaddr,
  input  logic        s_axil_awvalid,
  output logic        s_axil_awready,
  input  logic [31:0] s_axil_wdata,
  input  logic [3:0]  s_axil_wstrb,
  input  logic        s_axil_wvalid,
  output logic        s_axil_wready,
  output logic [1:0]  s_axil_bresp,
  output logic        s_axil_bvalid,
  input  logic        s_axil_bready,
  input  logic [7:0]  s_axil_araddr,
  input  logic        s_axil_arvalid,
  output logic        s_axil_arready,
  output logic [31:0] s_axil_rdata,
  output logic [1:0]  s_axil_rresp,
  output logic        s_axil_rvalid,
  input  logic        s_axil_rready,
  // pixels
  input  logic [23:0] s_axis_tdata,
  input  logic        s_axis_tuser,
  input  logic        s_axis_tlast,
  input  logic        s_axis_tvalid,
  output logic        s_axis_tready,
  // jpeg bytes
  output logic [7:0]  m_axis_tdata,
  output logic        m_axis_tlast,
  output logic        m_axis_tvalid,
  input  logic        m_axis_tready
);
  // ---------------- registers ----------------
  logic        cfg_enable, soft_reset, cfg_opt, cfg_prog;
  logic [1:0]  cfg_mode;
  logic [15:0] cfg_width;
  logic [15:0] cfg_height;
  logic        qt_we;
  logic [6:0]  qt_waddr;
  logic [7:0]  qt_wdata;
  logic [4:0]  err_pulse;
  logic        soft_pend;
  logic        soft_apply;
  logic        g_active;
  logic [31:0] r_bytes, r_stall, r_cycles, r_frames, r_errors;
  logic        inflight;
  logic        opt_miss, opt_busy, opt_done, opt_err;
  logic [31:0] opt_cycles;
  logic        prog_too_big;              // v4.1: PROGRESSIVE frame larger than the coefficient buffer

  axil_regs u_regs (
    .clk(clk), .rst(rst),
    .awaddr(s_axil_awaddr), .awvalid(s_axil_awvalid), .awready(s_axil_awready),
    .wdata(s_axil_wdata), .wstrb(s_axil_wstrb), .wvalid(s_axil_wvalid), .wready(s_axil_wready),
    .bresp(s_axil_bresp), .bvalid(s_axil_bvalid), .bready(s_axil_bready),
    .araddr(s_axil_araddr), .arvalid(s_axil_arvalid), .arready(s_axil_arready),
    .rdata(s_axil_rdata), .rresp(s_axil_rresp), .rvalid(s_axil_rvalid), .rready(s_axil_rready),
    .cfg_enable(cfg_enable), .cfg_mode(cfg_mode), .cfg_opt(cfg_opt), .cfg_prog(cfg_prog), .cfg_ri(cfg_ri), .soft_reset(soft_reset),
    .cfg_width(cfg_width), .cfg_height(cfg_height),
    .qt_we(qt_we), .qt_waddr(qt_waddr), .qt_wdata(qt_wdata),
    .busy(inflight || soft_pend), .err_pulse(err_pulse), .soft_clear(soft_apply),
    .opt_miss(opt_miss), .opt_cycles(opt_cycles),
    .bytes_out(r_bytes), .stall_cycles(r_stall), .cycles(r_cycles),
    .frames(r_frames), .errors(r_errors));

  // CTRL.soft_reset is deferred until no frame is in flight (guard idle, last
  // file's TLAST accepted), so it never truncates an output packet; new frames
  // are held off while it is pending. It resets the pipeline, the counters and
  // the sticky STATUS bits; the configuration registers and tables are kept.
  logic rst_c;
  logic frame_start;
  assign soft_apply = soft_pend && !inflight && !g_active && !frame_start;
  always_ff @(posedge clk) begin
    if (rst) begin
      soft_pend <= 1'b0;
    end else if (soft_reset) begin
      soft_pend <= 1'b1;
    end else if (soft_apply) begin
      soft_pend <= 1'b0;
    end
  end
  always_ff @(posedge clk) rst_c <= rst || soft_apply;

  // quantization tables: 2 x 64 x 8, natural order, 1 write + 2 read ports
  // (registers with reset to Q=1; 1024 flops, read by two async muxes)
  logic [1023:0] qtab;
  logic [6:0]    qa_quant, qa_hdr;
  genvar gq;
  generate
    for (gq = 0; gq < 128; gq++) begin : g_qtab
      always_ff @(posedge clk) begin
        if (rst) qtab[8*gq +: 8] <= 8'd1;
        else if (qt_we && qt_waddr == 7'(gq)) qtab[8*gq +: 8] <= qt_wdata;
      end
    end
  endgenerate

  // ---------------- frame guard ----------------
  logic [1:0]  sh_mode;
  logic [11:0] sh_width;
  logic [15:0] sh_height;
  logic [25:0] g_data, a_data, c_data, d_data;
  logic        g_valid, g_ready, a_valid, a_ready, c_valid, c_ready, d_valid, d_ready;

  frame_guard u_guard (
    .clk(clk), .rst(rst_c),
    .cfg_enable(cfg_enable && !soft_reset && !soft_pend && !rst_c), .cfg_mode(cfg_mode), .cfg_width(cfg_width), .cfg_height(cfg_height),
    .enc_idle(!inflight && !((cfg_opt || cfg_prog) && opt_busy)), .cfg_extra_bad(prog_too_big),
    .s_tdata(s_axis_tdata), .s_tuser(s_axis_tuser), .s_tlast(s_axis_tlast),
    .s_tvalid(s_axis_tvalid), .s_tready(s_axis_tready),
    .px_data(g_data), .px_valid(g_valid), .px_ready(g_ready),
    .frame_start(frame_start), .sh_mode(sh_mode), .sh_width(sh_width), .sh_height(sh_height),
    .err_pulse(err_pulse), .active(g_active));

  skid_buf #(.W(26)) u_sk0 (.clk(clk), .rst(rst_c), .in_data(g_data), .in_valid(g_valid), .in_ready(g_ready),
                            .out_data(a_data), .out_valid(a_valid), .out_ready(a_ready));
  rgb2ycc u_csc (.clk(clk), .rst(rst_c), .mode(sh_mode != 2'd0),
                 .in_data(a_data), .in_valid(a_valid), .in_ready(a_ready),
                 .out_data(c_data), .out_valid(c_valid), .out_ready(c_ready));
  skid_buf #(.W(26)) u_sk1 (.clk(clk), .rst(rst_c), .in_data(c_data), .in_valid(c_valid), .in_ready(c_ready),
                            .out_data(d_data), .out_valid(d_valid), .out_ready(d_ready));

  // ---------------- strip buffer / block reader ----------------
  logic [10:0] s_data;
  logic        s_valid, s_ready;
  strip_reader u_strip (.clk(clk), .rst(rst_c), .frame_start(frame_start), .mode(sh_mode), .width(sh_width),
                        .in_data(d_data), .in_valid(d_valid), .in_ready(d_ready),
                        .out_data(s_data), .out_valid(s_valid), .out_ready(s_ready));

  // ---------------- DCT ----------------
  logic [24:0] k_data, k2_data;
  logic        k_valid, k_ready, k2_valid, k2_ready;
  dct2d u_dct (.clk(clk), .rst(rst_c), .in_data(s_data), .in_valid(s_valid), .in_ready(s_ready),
               .out_data(k_data), .out_valid(k_valid), .out_ready(k_ready));
  skid_buf #(.W(25)) u_sk2 (.clk(clk), .rst(rst_c), .in_data(k_data), .in_valid(k_valid), .in_ready(k_ready),
                            .out_data(k2_data), .out_valid(k2_valid), .out_ready(k2_ready));

  // ---------------- quantizer ----------------
  logic [20:0] q_data, q2_data;
  logic        q_valid, q_ready, q2_valid, q2_ready;
  quantizer u_quant (.clk(clk), .rst(rst_c), .in_data(k2_data), .in_valid(k2_valid), .in_ready(k2_ready),
                     .qt_addr(qa_quant), .qt_data(qtab[8*qa_quant +: 8]),
                     .out_data(q_data), .out_valid(q_valid), .out_ready(q_ready));
  skid_buf #(.W(21)) u_sk3 (.clk(clk), .rst(rst_c), .in_data(q_data), .in_valid(q_valid), .in_ready(q_ready),
                            .out_data(q2_data), .out_valid(q2_valid), .out_ready(q2_ready));

  // ---------------- entropy coder ----------------
  logic [22:0] y_data;
  logic        y_valid, y_ready;
  // v4.1: a PROGRESSIVE frame's coefficients go to the coefficient buffer instead
  logic        sh_prog, sy_ready, ps_ready;
  assign q2_ready = sh_prog ? ps_ready : sy_ready;
  // v4.2 restart interval (RESTART register, MCUs; ignored for PROGRESSIVE), shadowed per frame
  logic [15:0] cfg_ri, sh_ri;
  symbol_gen u_sym (.clk(clk), .rst(rst_c), .frame_start(frame_start),
                    .ri(sh_ri), .nbm((sh_mode == 2'd0) ? 3'd1 : (sh_mode == 2'd1) ? 3'd3 : 3'd6),
                    .in_data(q2_data), .in_valid(q2_valid && !sh_prog), .in_ready(sy_ready),
                    .out_data(y_data), .out_valid(y_valid), .out_ready(y_ready));
  // ---------------- v4.0 optimize: two passes ----------------
  // pass 1 (frame_start with OPTIMIZE and no tables pending): symbols go to the counters, the
  // output side stays idle; the frame's last symbol starts the table generation; when it is
  // done the next frame (the same image again) is pass 2. A pass-2 frame whose mode / size /
  // restart interval differ from pass 1 is treated as a new pass 1 (v4.2: the interval changes
  // the statistics through the DC predictor resets; B45).
  logic        sh_opt, pass1, p2_ready, gen_go;
  logic [1:0]  p1_mode;
  logic [11:0] p1_width;
  logic [15:0] p1_height, p1_ri;
  logic [2:0]  gen_dly;
  logic        p2_start;
  assign p2_start = cfg_opt && !cfg_prog && p2_ready && sh_mode == p1_mode && sh_width == p1_width && sh_height == p1_height
                    && cfg_ri == p1_ri;
  always_ff @(posedge clk) begin
    gen_go <= 1'b0;
    if (rst_c) begin
      sh_opt <= 1'b0; sh_prog <= 1'b0; sh_ri <= 16'd0; pass1 <= 1'b0; p2_ready <= 1'b0; gen_dly <= 3'd0;
    end else begin
      if (frame_start) begin
        sh_prog  <= cfg_prog;
        sh_ri    <= cfg_prog ? 16'd0 : cfg_ri;
        sh_opt   <= cfg_opt && !cfg_prog;
        pass1    <= cfg_opt && !cfg_prog && !p2_start;
        p2_ready <= 1'b0;
        p1_mode <= sh_mode; p1_width <= sh_width; p1_height <= sh_height; p1_ri <= cfg_ri;
      end
      // the counting pipeline needs 2 clocks after the last symbol
      if (pass1 && y_valid && y_ready && y_data[22]) gen_dly <= 3'd4;
      else if (gen_dly != 3'd0) begin
        gen_dly <= gen_dly - 3'd1;
        if (gen_dly == 3'd1) gen_go <= 1'b1;
      end
      if (opt_done && !sh_prog) begin pass1 <= 1'b0; p2_ready <= 1'b1; end
    end
  end
  // (frame_guard updates sh_* on the same edge as frame_start, so p2_start compares the new
  // frame with the pass-1 values held in p1_*)

  logic [9:0]  cd_raddr;
  logic [20:0] cd_rdata;
  logic [10:0] hv_raddr;
  logic [7:0]  hv_rdata;
  logic [35:0] opt_nvals;
  logic        hy_valid, hy_ready;
  assign hy_valid = y_valid && !pass1;
  assign y_ready  = pass1 ? 1'b1 : hy_ready;
  // ---------------- v4.1 progressive ----------------
  // coefficient buffer (on-chip, PROG_CAPB blocks) -> prog_engine (scan script, per-scan count /
  // table generation / header / emit) -> prog_huff -> the same packer, stuffer and FIFO
  logic                ps_full, ps_full_q, pe_busy;
  logic [PROG_AW-7:0]  ps_nblk;
  logic [PROG_AW-1:0]  pc_raddr;
  logic [11:0]         pc_rdata;
  prog_store #(.CAPB(PROG_CAPB), .AW(PROG_AW)) u_pstore (.clk(clk), .rst(rst_c), .clear(frame_start),
                  .in_data(q2_data), .in_valid(q2_valid && sh_prog), .in_ready(ps_ready),
                  .full(ps_full), .nblocks(ps_nblk), .raddr(pc_raddr), .rdata(pc_rdata));
  always_ff @(posedge clk) ps_full_q <= rst_c ? 1'b0 : ps_full;
  logic        pe_cnt_valid, pe_gen_start, pe_hdr_go, pe_hdr_done, pe_final;
  logic [9:0]  pe_cnt_addr;
  logic [3:0]  pe_gen_mask, pe_mask, pe_ah, pe_al;
  logic [1:0]  pe_ns, pe_c0;
  logic [5:0]  pe_ss, pe_se;
  logic [32:0] pf_data;
  logic        pf_valid, pf_ready;
  prog_engine #(.AW(PROG_AW)) u_peng (.clk(clk), .rst(rst_c), .start(ps_full && !ps_full_q && sh_prog),
                  .mode(sh_mode), .width(sh_width), .height(sh_height),
                  .c_raddr(pc_raddr), .c_rdata(pc_rdata),
                  .cnt_valid(pe_cnt_valid), .cnt_addr(pe_cnt_addr),
                  .gen_start(pe_gen_start), .gen_mask(pe_gen_mask), .gen_done(opt_done),
                  .hdr_go(pe_hdr_go), .hdr_done(pe_hdr_done),
                  .sd_mask(pe_mask), .sd_ns(pe_ns), .sd_c0(pe_c0), .sd_ss(pe_ss), .sd_se(pe_se),
                  .sd_ah(pe_ah), .sd_al(pe_al), .sd_final(pe_final),
                  .f_data(pf_data), .f_valid(pf_valid), .f_ready(pf_ready), .busy(pe_busy));
  // frame size check: blocks = MCUs x blocks per MCU must fit the buffer
  logic [8:0]  pbw;
  logic [12:0] pbh;
  logic [21:0] pprod;
  logic [23:0] pblocks;
  always_ff @(posedge clk) begin
    pbw   <= (cfg_mode == 2'd2) ? 9'((cfg_width[11:0] + 12'd15) >> 4) : 9'((cfg_width[11:0] + 12'd7) >> 3);
    pbh   <= (cfg_mode == 2'd2) ? 13'((cfg_height + 16'd15) >> 4) : 13'((cfg_height + 16'd7) >> 3);
    pprod <= pbw * pbh;
    pblocks <= (cfg_mode == 2'd0) ? {2'd0, pprod} : (cfg_mode == 2'd1) ? {1'b0, pprod, 1'b0} + {2'd0, pprod}
                                                                     : {pprod, 2'b0} + {1'b0, pprod, 1'b0};
    prog_too_big <= cfg_prog && (pblocks > 24'(PROG_CAPB));
  end

  // huff_opt is shared: OPTIMIZE pass 1 or the progressive engine
  logic        cd_ren, he_cd_ren, ph_cd_ren;
  logic [9:0]  he_cd_raddr, ph_cd_raddr;
  assign cd_ren   = sh_prog ? ph_cd_ren : he_cd_ren;
  assign cd_raddr = sh_prog ? ph_cd_raddr : he_cd_raddr;
  huff_opt u_opt (.clk(clk), .rst(rst_c),
                  .cnt_valid(sh_prog ? pe_cnt_valid : (pass1 && y_valid && !(y_data[20] && y_data[19:12] == 8'hF0))),   // not restart tokens
                  .cnt_addr(sh_prog ? pe_cnt_addr : {y_data[21], !y_data[20], y_data[20] ? {4'd0, y_data[15:12]} : y_data[19:12]}),
                  .ld_we(1'b0), .ld_addr(10'd0), .ld_data(30'd0),
                  .gen_start(sh_prog ? pe_gen_start : gen_go),
                  .gen_mask(sh_prog ? pe_gen_mask : ((sh_mode == 2'd0) ? 4'b0011 : 4'b1111)),
                  .busy(opt_busy), .gen_done(opt_done), .gen_err(opt_err), .gen_cycles(opt_cycles),
                  .nvals(opt_nvals), .hv_raddr(hv_raddr), .hv_rdata(hv_rdata),
                  .cd_ren(cd_ren), .cd_raddr(cd_raddr), .cd_rdata(cd_rdata));

  logic [32:0] h_data, h2_data, h3_data, he_data, ph_data;
  logic        h_valid, h_ready, h2_valid, h2_ready, h3_valid, h3_ready, he_valid, ph_valid;
  huff_enc u_huff (.clk(clk), .rst(rst_c), .opt(sh_opt), .in_data(y_data), .in_valid(hy_valid), .in_ready(hy_ready),
                   .out_data(he_data), .out_valid(he_valid), .out_ready(h_ready && !sh_prog),
                   .cd_ren(he_cd_ren), .cd_raddr(he_cd_raddr), .cd_rdata(cd_rdata), .miss(opt_miss));
  prog_huff u_phuff (.clk(clk), .rst(rst_c), .in_data(pf_data), .in_valid(pf_valid), .in_ready(pf_ready),
                     .out_data(ph_data), .out_valid(ph_valid), .out_ready(h_ready && sh_prog),
                     .cd_ren(ph_cd_ren), .cd_raddr(ph_cd_raddr), .cd_rdata(cd_rdata));
  assign h_data  = sh_prog ? ph_data : he_data;
  assign h_valid = sh_prog ? ph_valid : he_valid;
  // code FIFO (512 x 33, 1 EBR): absorbs per-block bursts above 8 bit/sample so the
  // 1 byte/clk packer/output does not stall the pipeline on locally dense blocks
  logic [9:0] h_level;
  out_fifo #(.AW(9), .W(33)) u_cfifo (.clk(clk), .rst(rst_c), .in_data(h_data), .in_valid(h_valid),
                                      .in_ready(h_ready), .out_data(h3_data), .out_valid(h3_valid),
                                      .out_ready(h3_ready), .level(h_level));
  // register slice: keeps the EBR clock-to-out out of the packer's 64-bit shifter path
  skid_buf #(.W(33)) u_sk5 (.clk(clk), .rst(rst_c), .in_data(h3_data), .in_valid(h3_valid), .in_ready(h3_ready),
                            .out_data(h2_data), .out_valid(h2_valid), .out_ready(h2_ready));
  logic [7:0] p_byte, b_byte;
  logic       p_last, p_raw, p_valid, p_ready, b_last, b_valid, b_ready;
  bit_packer u_pack (.clk(clk), .rst(rst_c), .in_data(h2_data), .in_valid(h2_valid), .in_ready(h2_ready),
                     .out_byte(p_byte), .out_last(p_last), .out_raw(p_raw), .out_valid(p_valid), .out_ready(p_ready));
  byte_stuffer u_stuff (.clk(clk), .rst(rst_c), .in_byte(p_byte), .in_last(p_last), .in_raw(p_raw), .in_valid(p_valid),
                        .in_ready(p_ready), .out_byte(b_byte), .out_last(b_last), .out_valid(b_valid),
                        .out_ready(b_ready));
  logic [8:0]  f_data;
  logic        f_valid, f_ready;
  logic [11:0] f_level;
  out_fifo #(.AW(11)) u_fifo (.clk(clk), .rst(rst_c), .in_data({b_last, b_byte}), .in_valid(b_valid),
                              .in_ready(b_ready), .out_data(f_data), .out_valid(f_valid), .out_ready(f_ready),
                              .level(f_level));

  // ---------------- output mux ----------------
  logic mux_busy, file_done, mux_start;
  assign mux_start = frame_start && !(cfg_opt && !cfg_prog && !p2_start);   // no output for a pass-1 frame
  out_mux u_mux (.clk(clk), .rst(rst_c), .frame_start(mux_start), .mode(sh_mode),
                 // opt is sampled in the frame_start cycle, before sh_opt updates
                 .opt(frame_start ? (cfg_opt && !cfg_prog) : sh_opt), .nvals(opt_nvals), .hv_raddr(hv_raddr), .hv_rdata(hv_rdata),
                 .prog(frame_start ? cfg_prog : sh_prog), .hdr_go(pe_hdr_go), .hdr_done(pe_hdr_done),
                 .ri(frame_start ? (cfg_prog ? 16'd0 : cfg_ri) : sh_ri),
                 .sd_mask(pe_mask), .sd_ns(pe_ns), .sd_c0(pe_c0), .sd_ss(pe_ss), .sd_se(pe_se),
                 .sd_ah(pe_ah), .sd_al(pe_al), .sd_final(pe_final),
                 .width(sh_width), .height(sh_height), .qt_addr(qa_hdr), .qt_data(qtab[8*qa_hdr +: 8]),
                 .fifo_data(f_data), .fifo_valid(f_valid), .fifo_ready(f_ready),
                 .m_tdata(m_axis_tdata), .m_tlast(m_axis_tlast), .m_tvalid(m_axis_tvalid),
                 .m_tready(m_axis_tready), .busy(mux_busy), .file_done(file_done));

  // ---------------- counters ----------------
  logic        tlast_fire;
  logic [31:0] c_bytes, c_stall, c_cycles;
  assign tlast_fire = m_axis_tvalid && m_axis_tready && m_axis_tlast;
  always_ff @(posedge clk) begin
    if (rst_c) begin
      inflight <= 1'b0;
      c_bytes  <= 32'd0;
      c_stall  <= 32'd0;
      c_cycles <= 32'd0;
      r_bytes  <= 32'd0;
      r_stall  <= 32'd0;
      r_cycles <= 32'd0;
      r_frames <= 32'd0;
      r_errors <= 32'd0;
    end else begin
      if (frame_start) begin
        inflight <= 1'b1;
        c_bytes  <= 32'd0;
        if (!(cfg_opt && p2_start)) begin          // pass 2 keeps counting from pass 1
          c_stall  <= 32'd0;
          c_cycles <= 32'd1;
        end
      end else if (inflight || p2_ready) begin
        c_cycles <= c_cycles + 32'd1;
        if (s_axis_tvalid && !s_axis_tready) c_stall <= c_stall + 32'd1;
        if (m_axis_tvalid && m_axis_tready) c_bytes <= c_bytes + 32'd1;
      end
      if (opt_done && !sh_prog) inflight <= 1'b0;  // pass 1 done: accept the second copy
      if (tlast_fire) begin
        inflight <= 1'b0;
        r_bytes  <= c_bytes + 32'd1;
        r_stall  <= c_stall;
        r_cycles <= c_cycles + 32'd1;
        r_frames <= r_frames + 32'd1;
      end
      if (err_pulse != 5'd0) r_errors <= r_errors + 32'd1;
    end
  end
  wire unused = &{1'b0, file_done, mux_busy, f_level, h_level, opt_err, ps_nblk, pe_busy};
endmodule
