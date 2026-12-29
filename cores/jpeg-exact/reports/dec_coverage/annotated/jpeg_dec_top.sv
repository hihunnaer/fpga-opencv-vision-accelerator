//      // verilator_coverage annotation
        // jpeg_dec_top: baseline JPEG decoder (v3.0). JFIF bytes in (AXI4-Stream, TLAST ends a file),
        // raster pixels out (AXI4-Stream video). Pixels equal Pillow 13.0.0 / libjpeg-turbo 3.2.0.
        // See docs/dec_spec.md.
        module jpeg_dec_top (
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
          // JFIF bytes
          input  logic [7:0]  s_axis_tdata,
          input  logic        s_axis_tlast,
          input  logic        s_axis_tvalid,
          output logic        s_axis_tready,
          // pixels
          output logic [23:0] m_axis_tdata,
          output logic        m_axis_tuser,
          output logic        m_axis_tlast,
          output logic        m_axis_tvalid,
          input  logic        m_axis_tready
        );
          // ---------------- registers ----------------
          logic        enable, outfmt, soft_req, soft_pend, rst_c;
          logic [5:0]  sticky;              // [5] = STATUS bit13: warning, a Huffman code matched nothing
          logic [2:0]  errcode;
          logic [31:0] r_frames, r_errors, r_cycles, r_symbols, r_scan;
          logic        wr;
          assign wr             = s_axil_awvalid && s_axil_wvalid && !s_axil_bvalid;
          assign s_axil_awready = wr;
          assign s_axil_wready  = wr;
          assign s_axil_bresp   = 2'b00;
          assign s_axil_rresp   = 2'b00;
          assign s_axil_arready = s_axil_arvalid && !s_axil_rvalid;
        
          logic [11:0] f_w;
          logic [15:0] f_h;
          logic [1:0]  f_mode;
          logic        p_busy, o_idle, h_done;
          logic        p_err, h_err, p_soi_beat, h_warn;
          logic [2:0]  p_code, h_code;
          logic        frame_done, scan_start;
          logic [31:0] symbols;
          logic        file_err;               // the current file had an error
        
          // soft reset: applied when the decoder is idle between files
          logic busy;
          assign busy = p_busy || !o_idle;
          // a soft reset is applied between files: while it is requested or pending, the parser may
          // finish the file it is in, but must not take the first byte of the next one (it would be
          // lost to the reset; review finding, bug B32). Holding input mid-file would deadlock.
          logic p_tready, hold_in;
          assign hold_in       = (soft_req || soft_pend || rst_c) && !p_busy;
          assign s_axis_tready = p_tready && !hold_in;
 8891937   always_ff @(posedge clk) begin
 024000     if (rst) soft_pend <= 1'b0;
 001504     else if (soft_req) soft_pend <= 1'b1;
 001504     else if (soft_pend && !busy) soft_pend <= 1'b0;
 8891937     rst_c <= rst || (soft_pend && !busy);
          end
        
 8891937   always_ff @(posedge clk) begin
 8891937     soft_req <= 1'b0;
 024000     if (rst) begin
 024000       s_axil_bvalid <= 1'b0;
 024000       s_axil_rvalid <= 1'b0;
 024000       enable  <= 1'b0;
 024000       outfmt  <= 1'b0;
 024000       sticky  <= 6'd0;
 024000       errcode <= 3'd0;
 8867937     end else begin
 000013       if (h_warn) sticky[5] <= 1'b1;
 000472       if (p_err || h_err) begin
 000472         errcode <= p_err ? p_code : h_code;
 000472         case (p_err ? p_code : h_code)
 000356           3'd1, 3'd3: sticky[1] <= 1'b1;
 000059           3'd2:       sticky[0] <= 1'b1;
 000012           3'd4, 3'd7: sticky[2] <= 1'b1;
 000045           3'd5:       sticky[3] <= 1'b1;
%000000           default:    sticky[4] <= 1'b1;
                endcase
              end
 003254       if (wr) begin
 003254         s_axil_bvalid <= 1'b1;
 003254         case (s_axil_awaddr[7:2])
 003004           6'h02: begin enable <= s_axil_wdata[0]; soft_req <= s_axil_wdata[1]; outfmt <= s_axil_wdata[2]; end
 000250           6'h08: sticky <= sticky & ~s_axil_wdata[13:8];
%000000           default: ;
                endcase
 003254       end else if (s_axil_bvalid && s_axil_bready) begin
 003254         s_axil_bvalid <= 1'b0;
              end
 016568       if (s_axil_arready) begin
 016568         s_axil_rvalid <= 1'b1;
 016568         case (s_axil_araddr[7:2])
 000060           6'h00: s_axil_rdata <= 32'h4A504744;
 000060           6'h01: s_axil_rdata <= 32'h00030000;
 000060           6'h02: s_axil_rdata <= {29'd0, outfmt, 1'b0, enable};
 001686           6'h03: s_axil_rdata <= {20'd0, f_w};
 001686           6'h04: s_axil_rdata <= {16'd0, f_h};
 000936           6'h05: s_axil_rdata <= {30'd0, f_mode};
 003934           6'h08: s_axil_rdata <= {18'd0, sticky, 7'd0, busy || soft_pend};
 001778           6'h09: s_axil_rdata <= {29'd0, errcode};
 000936           6'h0A: s_axil_rdata <= r_symbols;
 000936           6'h0B: s_axil_rdata <= r_cycles;
 001780           6'h0C: s_axil_rdata <= r_frames;
 001780           6'h0D: s_axil_rdata <= r_errors;
 000936           6'h0E: s_axil_rdata <= r_scan;
%000000           default: s_axil_rdata <= 32'd0;
                endcase
 016568       end else if (s_axil_rvalid && s_axil_rready) begin
 016568         s_axil_rvalid <= 1'b0;
              end
 003004       if (rst_c) begin                  // soft reset: status and error code start clean too
 003004         sticky  <= 6'd0;
 003004         errcode <= 3'd0;
              end
            end
          end
        
          // ---------------- datapath ----------------
          logic        qt_we, hb_we, hv_we, h_build;
          logic [7:0]  qt_waddr, qt_wdata, hb_data, hv_idx, hv_data;
          logic [1:0]  hb_sel;
          logic [3:0]  hb_idx;
          logic [5:0]  f_tq;
          logic [2:0]  f_td, f_ta;
          logic [8:0]  f_mcux;
          logic [12:0] f_mcuy;
          logic        f_rgb, scan_rst, rst_ack;
          logic [15:0] f_ri;
          logic [2:0]  rst_idx;
          logic [7:0]  sb_data;
          logic        sb_valid, sb_ready, scan_end;
        
          dec_parser u_parse (
            .clk(clk), .rst(rst_c), .enable(enable),
            .s_tdata(s_axis_tdata), .s_tlast(s_axis_tlast), .s_tvalid(s_axis_tvalid && !hold_in), .s_tready(p_tready),
            .out_idle(o_idle), .huff_done(h_done),
            .qt_we(qt_we), .qt_waddr(qt_waddr), .qt_wdata(qt_wdata),
            .hb_we(hb_we), .hb_sel(hb_sel), .hb_idx(hb_idx), .hb_data(hb_data),
            .hv_we(hv_we), .hv_idx(hv_idx), .hv_data(hv_data), .h_build(h_build),
            .f_w(f_w), .f_h(f_h), .f_mode(f_mode), .f_tq(f_tq), .f_td(f_td), .f_ta(f_ta),
            .f_mcux(f_mcux), .f_mcuy(f_mcuy), .f_rgb(f_rgb), .f_ri(f_ri), .scan_start(scan_start),
            .scan_rst(scan_rst), .rst_idx(rst_idx), .rst_ack(rst_ack),
            .sb_data(sb_data), .sb_valid(sb_valid), .sb_ready(sb_ready), .scan_end(scan_end),
            .err_pulse(p_err), .err_code(p_code), .busy(p_busy), .soi_beat(p_soi_beat));
        
          logic [25:0] c_data;
          logic        c_valid, c_ready;
          logic [21:0] nmcu;
 8891937   always_ff @(posedge clk) nmcu <= 22'(f_mcux * f_mcuy);   // constant during a scan (B31)
          dec_huff u_huff (
            .clk(clk), .rst(rst_c),
            .hb_we(hb_we), .hb_sel(hb_sel), .hb_idx(hb_idx), .hb_data(hb_data),
            .hv_we(hv_we), .hv_idx(hv_idx), .hv_data(hv_data), .h_build(h_build),
            .start(scan_start), .mode(f_mode), .td(f_td), .ta(f_ta), .nmcu(nmcu),
            .sb_data(sb_data), .sb_valid(sb_valid), .sb_ready(sb_ready), .scan_end(scan_end),
            .ri(f_ri), .scan_rst(scan_rst), .rst_idx(rst_idx), .rst_ack(rst_ack),
            .c_data(c_data), .c_valid(c_valid), .c_ready(c_ready),
            .done(h_done), .err_pulse(h_err), .err_code(h_code), .warn_pulse(h_warn), .symbols(symbols));
        
          logic [7:0] s_data;
          logic       s_valid, s_ready;
          dec_idct u_idct (
            .clk(clk), .rst(rst_c), .start(scan_start),
            .qt_we(qt_we), .qt_waddr(qt_waddr), .qt_wdata(qt_wdata), .tq(f_tq),
            .c_data(c_data), .c_valid(c_valid), .c_ready(c_ready),
            .s_data(s_data), .s_valid(s_valid), .s_ready(s_ready));
        
          dec_out u_out (
            .clk(clk), .rst(rst_c), .start(scan_start), .w(f_w), .h(f_h), .mode(f_mode),
            .mcux(f_mcux), .mcuy(f_mcuy), .outfmt(outfmt), .rgb(f_rgb),
            .s_data(s_data), .s_valid(s_valid), .s_ready(s_ready),
            .m_tdata(m_axis_tdata), .m_tuser(m_axis_tuser), .m_tlast(m_axis_tlast),
            .m_tvalid(m_axis_tvalid), .m_tready(m_axis_tready),
            .idle(o_idle), .frame_done(frame_done));
        
          // ---------------- counters ----------------
          logic        in_file, in_scan;
          logic [31:0] c_cyc, c_scan;
 8891937   always_ff @(posedge clk) begin
 025504     if (rst_c) begin
 025504       in_file  <= 1'b0;
 025504       in_scan  <= 1'b0;
 025504       file_err <= 1'b0;
 025504       r_frames <= 32'd0;
 025504       r_errors <= 32'd0;
 025504       r_cycles <= 32'd0;
 025504       r_symbols <= 32'd0;
 025504       r_scan   <= 32'd0;
 025504       c_cyc    <= 32'd0;
 025504       c_scan   <= 32'd0;
 8866433     end else begin
 002067       if (p_soi_beat) begin                       // first byte of a file (parser in S_SOI0)
 002067         in_file <= 1'b1;
 002067         c_cyc   <= 32'd1;
 002067         file_err <= 1'b0;
 3347336       end else if (in_file) begin
 3347336         c_cyc <= c_cyc + 32'd1;
              end
 001640       if (scan_start) begin in_scan <= 1'b1; c_scan <= 32'd0; end
 1242394       else if (in_scan) c_scan <= c_scan + 32'd1;
 001640       if (h_done && in_scan) begin
 001640         in_scan  <= 1'b0;
 001640         r_scan   <= c_scan;
 001640         r_symbols <= symbols;
              end
 000472       if (p_err || h_err) begin
 000472         if (!file_err) r_errors <= r_errors + 32'd1;
 000472         file_err <= 1'b1;
              end
 001640       if (frame_done) begin
 001640         r_frames <= r_frames + 32'd1;
 001640         r_cycles <= c_cyc;
 001640         in_file  <= 1'b0;
              end
              // a file that ends without a frame (header error): close the cycle window
 000427       if (p_err && !in_scan) in_file <= 1'b0;
            end
          end
          wire unused = &{1'b0, s_axil_wstrb, s_axil_awaddr[1:0], s_axil_araddr[1:0], s_axil_wdata[31:14], s_axil_wdata[7:3]};
        endmodule
        
