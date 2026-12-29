//      // verilator_coverage annotation
        // demosaic -- Malvar-He-Cutler (mode 0) / bilinear (mode 1) demosaic on a
        // win5 5x5 window (docs/spec.md 3.6, golden/isp_ref.py::stage_demosaic).
        //
        // Kernels (x16, MHC), c = centre, n1/s1/w1/e1 = distance-1 orthogonal,
        // n2/s2/w2/e2 = distance-2 orthogonal, d1 = sum of the 4 diagonals:
        //   kg = 8c + 4(n1+s1+w1+e1) - 2(n2+s2+w2+e2)            G at R/B
        //   kh = 10c + 8(w1+e1) - 2(w2+e2) + (n2+s2) - 2 d1       R/B along the row
        //   kv = 10c + 8(n1+s1) - 2(n2+s2) + (w2+e2) - 2 d1       R/B along the column
        //   kd = 12c + 4 d1 - 3(n2+s2+w2+e2)                      B at R / R at B
        //   value = clamp((k + 8) >>> 4, 0, 4095)
        // Bilinear: G=(n1+s1+w1+e1+2)>>2, H=(w1+e1+1)>>1, V=(n1+s1+1)>>1, D=(d1+2)>>2.
        // Site {ry,rx} = {y[0]^phase[1], x[0]^phase[0]}: 0 R, 1 Gr, 2 Gb, 3 B.
        //   R site : R=c G=G B=D     Gr: R=H G=c B=V
        //   Gb site: R=V G=c B=H     B : R=D G=G B=c
        // Bypass: R=G=B=centre. Shift-add only (no multipliers).
        //
        // Latency: 3 ce-cycles (in_valid on ce-edge E0 -> out_valid from ce-edge E3).
        // Every stage register advances only when ce=1. cfa_phase is sampled in
        // stage 1; mode/bypass in stage 3 (all frame-static shadow registers).
        // rst only clears the valid bits. out_rgb = {R[11:0], G[11:0], B[11:0]}.
        module demosaic #(
          parameter SBW = 1
        ) (
          input  logic             clk,
          input  logic             rst,
          input  logic             ce,
          input  logic             in_valid,
          input  logic [25*12-1:0] in_win,
          input  logic [SBW-1:0]   in_sb,
          input  logic [10:0]      in_x,
          input  logic [10:0]      in_y,
          input  logic             in_sof,
          input  logic             in_eol,
          input  logic             in_eof,
          input  logic [1:0]       cfa_phase,
          input  logic             mode,
          input  logic             bypass,
          output logic             out_valid,
          output logic [35:0]      out_rgb,
          output logic [SBW-1:0]   out_sb,
          output logic [10:0]      out_x,
          output logic [10:0]      out_y,
          output logic             out_sof,
          output logic             out_eol,
          output logic             out_eof
        );
 266521781   function automatic [11:0] tap(input [25*12-1:0] w, input integer dy, input integer dx);
 266521781     tap = w[((dy + 2) * 5 + (dx + 2)) * 12 +: 12];
          endfunction
        
          // zero-extend to 20 bits (all kernel arithmetic is 20-bit two's complement)
 1132671784   function automatic [19:0] z20(input [15:0] v);
 1132671784     z20 = {4'd0, v};
          endfunction
        
          // clamp((k + 8) >>> 4, 0, 4095) for a 20-bit signed k
          // r[3:0] is discarded by the >>> 4 of the rounding
          /* verilator lint_off UNUSEDSIGNAL */
 004788   function automatic [11:0] rnd_clamp(input [19:0] k);
            logic [19:0] r;
 004788     r = k + 20'd8;
 2435245     if (r[19])
 2435245       rnd_clamp = 12'd0;
 831309     else if (r[18:16] != 3'd0)
 831309       rnd_clamp = 12'hFFF;
            else
 263244454       rnd_clamp = r[15:4];
          endfunction
          /* verilator lint_on UNUSEDSIGNAL */
        
          // ------------------------------------------------------------------
          // Stage 1: pair / quad sums
          // ------------------------------------------------------------------
          logic [11:0] c, n1, s1, w1, e1, n2, s2, w2, e2;
          logic [12:0] ns1, we1, ns2, we2, dg_a, dg_b;
          logic [13:0] a1, a2, d1;
          logic [15:0] c10, c12;
        
 001197   always_comb begin
 001197     c  = tap(in_win,  0,  0);
 001197     n1 = tap(in_win, -1,  0);
 001197     s1 = tap(in_win,  1,  0);
 001197     w1 = tap(in_win,  0, -1);
 001197     e1 = tap(in_win,  0,  1);
 001197     n2 = tap(in_win, -2,  0);
 001197     s2 = tap(in_win,  2,  0);
 001197     w2 = tap(in_win,  0, -2);
 001197     e2 = tap(in_win,  0,  2);
 001197     ns1  = {1'b0, n1} + {1'b0, s1};
 001197     we1  = {1'b0, w1} + {1'b0, e1};
 001197     ns2  = {1'b0, n2} + {1'b0, s2};
 001197     we2  = {1'b0, w2} + {1'b0, e2};
 001197     dg_a = {1'b0, tap(in_win, -1, -1)} + {1'b0, tap(in_win, -1, 1)};
 001197     dg_b = {1'b0, tap(in_win,  1, -1)} + {1'b0, tap(in_win,  1, 1)};
 001197     a1   = {1'b0, ns1} + {1'b0, we1};
 001197     a2   = {1'b0, ns2} + {1'b0, we2};
 001197     d1   = {1'b0, dg_a} + {1'b0, dg_b};
 001197     c10  = {1'b0, c, 3'd0} + {3'd0, c, 1'b0};
 001197     c12  = {1'b0, c, 3'd0} + {2'd0, c, 2'd0};
          end
        
          logic           s1_valid;
          logic [11:0]    s1_c;
          logic [12:0]    s1_ns1, s1_we1, s1_ns2, s1_we2;
          logic [13:0]    s1_a1, s1_a2, s1_d1;
          logic [15:0]    s1_c10, s1_c12;
          logic [1:0]     s1_site;
          logic [SBW-1:0] s1_sb;
          logic [10:0]    s1_x, s1_y;
          logic           s1_sof, s1_eol, s1_eof;
        
 66626555   always_ff @(posedge clk) begin
 113715     if (rst) s1_valid <= 1'b0;
 1101425     else if (ce) s1_valid <= in_valid;
          end
        
 66626555   always_ff @(posedge clk) begin
 1102622     if (ce) begin
 65523933       s1_c    <= c;
 65523933       s1_ns1  <= ns1;
 65523933       s1_we1  <= we1;
 65523933       s1_ns2  <= ns2;
 65523933       s1_we2  <= we2;
 65523933       s1_a1   <= a1;
 65523933       s1_a2   <= a2;
 65523933       s1_d1   <= d1;
 65523933       s1_c10  <= c10;
 65523933       s1_c12  <= c12;
 65523933       s1_site <= {in_y[0] ^ cfa_phase[1], in_x[0] ^ cfa_phase[0]};
 65523933       s1_sb   <= in_sb;
 65523933       s1_x    <= in_x;
 65523933       s1_y    <= in_y;
 65523933       s1_sof  <= in_sof;
 65523933       s1_eol  <= in_eol;
 65523933       s1_eof  <= in_eof;
            end
          end
        
          // ------------------------------------------------------------------
          // Stage 2: kernels (MHC) and bilinear averages
          // ------------------------------------------------------------------
          logic [19:0] kg, kh, kv, kd;
          // the low bits of the bilinear sums are discarded by the rounding shifts
          /* verilator lint_off UNUSEDSIGNAL */
          logic [13:0] bg_s, bd_s;
          logic [12:0] bh_s, bv_s;
          /* verilator lint_on UNUSEDSIGNAL */
        
 001197   always_comb begin
 001197     kg = z20({1'b0, s1_c, 3'd0}) + z20({s1_a1, 2'd0}) - z20({1'b0, s1_a2, 1'b0});
 001197     kh = z20(s1_c10) + z20({s1_we1, 3'd0}) + z20({3'd0, s1_ns2})
 001197        - z20({2'd0, s1_we2, 1'b0}) - z20({1'b0, s1_d1, 1'b0});
 001197     kv = z20(s1_c10) + z20({s1_ns1, 3'd0}) + z20({3'd0, s1_we2})
 001197        - z20({2'd0, s1_ns2, 1'b0}) - z20({1'b0, s1_d1, 1'b0});
 001197     kd = z20(s1_c12) + z20({s1_d1, 2'd0}) - z20({1'b0, s1_a2, 1'b0}) - z20({2'd0, s1_a2});
 001197     bg_s = s1_a1 + 14'd2;
 001197     bd_s = s1_d1 + 14'd2;
 001197     bh_s = s1_we1 + 13'd1;
 001197     bv_s = s1_ns1 + 13'd1;
          end
        
          logic           s2_valid;
          logic [19:0]    s2_kg, s2_kh, s2_kv, s2_kd;
          logic [11:0]    s2_bg, s2_bh, s2_bv, s2_bd, s2_c;
          logic [1:0]     s2_site;
          logic [SBW-1:0] s2_sb;
          logic [10:0]    s2_x, s2_y;
          logic           s2_sof, s2_eol, s2_eof;
        
 66626555   always_ff @(posedge clk) begin
 113715     if (rst) s2_valid <= 1'b0;
 1101425     else if (ce) s2_valid <= s1_valid;
          end
        
 66626555   always_ff @(posedge clk) begin
 1102622     if (ce) begin
 65523933       s2_kg   <= kg;
 65523933       s2_kh   <= kh;
 65523933       s2_kv   <= kv;
 65523933       s2_kd   <= kd;
 65523933       s2_bg   <= bg_s[13:2];
 65523933       s2_bd   <= bd_s[13:2];
 65523933       s2_bh   <= bh_s[12:1];
 65523933       s2_bv   <= bv_s[12:1];
 65523933       s2_c    <= s1_c;
 65523933       s2_site <= s1_site;
 65523933       s2_sb   <= s1_sb;
 65523933       s2_x    <= s1_x;
 65523933       s2_y    <= s1_y;
 65523933       s2_sof  <= s1_sof;
 65523933       s2_eol  <= s1_eol;
 65523933       s2_eof  <= s1_eof;
            end
          end
        
          // ------------------------------------------------------------------
          // Stage 3: round / clamp, site select
          // ------------------------------------------------------------------
          logic [11:0] mg, mh, mv, md, vg, vh, vv, vd, r_o, g_o, b_o;
        
          assign mg = rnd_clamp(s2_kg);
          assign mh = rnd_clamp(s2_kh);
          assign mv = rnd_clamp(s2_kv);
          assign md = rnd_clamp(s2_kd);
        
 001197   always_comb begin
 893978     if (mode) begin
 893978       vg = s2_bg;
 893978       vh = s2_bh;
 893978       vv = s2_bv;
 893978       vd = s2_bd;
 65733774     end else begin
 65733774       vg = mg;
 65733774       vh = mh;
 65733774       vv = mv;
 65733774       vd = md;
            end
 001197     case (s2_site)
 51182846       2'd0:    begin r_o = s2_c; g_o = vg;   b_o = vd;   end   // R
 6563956       2'd1:    begin r_o = vh;   g_o = s2_c; b_o = vv;   end   // Gr
 2646530       2'd2:    begin r_o = vv;   g_o = s2_c; b_o = vh;   end   // Gb
 6234420       default: begin r_o = vd;   g_o = vg;   b_o = s2_c; end   // B
            endcase
 66627752     if (bypass) begin
%000000       r_o = s2_c;
%000000       g_o = s2_c;
%000000       b_o = s2_c;
            end
          end
        
 66626555   always_ff @(posedge clk) begin
 113715     if (rst) out_valid <= 1'b0;
 1101425     else if (ce) out_valid <= s2_valid;
          end
        
 66626555   always_ff @(posedge clk) begin
 1102622     if (ce) begin
 65523933       out_rgb <= {r_o, g_o, b_o};
 65523933       out_sb  <= s2_sb;
 65523933       out_x   <= s2_x;
 65523933       out_y   <= s2_y;
 65523933       out_sof <= s2_sof;
 65523933       out_eol <= s2_eol;
 65523933       out_eof <= s2_eof;
            end
          end
        endmodule
        
