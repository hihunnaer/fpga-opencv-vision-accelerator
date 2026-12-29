//      // verilator_coverage annotation
        // v2.0 vector unit datapath next to the array (COLS = 8). Driven by the stage-P ASRAM read data (issue + 3)
        // and the sequencer's VPU sideband (kind / first / last / lane / dst, through the issue pipeline):
        //   kind 1 LUT     8 lanes through vpu_lut (16 tables x 256 x 8 b), dst write at P+2 (issue + 5)
        //   kind 2 MEAN    masked lane sum (axis 0: channels of a row) or per-lane sum (axis 1: rows), accumulated;
        //                  on the segment's last word the s32 sums go to the PPU at P+1 (PPU out at issue + 12)
        //   kind 3 SMAX max      lane max tree (P+1), running max (P+2)
        //   kind 4 SMAX exp-sum  idx = max - a, EXP RAM (8 lane copies, 4 x 256 x 32 b) at P+2, RDPOT(e, 12), lane sum
        //                        (P+3), running sum (P+4); on the last word the reciprocal (smax_recip) starts
        //   kind 5 SMAX out      one lane per cycle: e (P+2), recip * e (P+3), SRDHM (P+4), RDPOT(., nbo + 23) - 128 and
        //                        clamp (P+5), the word is written after lane 7 (issue + 9)
        //   kind 6 WCOPY   word j of a tile into an 8 x 64 b buffer; column sums of the weight operand
        // plus the WCOPY write commands (stage I, issue + 1): WSRAM data / constant words and PSRAM bias entries
        // bias_c = B0 - (128 + zp_a) * colsum_c with the template {B0, M, rs} read from PSRAM at the layer start.
        module vpu_core (
            input  logic          clk,
            input  logic          rst,
            input  logic          ce,
            // layer constants
            input  logic [4:0]    lut_slot,
            input  logic [1:0]    exp_slot,
            input  logic          mean_axis,
            input  logic          wc_trans,
            input  logic [8:0]    wc_zpa,
            input  logic [7:0]    wc_negzw,
            // table writes (AXI window MEM_SEL 7: addr < 8192 LUT byte {slot[4:0], index}, 8192.. EXP word)
            input  logic          tab_we,
            input  logic [13:0]   tab_waddr,      // v2.2: [13] = 0 LUT {slot[4:0], index}, 1 EXP
            input  logic [31:0]   tab_wdata,
            // WCOPY template (PSRAM read data)
            input  logic          tmpl_v,
            input  logic [67:0]   ps_rdata,
            // stage P
            input  logic          v_valid,
            input  logic [2:0]    v_kind,
            input  logic          v_first,
            input  logic          v_last,
            input  logic          v_blast,
            input  logic [2:0]    v_lane,
            input  logic [3:0]    v_nl,
            input  logic [10:0]   v_dst,
            input  logic [63:0]   data,
            // WCOPY commands (stage I)
            input  logic          wc_wr,
            input  logic          wc_cw,
            input  logic [2:0]    wc_r,
            input  logic [12:0]   wc_waddr,
            input  logic          wc_pw,
            input  logic [10:0]   wc_paddr,
            // ASRAM dst write (LUT, SOFTMAX)
            output logic          dst_we,
            output logic [10:0]   dst_addr,
            output logic [63:0]   dst_data,
            output logic          dst_blast,
            // MEAN -> PPU
            output logic          mean_v,
            output logic [255:0]  mean_acc,
            output logic          mean_blast,
            output logic [10:0]   mean_dst,
            // WSRAM / PSRAM writes
            output logic          ws_we,
            output logic [12:0]   ws_waddr,
            output logic [63:0]   ws_wdata,
            output logic          ps_we,
            output logic [10:0]   ps_waddr,
            output logic [67:0]   ps_wdata
        );
            genvar l;
            // ================================================================= LUT
            logic lut_in, lut_vo;
            assign lut_in = v_valid && (v_kind == 3'd1);
            logic [63:0] lut_out;
            vpu_lut #(.SLOTS_AW(5)) u_lut (
                .clk(clk), .ce(ce), .we(tab_we && !tab_waddr[13]), .waddr(tab_waddr[12:0]), .wdata(tab_wdata[7:0]),
                .slot(lut_slot), .in_valid(lut_in), .in_data(data), .out_valid(lut_vo), .out_data(lut_out));
            logic [10:0] lut_d1, lut_d2;
            logic lut_b1, lut_b2;
 10627892     always_ff @(posedge clk) begin
 000528         if (ce) begin
 10627364             lut_d1 <= v_dst; lut_d2 <= lut_d1;
 10627364             lut_b1 <= v_blast; lut_b2 <= lut_b1;
                end
            end
        
            // ================================================================= MEAN
            logic m_v, m_first, m_last, m_blast;
            logic [10:0] m_dst;
            logic [10:0] m_sum;
            logic [63:0] m_word;
            logic [10:0] lsum;
            logic [7:0] mlane [0:7];
 000003     always_comb begin
 000003         for (int k = 0; k < 8; k++) mlane[k] = (k < {28'd0, v_nl}) ? data[k*8 +: 8] : 8'd0;
 000003         lsum = (({3'd0, mlane[0]} + {3'd0, mlane[1]}) + ({3'd0, mlane[2]} + {3'd0, mlane[3]})) +
 000003                (({3'd0, mlane[4]} + {3'd0, mlane[5]}) + ({3'd0, mlane[6]} + {3'd0, mlane[7]}));
            end
 10627892     always_ff @(posedge clk) begin
 000066         if (rst) m_v <= 1'b0;
 000528         else if (ce) m_v <= v_valid && (v_kind == 3'd2);
            end
 10627892     always_ff @(posedge clk) begin
 000528         if (ce) begin
 10627364             m_first <= v_first; m_last <= v_last; m_blast <= v_blast; m_dst <= v_dst;
 10627364             m_sum <= lsum; m_word <= data;
                end
            end
            logic [31:0] macc0;
            logic [31:0] mval [0:7];
            logic [31:0] lacc [0:7];
 000003     always_comb begin
 000003         for (int k = 0; k < 8; k++)
 000024             mval[k] = mean_axis ? ((m_first ? 32'd0 : lacc[k]) + {24'd0, m_word[k*8 +: 8]})
 000024                                 : ((m_first ? 32'd0 : macc0) + {21'd0, m_sum});
            end
 10627892     always_ff @(posedge clk) begin
 114456         if (ce && m_v) begin
 114456             macc0 <= mval[0];
 114456             for (int k = 0; k < 8; k++) lacc[k] <= mval[k];
                end
            end
            assign mean_v = m_v && m_last;
            assign mean_blast = m_blast;
            assign mean_dst = m_dst;
            generate
                for (l = 0; l < 8; l = l + 1) begin : g_macc
                    assign mean_acc[l*32 +: 32] = mval[l];
                end
            endgenerate
        
            // ================================================================= SOFTMAX
            logic sm1_v, sm1_first;
            logic [7:0] lmax, mx;
            logic [7:0] mx01, mx23, mx45, mx67, mx03, mx47;
 000003     always_comb begin   // max tree
 000003         mx01 = (data[15:8] > data[7:0]) ? data[15:8] : data[7:0];
 000003         mx23 = (data[31:24] > data[23:16]) ? data[31:24] : data[23:16];
 000003         mx45 = (data[47:40] > data[39:32]) ? data[47:40] : data[39:32];
 000003         mx67 = (data[63:56] > data[55:48]) ? data[63:56] : data[55:48];
 000003         mx03 = (mx23 > mx01) ? mx23 : mx01;
 000003         mx47 = (mx67 > mx45) ? mx67 : mx45;
 000003         lmax = (mx47 > mx03) ? mx47 : mx03;
            end
            logic [7:0] lmax_r;
 10627892     always_ff @(posedge clk) begin
 000066         if (rst) sm1_v <= 1'b0;
 000528         else if (ce) sm1_v <= v_valid && (v_kind == 3'd3);
            end
 10627892     always_ff @(posedge clk) begin
 000528         if (ce) begin
 10627364             lmax_r <= lmax; sm1_first <= v_first;
 013952             if (sm1_v) mx <= (sm1_first || lmax_r > mx) ? lmax_r : mx;
                end
            end
            // EXP RAM: 8 lane copies; lane 0's address is the selected lane's index in the output pass
            logic is_sm2, is_sm3;
            assign is_sm2 = v_valid && (v_kind == 3'd4);
            assign is_sm3 = v_valid && (v_kind == 3'd5);
            logic [7:0] selv;
 000003     always_comb begin
 000003         selv = 8'd0;
 000003         for (int k = 0; k < 8; k++) if (v_lane == k[2:0]) selv = data[k*8 +: 8];
            end
            logic [31:0] e [0:7];
            generate
                for (l = 0; l < 8; l = l + 1) begin : g_exp
                    logic [9:0] ea;
                    logic [7:0] ai;
                    assign ai = (l == 0 && is_sm3) ? selv : data[l*8 +: 8];
 85023136             always_ff @(posedge clk) begin
 004224                 if (ce) ea <= {exp_slot, mx - ai};
                    end
                    sdp_ram #(.DW(32), .AW(10)) u_exp (
                        .clk(clk), .we(tab_we && tab_waddr[13]), .waddr(tab_waddr[9:0]), .wdata(tab_wdata),
                        .re(ce), .raddr(ea), .rdata(e[l]));
                end
            endgenerate
            // pass 2: P+1 address, P+2 e, P+3 lane sum of RDPOT(e, 12), P+4 running sum
            logic s2_v1, s2_v2, s2_f1, s2_f2, s2_l1, s2_l2, s3_v, s3_f, s3_l;
            logic [22:0] es;
            logic [31:0] ssum;
            logic [22:0] es_c;
            // timing: RDPOT(e, 12) per lane (e >= 0: + bit 11) registered at P+3, adder tree at P+4, running sum P+5
            logic [19:0] er12 [0:7];
            logic [19:0] er12_r [0:7];
            logic s2_v3, s2_f3, s2_l3;
 000003     always_comb begin
 000003         for (int k = 0; k < 8; k++) er12[k] = e[k][31:12] + {19'd0, e[k][11]};
 000003         es_c = (({3'd0, er12_r[0]} + {3'd0, er12_r[1]}) + ({3'd0, er12_r[2]} + {3'd0, er12_r[3]})) +
 000003                (({3'd0, er12_r[4]} + {3'd0, er12_r[5]}) + ({3'd0, er12_r[6]} + {3'd0, er12_r[7]}));
            end
            logic rgo;
 10627892     always_ff @(posedge clk) begin
 000066         if (rst) begin
 000066             s2_v1 <= 1'b0; s2_v2 <= 1'b0; s2_v3 <= 1'b0; s3_v <= 1'b0; rgo <= 1'b0;
 000528         end else if (ce) begin
 10627298             s2_v1 <= is_sm2; s2_v2 <= s2_v1; s2_v3 <= s2_v2; s3_v <= s2_v3;
 10627298             rgo <= s3_v && s3_l;
                end
            end
 10627892     always_ff @(posedge clk) begin
 000528         if (ce) begin
 10627364             s2_f1 <= v_first; s2_f2 <= s2_f1; s2_l1 <= v_last; s2_l2 <= s2_l1;
 10627364             s2_f3 <= s2_f2; s2_l3 <= s2_l2;
 10627364             s3_f <= s2_f3; s3_l <= s2_l3;
 10627364             for (int k = 0; k < 8; k++) er12_r[k] <= er12[k];
 10627364             es <= es_c;
 013952             if (s3_v) ssum <= (s3_f ? 32'd0 : ssum) + {9'd0, es};
                end
            end
            logic rdone;
            logic [31:0] recip;
            /* verilator lint_off UNUSEDSIGNAL */
            logic signed [6:0] nbo;          // in [-7, 11]: 23 + nbo is formed modulo 64 from nbo[5:0]
            /* verilator lint_on UNUSEDSIGNAL */
            smax_recip u_recip (.clk(clk), .rst(rst), .ce(ce), .start(rgo), .x(ssum), .done(rdone), .recip(recip), .nbo(nbo));
            /* verilator lint_off UNUSEDSIGNAL */
            logic unused_rdone;
            assign unused_rdone = rdone;
            /* verilator lint_on UNUSEDSIGNAL */
            // pass 3: P+1 address, P+2 e[0], P+3 e registered, P+4 product, P+5 h = SRDHM, P+6 byte, word write at P+6
            // (issue + 9 = SMAX_LAT)
            logic o_v1, o_v2, o_v3, o_v4, o_v5, o_v6;
            logic [2:0] o_ln1, o_ln2, o_ln3, o_ln4, o_ln5;
            logic [10:0] o_d1, o_d2, o_d3, o_d4, o_d5;
            logic o_b1, o_b2, o_b3, o_b4, o_b5;   // (stages 6 / 7 declared below)
            logic [31:0] er;
            logic [63:0] prod;
            logic [31:0] hq;
            logic [5:0] shv;
            logic [55:0] obuf;
            logic [7:0] ob;
            // RDPOT(h, s) for s = nbo + 23 in [16, 34]; h in [0, 2^31)
            // h >= 0, so RDPOT(h, s) = (h >> s) + h[s-1]. Stage S (P+7): shift and round bit registered; stage Y
            // (P+8): y = shifted + bit - 128, clamp to int8
            logic [5:0] sh_c;
            logic [36:0] hm;
            logic [36:0] hsh;
            logic        hrb;
            logic [8:0]  ys_r;      // shifted value, saturated to 9 bits
            logic        ybig_r, yrb_r;
            logic [9:0]  ysum;
 000003     always_comb begin
 000003         sh_c = 6'd23 + {nbo[5:0]};
 000003         hm   = {5'd0, hq};
 000003         hsh  = hm >> shv;
 000003         hrb  = (shv != 6'd0) && hm[shv - 6'd1];
 000003         ysum = {1'b0, ys_r} + {9'd0, yrb_r};
%000000         if (ybig_r || ysum > 10'd255) ob = 8'h7f;
 10627895         else ob = ysum[7:0] ^ 8'h80;          // ysum - 128 as int8
            end
            // timing (v2.0 P&R): the 32x32 product is split into four 16x16 partial products (P+4) summed at P+5,
            // SRDHM at P+6, shift at P+7, byte at P+8, word write at P+8 = issue + 11 (SMAX_LAT 11)
            logic o_v7, o_v8;
            logic [2:0] o_ln6, o_ln7;
            logic [10:0] o_d6, o_d7, o_d8;
            logic o_b6, o_b7, o_b8;
            logic [31:0] pp_hh, pp_hl, pp_lh, pp_ll;
            logic [32:0] pp_mid;
            assign pp_mid = {1'b0, pp_hl} + {1'b0, pp_lh};
            /* verilator lint_off UNUSEDSIGNAL */
            logic [63:0] prn;      // SRDHM of non-negative operands: bits [62:31] of p + 2^30
            /* verilator lint_on UNUSEDSIGNAL */
            assign prn = prod + 64'd1073741824;
 10627892     always_ff @(posedge clk) begin
 000066         if (rst) begin
 000066             o_v1 <= 1'b0; o_v2 <= 1'b0; o_v3 <= 1'b0; o_v4 <= 1'b0; o_v5 <= 1'b0; o_v6 <= 1'b0; o_v7 <= 1'b0;
 000066             o_v8 <= 1'b0;
 000528         end else if (ce) begin
 10627298             o_v1 <= is_sm3; o_v2 <= o_v1; o_v3 <= o_v2; o_v4 <= o_v3; o_v5 <= o_v4; o_v6 <= o_v5; o_v7 <= o_v6;
 10627298             o_v8 <= o_v7 && (o_ln7 == 3'd7);
                end
            end
 10627892     always_ff @(posedge clk) begin
 000528         if (ce) begin
 10627364             o_ln1 <= v_lane; o_ln2 <= o_ln1; o_ln3 <= o_ln2; o_ln4 <= o_ln3; o_ln5 <= o_ln4; o_ln6 <= o_ln5;
 10627364             o_ln7 <= o_ln6;
 10627364             o_d1 <= v_dst; o_d2 <= o_d1; o_d3 <= o_d2; o_d4 <= o_d3; o_d5 <= o_d4; o_d6 <= o_d5; o_d7 <= o_d6;
 10627364             o_d8 <= o_d7;
 10627364             o_b1 <= v_blast; o_b2 <= o_b1; o_b3 <= o_b2; o_b4 <= o_b3; o_b5 <= o_b4; o_b6 <= o_b5; o_b7 <= o_b6;
 10627364             o_b8 <= o_b7;
 10627364             er <= e[0];                                                    // P+3
 10627364             pp_hh <= recip[31:16] * er[31:16];                             // P+4 (both operands >= 0)
 10627364             pp_hl <= recip[31:16] * er[15:0];
 10627364             pp_lh <= recip[15:0] * er[31:16];
 10627364             pp_ll <= recip[15:0] * er[15:0];
 10627364             prod <= {pp_hh, pp_ll} + {15'd0, pp_mid, 16'd0};               // P+5
 10627364             hq <= prn[62:31];                                              // P+6: SRDHM
 10627364             shv <= sh_c;
 10627364             ys_r <= (hsh > 37'd511) ? 9'd511 : hsh[8:0];                   // P+7: shift, round bit
 10627364             ybig_r <= (hsh > 37'd511);
 10627364             yrb_r <= hrb;
 111616             if (o_v7) begin                                                // P+8: byte into the word
 097664                 for (int k = 0; k < 7; k++) if (o_ln7 == k[2:0]) obuf[k*8 +: 8] <= ob ^ 8'h80;
 013952                 if (o_ln7 == 3'd7) sm_word <= {ob ^ 8'h80, obuf};
                    end
                end
            end
            logic [63:0] sm_word;
        
            // ================================================================= WCOPY
            logic [63:0] wbuf [0:7];
            logic [16:0] csum [0:7];
            logic wc_cap;
            assign wc_cap = v_valid && (v_kind == 3'd6);
            logic signed [11:0] wsum;
            logic [10:0] wraw;
 000003     always_comb begin   // sum of the 8 lanes as int8 (a - 128 each): tree over the u8 lanes, then - 1024
 000003         wraw = (({3'd0, data[7:0]} + {3'd0, data[15:8]}) + ({3'd0, data[23:16]} + {3'd0, data[31:24]})) +
 000003                (({3'd0, data[39:32]} + {3'd0, data[47:40]}) + ({3'd0, data[55:48]} + {3'd0, data[63:56]}));
 000003         wsum = $signed({1'b0, wraw}) - 12'sd1024;
            end
 10627892     always_ff @(posedge clk) begin
 041856         if (ce && wc_cap) begin
 041856             wbuf[v_lane] <= data;
 041856             for (int k = 0; k < 8; k++) begin
 161280                 if (!wc_trans)
 161280                     csum[k] <= (v_first ? 17'd0 : csum[k]) + {{9{~data[k*8+7]}}, data[k*8 +: 8] ^ 8'h80};
 021696                 else if (v_lane == k[2:0])
 021696                     csum[k] <= (v_first ? 17'd0 : csum[k]) + {{5{wsum[11]}}, wsum};
 006328                 else if (v_first)
 006328                     csum[k] <= 17'd0;
                    end
                end
            end
            // template
            logic [31:0] b0;
            logic [35:0] mrs;    // {rs, M}
 10627892     always_ff @(posedge clk) begin
 000872         if (ce && tmpl_v) begin b0 <= ps_rdata[31:0]; mrs <= ps_rdata[67:32]; end
            end
            logic [63:0] trw;
 000003     always_comb begin
 000003         for (int k = 0; k < 8; k++) trw[k*8 +: 8] = wbuf[k][wc_r*8 +: 8] ^ 8'h80;
            end
            logic signed [16:0] csel;
 000003     always_comb begin
 000003         csel = 17'sd0;
 000003         for (int k = 0; k < 8; k++) if (wc_r == k[2:0]) csel = $signed(csum[k]);
            end
            logic signed [26:0] bprod;
            assign bprod = $signed({1'b0, wc_zpa}) * csel;
            assign ws_we    = ce && (wc_wr || wc_cw);
            assign ws_waddr = wc_waddr;
            assign ws_wdata = wc_cw ? {8{wc_negzw}} : (wc_trans ? trw : (wbuf[wc_r] ^ 64'h8080808080808080));
            // bias product registered: the PSRAM entry is written one cycle after the stage-I command
            logic pw_r;
            logic [10:0] pwa_r;
            logic signed [26:0] bprod_r;
 10627892     always_ff @(posedge clk) begin
 000066         if (rst) pw_r <= 1'b0;
 000528         else if (ce) pw_r <= wc_pw;
            end
 10627892     always_ff @(posedge clk) begin
 000528         if (ce) begin pwa_r <= wc_paddr; bprod_r <= bprod; end
            end
            assign ps_we    = ce && pw_r;
            assign ps_waddr = pwa_r;
            assign ps_wdata = {mrs, b0 - {{5{bprod_r[26]}}, bprod_r}};
        
            // ================================================================= dst write
 000003     always_comb begin
 000003         dst_we = 1'b0; dst_addr = lut_d2; dst_data = lut_out; dst_blast = lut_b2;
 093566         if (lut_vo) begin
 093566             dst_we = 1'b1;
 013952         end else if (o_v8) begin
 013952             dst_we = 1'b1; dst_addr = o_d8; dst_data = sm_word; dst_blast = o_b8;
                end
            end
        endmodule
        
