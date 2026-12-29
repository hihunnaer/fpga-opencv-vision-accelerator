//      // verilator_coverage annotation
        // MIPI CSI-2 receiver (v2.0): D-PHY lane words -> AXI4-Stream video (ISP input).
        //
        //   byte_clk domain                                              | ISP clk domain
        //   4 x csi2_aligner -> csi2_merge -> csi2_packet -> csi2_unpack -> csi2_afifo -> serializer -> m_axis
        //                                     (events)  -> csi2_gcnt x 12 ----------------> CSR (AXI4-Lite)
        //   CSR config -> 2-FF synchronizers (static while enabled) -> byte_clk domain
        //
        // m_axis: TDATA[15:0] = pixel (RAW8/10/12, zero-extended; YUV422 8-bit (DT 0x1E,
        // v2.2): {C, Y} with C = Cb on even, Cr on odd pixels, i.e. the UYVY wire bytes
        // U0 Y0 V0 Y1 as two beats {U0, Y0}, {V0, Y1}), TUSER = SOF (first
        // pixel after an FS), TLAST = EOL (last pixel of a line); it can be stalled by
        // the ISP, the FIFO absorbs the line burst (the sensor cannot be stalled, an
        // overflow drops groups and is counted: docs/design-decisions.md section 13).
        //
        // CSR map (byte addresses, 32-bit registers):
        //   0x00 ID        RO  0x43534932 ("CSI2")
        //   0x04 CTRL      RW  [0] enable, [5:4] lanes (0 = 1, 1 = 2, 2 = 4)
        //   0x08 VC        RW  [1:0]
        //   0x0C DT        RW  [5:0] (0x2A RAW8, 0x2B RAW10, 0x2C RAW12, 0x1E YUV422 8-bit)
        //   0x10 WIDTH     RW  [12:0] pixels per line (expected WC follows from DT)
        //   0x14 HEIGHT    RW  [12:0] lines per frame (FE check)
        //   0x18 STATUS    RW1C [0] FIFO overflow (sticky), [1] lane skew overflow (sticky)
        //   0x1C FRAME_NUM RO  [15:0] frame number of the last FS
        //   0x20..0x4C     RO  16-bit event counters: PACKETS, ECC_CORR, ECC_BAD, CRC_ERR,
        //                      UNKNOWN_DT, WC_ERR, TRUNCATED, FRAMES, VC_SKIP, FIFO_OVF,
        //                      LINE_ERR, SKEW_OVF
        //   0x50 EMB_LINES RO  16-bit counter: embedded-data packets (DT 0x12) accepted (v2.1)
        //   0x54 EMB_INFO  RO  [15:0] WC, [16] CRC ok, [17] truncated, [18] valid (a capture
        //                      happened since reset) of the captured embedded-data packet
        //   0x60..0x7C EMB_DATA0..7 RO  first 32 payload bytes (byte k at EMB_DATA[k/4]
        //                      bits 8(k%4)+7..8(k%4), zero padded) of the first embedded-data
        //                      packet after the most recent FS that had one
        // Config registers may change only while CTRL.enable = 0 (they cross clock
        // domains as static values); enable = 0 holds the byte-side datapath in reset.
        module csi2_rx #(
            parameter SYNC = 0,                   // 1: byte_clk == clk (single-clock build)
            parameter FIFO_AW = 9                 // 512 groups = 2048 pixels
        ) (
            input  logic        clk,
            input  logic        rst,
            input  logic        byte_clk,
            input  logic [31:0] lane_data,        // lane l in [8l+7:8l], deserializer words
            input  logic [3:0]  lane_hs,
            input  logic        lane_ce,          // word strobe (1 with 1:8 gearing; ECP5 IDDRX2F 1:4: every 2nd clock)
            output logic [15:0] m_axis_tdata,
            output logic        m_axis_tuser,
            output logic        m_axis_tlast,
            output logic        m_axis_tvalid,
            input  logic        m_axis_tready,
            // AXI4-Lite CSR (ISP clk)
            /* verilator lint_off UNUSEDSIGNAL */
            input  logic [7:0]  s_axil_awaddr,    // [1:0] ignored (word aligned)
            /* verilator lint_on UNUSEDSIGNAL */
            input  logic        s_axil_awvalid,
            output logic        s_axil_awready,
            /* verilator lint_off UNUSEDSIGNAL */
            input  logic [31:0] s_axil_wdata,     // registers are at most 13 bits wide
            /* verilator lint_on UNUSEDSIGNAL */
            input  logic        s_axil_wvalid,
            output logic        s_axil_wready,
            output logic [1:0]  s_axil_bresp,
            output logic        s_axil_bvalid,
            input  logic        s_axil_bready,
            /* verilator lint_off UNUSEDSIGNAL */
            input  logic [7:0]  s_axil_araddr,
            /* verilator lint_on UNUSEDSIGNAL */
            input  logic        s_axil_arvalid,
            output logic        s_axil_arready,
            output logic [31:0] s_axil_rdata,
            output logic [1:0]  s_axil_rresp,
            output logic        s_axil_rvalid,
            input  logic        s_axil_rready,
            output logic        o_yuv             // DT = YUV422 8-bit (static while enabled)
        );
            logic bclk;
            generate
                if (SYNC) begin : one_clk
                    assign bclk = clk;
                end else begin : two_clk
                    assign bclk = byte_clk;
                end
            endgenerate
            /* verilator lint_off UNUSEDSIGNAL */
            logic unused_bc;
            /* verilator lint_on UNUSEDSIGNAL */
            assign unused_bc = byte_clk;
        
            // ------------------------------------------------------------------
            // CSR (clk domain)
            // ------------------------------------------------------------------
            logic        r_en;
            logic [1:0]  r_lanes, r_vc;
            logic [5:0]  r_dt;
            logic [12:0] r_w, r_h;
            logic [15:0] cnt [0:12];
            logic [255:0] emb_c;
            logic [18:0]  emb_info_c;
            logic [15:0] ovf_at_clr, skew_at_clr, fno_c;
            logic        aw_ok;
            /* verilator lint_off UNUSEDSIGNAL */
            logic [5:0]  cidx6;
            /* verilator lint_on UNUSEDSIGNAL */
            logic [3:0]  cidx;
            assign cidx6 = s_axil_araddr[7:2] - 6'd8;      // 0x20 -> counter 0
            assign cidx  = cidx6[3:0];
            assign aw_ok = s_axil_awvalid && s_axil_wvalid && !s_axil_bvalid;
            assign s_axil_awready = aw_ok;
            assign s_axil_wready  = aw_ok;
            assign s_axil_bresp   = 2'b00;
            assign s_axil_rresp   = 2'b00;
            assign s_axil_arready = !s_axil_rvalid;
 11449199     always_ff @(posedge clk) begin
 013632         if (rst) begin
 013632             r_en <= 1'b0; r_lanes <= 2'd0; r_vc <= 2'd0; r_dt <= 6'h2B; r_w <= 13'd0; r_h <= 13'd0;
 013632             s_axil_bvalid <= 1'b0; s_axil_rvalid <= 1'b0; s_axil_rdata <= '0;
 013632             ovf_at_clr <= '0; skew_at_clr <= '0;
 11435567         end else begin
 001065             if (aw_ok) begin
 001065                 s_axil_bvalid <= 1'b1;
 001065                 case (s_axil_awaddr[7:2])
 000213                     6'h01: begin r_en <= s_axil_wdata[0]; r_lanes <= s_axil_wdata[5:4]; end
 000213                     6'h02: r_vc <= s_axil_wdata[1:0];
 000213                     6'h03: r_dt <= s_axil_wdata[5:0];
 000213                     6'h04: r_w  <= s_axil_wdata[12:0];
 000213                     6'h05: r_h  <= s_axil_wdata[12:0];
%000000                     6'h06: begin
%000000                         if (s_axil_wdata[0]) ovf_at_clr  <= cnt[9];
%000000                         if (s_axil_wdata[1]) skew_at_clr <= cnt[11];
                            end
%000000                     default: ;
                        endcase
                    end
 001065             if (s_axil_bvalid && s_axil_bready) s_axil_bvalid <= 1'b0;
 005325             if (s_axil_arvalid && !s_axil_rvalid) begin
 005325                 s_axil_rvalid <= 1'b1;
 005325                 case (s_axil_araddr[7:2])
 000213                     6'h00: s_axil_rdata <= 32'h4353_4932;
%000000                     6'h01: s_axil_rdata <= {26'd0, r_lanes, 3'd0, r_en};
%000000                     6'h02: s_axil_rdata <= {30'd0, r_vc};
%000000                     6'h03: s_axil_rdata <= {26'd0, r_dt};
%000000                     6'h04: s_axil_rdata <= {19'd0, r_w};
%000000                     6'h05: s_axil_rdata <= {19'd0, r_h};
 000213                     6'h06: s_axil_rdata <= {30'd0, cnt[11] != skew_at_clr, cnt[9] != ovf_at_clr};
 000213                     6'h07: s_axil_rdata <= {16'd0, fno_c};
 002769                     6'h08, 6'h09, 6'h0A, 6'h0B, 6'h0C, 6'h0D, 6'h0E, 6'h0F, 6'h10, 6'h11, 6'h12, 6'h13, 6'h14:
 002769                            s_axil_rdata <= {16'd0, cnt[cidx]};
 000213                     6'h15: s_axil_rdata <= {13'd0, emb_info_c};
 000213                     6'h18: s_axil_rdata <= emb_c[31:0];
 000213                     6'h19: s_axil_rdata <= emb_c[63:32];
 000213                     6'h1A: s_axil_rdata <= emb_c[95:64];
 000213                     6'h1B: s_axil_rdata <= emb_c[127:96];
 000213                     6'h1C: s_axil_rdata <= emb_c[159:128];
 000213                     6'h1D: s_axil_rdata <= emb_c[191:160];
 000213                     6'h1E: s_axil_rdata <= emb_c[223:192];
 000213                     6'h1F: s_axil_rdata <= emb_c[255:224];
%000000                     default: s_axil_rdata <= 32'd0;
                        endcase
                    end
 005325             if (s_axil_rvalid && s_axil_rready) s_axil_rvalid <= 1'b0;
                end
            end
        
            // ------------------------------------------------------------------
            // byte_clk domain: reset / config synchronizers
            // ------------------------------------------------------------------
            logic        b_rst, b_rst1, b_en;
            logic [1:0]  b_lanes, b_vc;
            logic [5:0]  b_dt;
            logic [12:0] b_w, b_h;
            logic [36:0] cfg_q1, cfg_q2;
            logic [36:0] cfg_c;
            assign cfg_c = {r_en, r_lanes, r_vc, r_dt, r_w, r_h};
            generate
                if (SYNC) begin : cs
 11449199             always_ff @(posedge bclk) begin b_rst1 <= rst; b_rst <= rst; end
                    assign cfg_q2 = cfg_c;
                    assign cfg_q1 = cfg_c;
                end else begin : ca
 58313579             always_ff @(posedge bclk) begin
 58313579                 b_rst1 <= rst; b_rst <= b_rst1;
 58313579                 cfg_q1 <= cfg_c; cfg_q2 <= cfg_q1;
                    end
                end
            endgenerate
            assign {b_en, b_lanes, b_vc, b_dt, b_w, b_h} = cfg_q2;
            logic dp_rst;                          // byte datapath reset (also while disabled)
 11449199     always_ff @(posedge bclk) dp_rst <= b_rst || !b_en;
            // expected WC and unpacker mode from DT
            logic [15:0] b_wc;
            logic [1:0]  b_mode;
 11449199     always_ff @(posedge bclk) begin
 11449199         case (b_dt)
 375113             6'h2A: begin b_mode <= 2'd0; b_wc <= {3'd0, b_w}; end
 458117             6'h1E: begin b_mode <= 2'd0; b_wc <= {2'd0, b_w, 1'b0}; end      // YUV422 8-bit: bytes, 2 per pixel
 8483643             6'h2B: begin b_mode <= 2'd1; b_wc <= {3'd0, b_w} + {5'd0, b_w[12:2]}; end
 2132326             default: begin b_mode <= 2'd2; b_wc <= {3'd0, b_w} + {4'd0, b_w[12:1]}; end
                endcase
            end
        
            // ------------------------------------------------------------------
            // byte_clk domain: datapath
            // ------------------------------------------------------------------
            logic [3:0]  al_v, al_hs, al_lock;
            logic [31:0] al_d;
            genvar g;
            generate
                for (g = 0; g < 4; g = g + 1) begin : lane
                    csi2_aligner u_al (.clk(bclk), .rst(dp_rst), .ce(lane_ce), .hs(lane_hs[g]), .din(lane_data[8*g +: 8]),
                                       .valid(al_v[g]), .dout(al_d[8*g +: 8]), .hs_d(al_hs[g]), .locked(al_lock[g]));
                end
            endgenerate
            /* verilator lint_off UNUSEDSIGNAL */
            logic [3:0] unused_lock;
            /* verilator lint_on UNUSEDSIGNAL */
            assign unused_lock = al_lock;
        
            logic        mv, meob, skew_ovf;
            logic [31:0] md;
            logic [2:0]  mn;
            csi2_merge u_merge (.clk(bclk), .rst(dp_rst), .lanes(b_lanes), .l_valid(al_v), .l_data(al_d), .l_hs(al_hs),
                                .o_valid(mv), .o_data(md), .o_n(mn), .o_eob(meob), .o_ovf(skew_ovf));
        
            logic        pv, le, tr, fs;
            logic [31:0] pd;
            logic [2:0]  pn;
            logic [15:0] fno;
            logic [9:0]  ev;
            logic        ev_emb, ev_v, e_st, e_end, e_ok, e_tr;
            logic [15:0] e_wc;
            csi2_packet u_pkt (.clk(bclk), .rst(dp_rst), .cfg_vc(b_vc), .cfg_dt(b_dt), .cfg_wc(b_wc), .cfg_height(b_h),
                               .i_valid(mv), .i_data(md), .i_n(mn), .i_eob(meob),
                               .p_valid(pv), .p_data(pd), .p_n(pn), .o_line_end(le), .o_trunc(tr), .o_fs(fs), .o_fno(fno),
                               .e_valid(ev_v), .o_emb_start(e_st), .o_emb_wc(e_wc), .o_emb_end(e_end), .o_emb_ok(e_ok),
                               .o_emb_trunc(e_tr), .ev_emb(ev_emb),
                               .ev_pkt(ev[0]), .ev_ecc_corr(ev[1]), .ev_ecc_bad(ev[2]), .ev_crc_err(ev[3]),
                               .ev_unknown_dt(ev[4]), .ev_wc_err(ev[5]), .ev_trunc(ev[6]), .ev_frame(ev[7]),
                               .ev_vc_skip(ev[8]), .ev_line_err(ev[9]));
        
            logic        gv;
            logic [51:0] gd;
            csi2_unpack u_unp (.clk(bclk), .rst(dp_rst), .mode(b_mode), .p_valid(pv), .p_data(pd), .p_n(pn),
                               .line_end(le), .trunc(tr), .fs(fs), .g_valid(gv), .g_data(gd));
        
            // ------------------------------------------------------------------
            // CDC FIFO
            // ------------------------------------------------------------------
            logic        f_full, f_ovf, f_empty, f_re;
            logic [51:0] f_q;
            csi2_afifo #(.W(52), .AW(FIFO_AW), .SYNC(SYNC)) u_fifo (
                .wclk(bclk), .wrst(b_rst), .w_en(gv), .w_data(gd), .w_full(f_full), .w_ovf(f_ovf),
                .rclk(clk), .rrst(rst), .r_en(f_re), .r_data(f_q), .r_empty(f_empty));
            /* verilator lint_off UNUSEDSIGNAL */
            logic unused_full;
            /* verilator lint_on UNUSEDSIGNAL */
            assign unused_full = f_full;
        
            // counters (byte_clk -> clk, gray coded)
            logic [12:0] inc;
            assign inc = {ev_emb, skew_ovf, ev[9], f_ovf, ev[8:0]};
            genvar c;
            generate
                for (c = 0; c < 13; c = c + 1) begin : ctr
                    csi2_gcnt #(.W(16), .SYNC(SYNC)) u_c (.sclk(bclk), .srst(b_rst), .inc(inc[c]), .dclk(clk), .drst(rst),
                                                        .count(cnt[c]));
                end
            endgenerate
        
            // frame number: toggle handshake (changes once per frame, stable long before it is sampled)
            logic        f_tog, ft1, ft2, ft3;
            logic [15:0] fno_b;
 11449199     always_ff @(posedge bclk) begin
 013632         if (b_rst) begin f_tog <= 1'b0; fno_b <= '0; end
 000601         else if (fs) begin f_tog <= ~f_tog; fno_b <= fno; end
            end
 11449199     always_ff @(posedge clk) begin
 013632         if (rst) begin ft1 <= 1'b0; ft2 <= 1'b0; ft3 <= 1'b0; fno_c <= '0; end
 11435567         else begin
 11435567             ft1 <= f_tog; ft2 <= ft1; ft3 <= ft2;
 000601             if (ft2 != ft3) fno_c <= fno_b;
                end
            end
        
            // ------------------------------------------------------------------
            // embedded data (v2.1): the first embedded-data packet after each FS is captured
            // (32 bytes + WC / CRC ok / truncated) and handed to the clk domain with a toggle.
            // The bank is written only between that packet's header and its outcome and the
            // next capture needs another FS, so it is stable for a frame after the toggle.
            // ------------------------------------------------------------------
            logic         e_arm, e_cap, e_tog, et1, et2, et3;
            logic [255:0] e_buf;
            logic [15:0]  e_wcb;
            logic         e_okb, e_trb;
            logic [5:0]   e_pos;                   // byte position (payload words are 4-byte aligned)
            logic [31:0]  e_word;
 000213     always_comb begin
 000213         e_word = pd;
 364688         if (pn < 3'd4) e_word[31:24] = 8'd0;
 366147         if (pn < 3'd3) e_word[23:16] = 8'd0;
 528383         if (pn < 3'd2) e_word[15:8]  = 8'd0;
            end
 11449199     always_ff @(posedge bclk) begin
 3553928         if (dp_rst) begin
 7895271             e_arm <= 1'b0; e_cap <= 1'b0; e_pos <= '0;
 3553928         end else begin
 000601             if (fs) e_arm <= 1'b1;
 000394             if (e_st && e_arm) begin
 000394                 e_arm <= 1'b0; e_cap <= 1'b1; e_pos <= '0;
                    end
 002592             if (ev_v && e_cap && !e_pos[5]) e_pos <= e_pos + 6'd4;
 000394             if (e_end && e_cap) e_cap <= 1'b0;
                end
            end
            // bank and toggle: hard reset only (the last capture stays readable while disabled)
            // one enable per 32-bit word (a variable part-select e_buf[32*pos +: 32] became a 256-bit
            // shifter: +4,200 LUT4 and byte_clk 64 MHz at the first P&R, bug_log #39)
            logic e_clr, e_wr;
            assign e_clr = e_st && e_arm && !dp_rst;
            assign e_wr  = ev_v && e_cap && !e_pos[5] && !dp_rst;
            genvar ew;
            generate
                for (ew = 0; ew < 8; ew = ew + 1) begin : ebw
 91593592             always_ff @(posedge bclk) begin
 112208                 if (b_rst || e_clr)                         e_buf[32*ew +: 32] <= '0;
 002592                 else if (e_wr && e_pos[4:2] == 3'(ew))      e_buf[32*ew +: 32] <= e_word;
                    end
                end
            endgenerate
 11449199     always_ff @(posedge bclk) begin
 013632         if (b_rst) begin
 013632             e_wcb <= '0; e_okb <= 1'b0; e_trb <= 1'b0; e_tog <= 1'b0;
 11435567         end else begin
 000394             if (e_clr) e_wcb <= e_wc;
 000394             if (e_end && e_cap && !dp_rst) begin e_okb <= e_ok; e_trb <= e_tr; e_tog <= ~e_tog; end
                end
            end
 11449199     always_ff @(posedge clk) begin
 013632         if (rst) begin
 013632             et1 <= 1'b0; et2 <= 1'b0; et3 <= 1'b0; emb_c <= '0; emb_info_c <= '0;
 11435567         end else begin
 11435567             et1 <= e_tog; et2 <= et1; et3 <= et2;
 000394             if (et2 != et3) begin
 000394                 emb_c <= e_buf;
 000394                 emb_info_c <= {1'b1, e_trb, e_okb, e_wcb};
                    end
                end
            end
            // ------------------------------------------------------------------
            // clk domain: group -> pixels (one prefetched group)
            // ------------------------------------------------------------------
            logic        rd_pend, nxv, gv_c;
            logic [51:0] nx, gc;
            logic [1:0]  idx;
            logic        last_px, take_next, yuv;
            // YUV422: a 4-byte group (U0, Y0, V0, Y1 = bytes 0..3) is two beats; n-1 is 3 (2 beats) or 1 (1 beat)
 11449199     always_ff @(posedge clk) yuv <= (r_dt == 6'h1E);
            assign o_yuv     = yuv;
            assign last_px   = yuv ? (idx == {1'b0, gc[49]}) : (idx == gc[49:48]);
            assign take_next = !gv_c || (m_axis_tvalid && m_axis_tready && last_px);
            assign f_re      = !f_empty && !rd_pend && (!nxv || take_next);
 11449199     always_ff @(posedge clk) begin
 013632         if (rst) begin
 013632             rd_pend <= 1'b0; nxv <= 1'b0; gv_c <= 1'b0; idx <= 2'd0; nx <= '0; gc <= '0;
 11435567         end else begin
 11435567             rd_pend <= f_re;
 840679             if (take_next) begin
 173618                 if (nxv) begin
 173618                     gc <= nx; gv_c <= 1'b1; idx <= 2'd0;
 173618                     nxv <= rd_pend;
 173618                     if (rd_pend) nx <= f_q;
 020268                 end else if (rd_pend) begin
 020268                     gc <= f_q; gv_c <= 1'b1; idx <= 2'd0;
 10401002                 end else begin
 10401002                     gv_c <= 1'b0;
                        end
 840679             end else begin
 278287                 if (m_axis_tvalid && m_axis_tready) idx <= idx + 2'd1;
 173618                 if (rd_pend) begin nx <= f_q; nxv <= 1'b1; end
                    end
                end
            end
            assign m_axis_tvalid = gv_c;
            // explicit 4:1 pixel mux (a variable part-select gc[12*idx +: 12] made yosys infer a
            // MULT18X18D for 12*idx, on the ISP-clock critical path - bug_log #37)
            logic [11:0] px_sel;
 000213     always_comb begin
 000213         case (idx)
 8229164             2'd0: px_sel = gc[11:0];
 1279329             2'd1: px_sel = gc[23:12];
 249754             2'd2: px_sel = gc[35:24];
 1691165             default: px_sel = gc[47:36];
                endcase
            end
            assign m_axis_tdata  = !yuv ? {4'd0, px_sel} :
                                   idx[0] ? {gc[31:24], gc[43:36]} : {gc[7:0], gc[19:12]};
            assign m_axis_tuser  = gc[51] && (idx == 2'd0);
            assign m_axis_tlast  = gc[50] && last_px;
        endmodule
        
