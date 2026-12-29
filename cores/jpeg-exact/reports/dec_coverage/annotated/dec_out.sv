//      // verilator_coverage annotation
        // dec_out: block samples -> strip memories -> raster pixels (AXI4-Stream video).
        //   writer   : 64 samples per block in MCU order into Y (3 slots x 16 rows x 2048) and Cb/Cr
        //              (4 slots x 8 rows x 2048) simple dual-port memories; a strip may be written
        //              only when its slots are no longer needed (strip <= output strips done + 2)
        //   upsampler: 4:2:0 only. Per output row, libjpeg-turbo h2v2_fancy_upsample (triangle
        //              filter, bias 8 / 7, context rows/columns replicated at the frame edges;
        //              plain replication when the chroma width is <= 2) into a double-buffered
        //              row buffer (2 x 2048 x {Cr, Cb})
        //   output   : 1 pixel / clock: Y (+ Cb/Cr or the upsampled row) -> jdcolor ycc_rgb_convert
        //              -> m_axis {R, B, G} (UG934) / gray / YCbCr; TUSER = SOF, TLAST = EOL.
        module dec_out (
          input  logic        clk,
          input  logic        rst,
          input  logic        start,          // frame start (config valid)
          input  logic [11:0] w,
          input  logic [15:0] h,
          input  logic [1:0]  mode,           // 0 gray, 1 4:4:4, 2 4:2:0, 3 4:2:2
          input  logic [8:0]  mcux,
          input  logic [12:0] mcuy,
          input  logic        outfmt,         // 0 RGB, 1 YCbCr (raw components)
          input  logic        rgb,            // the file's components are R, G, B: no colour conversion
          // samples from dec_idct
          input  logic [7:0]  s_data,
          input  logic        s_valid,
          output logic        s_ready,
          // pixels
          output logic [23:0] m_tdata,
          output logic        m_tuser,
          output logic        m_tlast,
          output logic        m_tvalid,
          input  logic        m_tready,
          output logic        idle,           // no frame in progress
          output logic        frame_done      // pulse: last pixel accepted
        );
          logic is420, is422, isup;
          assign is420 = (mode == 2'd2);
          assign is422 = (mode == 2'd3);        // Y 2x1, chroma 1x1: MCU 16 x 8, h2v1 upsampling
          assign isup  = is420 || is422;        // chroma goes through the upsampler
        
          // ---------------- memories ----------------
          logic [7:0]  ymem  [0:98303];
          logic [7:0]  cbmem [0:65535];
          logic [7:0]  crmem [0:65535];
          logic        y_we, c_we;
          logic [16:0] y_wa, y_ra;
          logic [15:0] c_wa, c_ra;
          logic [7:0]  y_wd, y_rd, cb_rd, cr_rd;
          logic        c_is_cr;
 8891937   always_ff @(posedge clk) begin
 898368     if (y_we) ymem[y_wa] <= y_wd;
 298560     if (c_we && !c_is_cr) cbmem[c_wa] <= y_wd;
 298560     if (c_we &&  c_is_cr) crmem[c_wa] <= y_wd;
          end
          logic y_re, c_re;
 8891937   always_ff @(posedge clk) begin
 575687     if (y_re) y_rd <= ymem[y_ra];
 261365     if (c_re) begin
 8630572       cb_rd <= cbmem[c_ra];
 8630572       cr_rd <= crmem[c_ra];
            end
          end
        
          // ---------------- writer ----------------
          logic        active;
          logic [12:0] wr_done, out_done;    // strips completed by the writer / by the output
          logic [12:0] ws_strip;
          logic [1:0]  ws_sy, ws_sc;         // slots of the strip being written (mod 3 / mod 4)
          logic [8:0]  wmx;
          logic [2:0]  wblk, nblk_m1;
          logic [2:0]  wr, wc;
          assign nblk_m1 = is420 ? 3'd5 : (is422 ? 3'd3 : (mode == 2'd1 ? 3'd2 : 3'd0));
          logic [1:0]  wcomp;
          logic        wyy, wxx;
 001500   always_comb begin
 2686965     if (is420) begin
 2686965       wcomp = wblk[2] ? (wblk[0] ? 2'd2 : 2'd1) : 2'd0;
 2686965       wyy   = wblk[1] && !wblk[2];
 2686965       wxx   = wblk[0] && !wblk[2];
 277005     end else if (is422) begin             // Y0 Y1 Cb Cr
 277005       wcomp = wblk[1] ? (wblk[0] ? 2'd2 : 2'd1) : 2'd0;
 277005       wyy   = 1'b0;
 277005       wxx   = wblk[0] && !wblk[1];
 5929467     end else begin
 5929467       wcomp = wblk[1:0];
 5929467       wyy   = 1'b0;
 5929467       wxx   = 1'b0;
            end
          end
          logic        w_ok;                 // the strip may be written
          assign w_ok   = active && (ws_strip < mcuy) && (ws_strip <= out_done + 13'd2);
          assign s_ready = w_ok;
          logic        wfire;
          assign wfire = s_valid && s_ready;
          logic [12:0] wx;                   // pixel x of the sample (may exceed 2047 in padding)
          assign wx = isup ? (wcomp == 2'd0 ? {wmx, wxx, wc} : {1'b0, wmx, wc}) : {1'b0, wmx, wc};
          logic [3:0]  wrow;
          assign wrow = {wyy, wr};
          assign y_we    = wfire && (wcomp == 2'd0) && (wx < 13'd2048);
          assign c_we    = wfire && (wcomp != 2'd0) && (wx < 13'd2048);
          assign c_is_cr = (wcomp == 2'd2);
          assign y_wa    = 17'({ws_sy, 15'd0}) + {2'd0, wrow, wx[10:0]};
          assign c_wa    = {ws_sc, wr, wx[10:0]};
          assign y_wd    = s_data;
          logic last_sample;
          assign last_sample = (wr == 3'd7) && (wc == 3'd7) && (wblk == nblk_m1) && (wmx == mcux - 9'd1);
        
          // ---------------- read-side (output / upsampler) strip bookkeeping ----------------
          logic [15:0] oy;                   // output row
          logic [11:0] ox;
          logic [12:0] o_strip;              // strip of the output row
          logic [3:0]  o_row;                // row within the strip
          logic        o_avail;              // the row's strips are written
          logic [12:0] need;
          assign need    = (is420 && (o_strip + 13'd1 < mcuy)) ? o_strip + 13'd2 : o_strip + 13'd1;
          // registered (B31); cleared for one clock after a line ends so that a new o_strip is never
          // judged with the previous line's result (one idle clock per line)
          logic o_av_q;
          assign o_avail = o_av_q;
        
 8891937   always_ff @(posedge clk) begin
 025504     if (rst) begin
 025504       active   <= 1'b0;
 025504       wr_done  <= 13'd0;
 001640     end else if (start) begin
 001640       active   <= 1'b1;
 001640       wr_done  <= 13'd0;
 001640       ws_strip <= 13'd0;
 001640       ws_sy    <= 2'd0;
 001640       ws_sc    <= 2'd0;
 001640       wmx      <= 9'd0;
 001640       wblk     <= 3'd0;
 001640       wr       <= 3'd0;
 001640       wc       <= 3'd0;
 1495488     end else if (wfire) begin
 1495488       wc <= wc + 3'd1;
 186936       if (wc == 3'd7) begin
 186936         wr <= wr + 3'd1;
 023367         if (wr == 3'd7) begin
 008834           if (wblk == nblk_m1) begin
 008834             wblk <= 3'd0;
 003049             if (wmx == mcux - 9'd1) begin
 003049               wmx      <= 9'd0;
 003049               ws_strip <= ws_strip + 13'd1;
 003049               ws_sy    <= (ws_sy == 2'd2) ? 2'd0 : ws_sy + 2'd1;
 003049               ws_sc    <= ws_sc + 2'd1;
 003049               wr_done  <= wr_done + 13'd1;
 005785             end else begin
 005785               wmx <= wmx + 9'd1;
                    end
 014533           end else begin
 014533             wblk <= wblk + 3'd1;
                  end
                end
              end
            end
 001640     if (frame_done) active <= 1'b0;
          end
        
          // ---------------- 4:2:0 upsampler ----------------
          logic [11:0] wc_m1;                // chroma width - 1
          logic [15:0] hc_m1;                // chroma height - 1
          logic        box;                  // chroma width <= 2: plain replication (h2v2_upsample)
 8891937   always_ff @(posedge clk) begin
 8891937     wc_m1 <= 12'(({1'b0, w} + 13'd1) >> 1) - 12'd1;
 8891937     hc_m1 <= 16'(({1'b0, h} + 17'd1) >> 1) - 16'd1;
 8891937     box   <= (w <= 12'd4);
          end
          logic [15:0] urow [0:4095];        // {Cr, Cb}; bank = address bit 11
          logic        u_we, u_re;
          logic [11:0] u_wa, u_ra;
          logic [15:0] u_wd, u_rd;
 8891937   always_ff @(posedge clk) begin
 180508     if (u_we) urow[u_wa] <= u_wd;
 575687     if (u_re) u_rd <= urow[u_ra];
          end
          logic [1:0]  ufull;                // row-buffer banks holding a finished row
          logic        uwb, urb;             // bank written by the upsampler / read by the output
          logic        urel;                 // output finished reading bank urb
          logic [15:0] uy;                   // row being upsampled
          logic        uact;
          logic [12:0] u_strip, uneed;
          assign u_strip = is420 ? 13'(uy >> 4) : 13'(uy >> 3);
          // 4:2:0 also needs the next strip (context row); 4:2:2 filters within one row
          assign uneed   = (is420 && u_strip + 13'd1 < mcuy) ? u_strip + 13'd2 : u_strip + 13'd1;
          // reads: for j = 0 .. Wc (the last one repeats column Wc-1): near(j), far(j)
          logic [11:0] uj;
          logic        uphase;               // 0 near row, 1 far row
          logic [15:0] g, gf, crow;
          assign g    = is420 ? uy >> 1 : uy;   // 4:2:2: chroma row = output row, near = far
          assign gf   = uy[0] ? ((g == hc_m1) ? g : g + 16'd1) : ((g == 16'd0) ? g : g - 16'd1);
          assign crow = (uphase && !box && is420) ? gf : g;
          logic [11:0] ujc;
          assign ujc = (uj > wc_m1) ? wc_m1 : uj;
          logic        u_issue;
          assign u_issue = isup && uact && !ufull[uwb] && (wr_done >= uneed) && (uj <= wc_m1 + 12'd1);
          logic [1:0]  c_slot_u;
          assign c_slot_u = crow[4:3];       // chroma strip (row >> 3) mod 4
          // returned reads
          logic        ur_v, ur_ph, ur_v2, ur_ph2;
          logic [11:0] ur_j, ur_j2;
          logic [7:0]  cbq, crq;             // strip read data, registered before the filter (B31)
          logic [7:0]  near_b, near_r;
          logic [9:0]  csn_b, csn_r, cp_b, cc_b, cp_r, cc_r;
          logic        have_cur;
          logic [11:0] cs_j;                 // column index of cc_*
          assign csn_b = 10'(near_b) * 10'd3 + {2'd0, cbq};
          assign csn_r = 10'(near_r) * 10'd3 + {2'd0, crq};
          // h2v2: even (3a + b + 8) >> 4, odd (3a + b + 7) >> 4 on column sums 3 near + far.
          // h2v1 (4:2:2): near = far, so the column sum is 4c and (12c + 4p + 4) >> 4 = (3c + p + 1) >> 2,
          // (12c + 4n + 8) >> 4 = (3c + n + 2) >> 2: jdsample.c h2v1_fancy_upsample with biases 4 / 8
          logic [3:0] be, bo;
          assign be = is422 ? 4'd4 : 4'd8;
          assign bo = is422 ? 4'd8 : 4'd7;
 171334   function automatic [7:0] fe(input logic [9:0] cur, input logic [9:0] oth, input logic [3:0] b);
 171334     fe = 8'((12'(cur) * 12'd3 + 12'(oth) + 12'(b)) >> 4);
          endfunction
 171334   function automatic [7:0] fo(input logic [9:0] cur, input logic [9:0] oth, input logic [3:0] b);
 171334     fo = 8'((12'(cur) * 12'd3 + 12'(oth) + 12'(b)) >> 4);
          endfunction
          // two-write queue: x = 2j then 2j+1
          logic        wq_v, wq_second;
          logic [11:0] wq_x;
          logic [15:0] wq_d, odd_d;
          assign u_we = wq_v;
          assign u_wa = {uwb, wq_x[10:0]};
          assign u_wd = wq_d;
          logic row_fin;
          assign row_fin = wq_v && wq_second && (wq_x[11:1] == wc_m1[10:0]);
        
 8891937   always_ff @(posedge clk) begin
 027144     if (rst || start) begin
 027144       uact     <= start && (mode == 2'd2 || mode == 2'd3);
 027144       uy       <= 16'd0;
 027144       uj       <= 12'd0;
 027144       uphase   <= 1'b0;
 027144       uwb      <= 1'b0;
 027144       ur_v     <= 1'b0;
 027144       ur_v2    <= 1'b0;
 027144       wq_v     <= 1'b0;
 027144       wq_second <= 1'b0;
 027144       have_cur <= 1'b0;
 027144       ufull    <= 2'b00;
 8864793     end else begin
 8864793       ur_v  <= u_issue;
 8864793       ur_v2 <= ur_v;
 8864793       ur_ph2 <= ur_ph;
 8864793       ur_j2  <= ur_j;
 8864793       cbq    <= cb_rd;
 8864793       crq    <= cr_rd;
 197976       if (u_issue) begin
 197976         ur_ph  <= uphase;
 197976         ur_j   <= uj;
 197976         uphase <= !uphase;
 098988         if (uphase) uj <= uj + 12'd1;
              end
              // write queue: the second write of a pair follows the first
 090254       if (wq_v && !wq_second) begin
 090254         wq_second <= 1'b1;
 090254         wq_x      <= wq_x + 12'd1;
 090254         wq_d      <= odd_d;
 8774539       end else begin
 8774539         wq_v <= 1'b0;
              end
 197976       if (ur_v2) begin
 098988         if (!ur_ph2) begin
 098988           near_b <= cbq;
 098988           near_r <= crq;
 006924         end else if (box) begin
 002337           if (ur_j2 <= wc_m1) begin
 004587             wq_v      <= 1'b1;
 004587             wq_second <= 1'b0;
 004587             wq_x      <= {ur_j2[10:0], 1'b0};
 004587             wq_d      <= {near_r, near_b};
 004587             odd_d     <= {near_r, near_b};
                  end
 006397         end else if (!have_cur) begin
 006397           cp_b <= csn_b; cc_b <= csn_b;
 006397           cp_r <= csn_r; cc_r <= csn_r;
 006397           have_cur <= 1'b1;
 006397           cs_j     <= 12'd0;
 085667         end else begin
 085667           wq_v      <= 1'b1;
 085667           wq_second <= 1'b0;
 085667           wq_x      <= {cs_j[10:0], 1'b0};
 085667           wq_d      <= {fe(cc_r, cp_r, be), fe(cc_b, cp_b, be)};
 085667           odd_d     <= {fo(cc_r, csn_r, bo), fo(cc_b, csn_b, bo)};
 085667           cp_b <= cc_b; cc_b <= csn_b;
 085667           cp_r <= cc_r; cc_r <= csn_r;
 085667           cs_j <= cs_j + 12'd1;
                end
              end
 008734       if (row_fin) begin
 008734         ufull[uwb] <= 1'b1;
 008734         uwb        <= !uwb;
 008734         uj         <= 12'd0;
 008734         uphase     <= 1'b0;
 008734         have_cur   <= 1'b0;
 000587         if (uy == h - 16'd1) uact <= 1'b0;
 008147         else uy <= uy + 16'd1;
              end
 008734       if (urel) ufull[urb] <= 1'b0;
            end
          end
        
          // ---------------- output pixel stream ----------------
          // issue (row available) -> memory read -> colour products -> colour sums -> skid buffer
          logic        ce, sk_ready;
          logic        p1v, pav, p2v, p3v;
          logic        p1_sof, p1_eol, pa_sof, pa_eol, p2_sof, p2_eol, p3_sof, p3_eol;
          logic        oact;
          logic [1:0]  o_sy, o_sc;           // slots of the output strip (mod 3 / mod 4)
          logic        row_ok, issue, row_last;
          assign ce       = !p3v || sk_ready;
          assign o_strip  = is420 ? 13'(oy >> 4) : 13'(oy >> 3);
          assign o_row    = is420 ? oy[3:0] : {1'b0, oy[2:0]};
          assign row_ok   = isup ? ufull[urb] : o_avail;
 8891937   always_ff @(posedge clk) begin
 027144     if (rst || start) o_av_q <= 1'b0;
 8864793     else              o_av_q <= (wr_done >= need) && !(issue && row_last);
          end
          assign issue    = oact && row_ok && ce;
          assign row_last = (ox == w - 12'd1);
          assign y_re  = ce;
          assign y_ra  = 17'({o_sy, 15'd0}) + {2'd0, o_row, ox[10:0]};
          assign c_re  = isup ? 1'b1 : ce;
          assign c_ra  = isup ? {c_slot_u, crow[2:0], ujc[10:0]} : {o_sc, o_row[2:0], ox[10:0]};
          assign u_re  = ce;
          assign u_ra  = {urb, ox[10:0]};
          assign urel  = issue && isup && row_last;
        
 8891937   always_ff @(posedge clk) begin
 027144     if (rst || start) begin
 027144       oact     <= start;
 027144       oy       <= 16'd0;
 027144       ox       <= 12'd0;
 027144       urb      <= 1'b0;
 027144       o_sy     <= 2'd0;
 027144       o_sc     <= 2'd0;
 027144       out_done <= 13'd0;
 027144       p1v <= 1'b0; pav <= 1'b0; p2v <= 1'b0; p3v <= 1'b0;
 8864793     end else begin
 575687       if (ce) begin
 8289106         p1v <= issue;
 8289106         p1_sof <= (oy == 16'd0) && (ox == 12'd0);
 8289106         p1_eol <= row_last;
 8289106         pav <= p1v; pa_sof <= p1_sof; pa_eol <= p1_eol;
 8289106         p2v <= pav; p2_sof <= pa_sof; p2_eol <= pa_eol;
 8289106         p3v <= p2v; p3_sof <= p2_sof; p3_eol <= p2_eol;
              end
 438876       if (issue) begin
 020657         if (row_last) begin
 020657           ox <= 12'd0;
 008734           if (isup) urb <= !urb;
 003049           if (o_row == (is420 ? 4'd15 : 4'd7) || oy == h - 16'd1) begin
 003049             out_done <= out_done + 13'd1;
 003049             o_sy     <= (o_sy == 2'd2) ? 2'd0 : o_sy + 2'd1;
 003049             o_sc     <= o_sc + 2'd1;
                  end
 001640           if (oy == h - 16'd1) oact <= 1'b0;
 019017           else oy <= oy + 16'd1;
 418219         end else begin
 418219           ox <= ox + 12'd1;
                end
              end
            end
          end
        
          // stage 2: colour conversion products (jdcolor.c tables as constant multiplies)
          logic [7:0]  c2_y, c2_cb, c2_cr;
 001500   always_comb begin
 001500     c2_y  = y_rd;
 001500     c2_cb = isup ? u_rd[7:0]  : cb_rd;
 001500     c2_cr = isup ? u_rd[15:8] : cr_rd;
          end
          // stage 2a: register the memory / upsampler outputs before the multipliers (B31)
          logic [7:0]  a_y, a_cb, a_cr;
 8891937   always_ff @(posedge clk) begin
 575687     if (ce) begin
 8316250       a_y  <= c2_y;
 8316250       a_cb <= c2_cb;
 8316250       a_cr <= c2_cr;
            end
          end
          logic signed [31:0] pr, pg, pb, xcb, xcr, y32;
          assign xcb = $signed({24'd0, a_cb}) - 32'sd128;
          assign xcr = $signed({24'd0, a_cr}) - 32'sd128;
          assign y32 = $signed({24'd0, p2y});
          logic [7:0]  p2y, p2cb, p2cr;
 8891937   always_ff @(posedge clk) begin
 575687     if (ce) begin
 8316250       p2y  <= a_y;
 8316250       p2cb <= a_cb;
 8316250       p2cr <= a_cr;
 8316250       pr   <= 32'sd91881 * xcr + 32'sd32768;
 8316250       pg   <= -32'sd22554 * xcb + 32'sd32768 - 32'sd46802 * xcr;
 8316250       pb   <= 32'sd116130 * xcb + 32'sd32768;
            end
          end
 13305507   function automatic [7:0] clamp8(input logic signed [31:0] x);
 6187720     if (x < 0)        clamp8 = 8'd0;
 371347     else if (x > 255) clamp8 = 8'd255;
 6746440     else              clamp8 = x[7:0];
          endfunction
          logic [23:0] p3d;
 8891937   always_ff @(posedge clk) begin
 575687     if (ce) begin
 3881081       if (mode == 2'd0)  p3d <= {16'd0, p2y};
%000000       else if (outfmt)   p3d <= {p2cr, p2cb, p2y};
 4435169       else if (rgb)      p3d <= {p2y, p2cr, p2cb};                       // R = c0, B = c2, G = c1 (UG934)
 4435169       else               p3d <= {clamp8(y32 + (pr >>> 16)),               // R [23:16]
 4435169                                  clamp8(y32 + (pb >>> 16)),               // B [15:8]
 4435169                                  clamp8(y32 + (pg >>> 16))};              // G [7:0]
            end
          end
          logic [25:0] sk_in, sk_out;
          logic        sk_v;
          assign sk_in = {p3_sof, p3_eol, p3d};
          skid_buf #(.W(26)) u_sk (.clk(clk), .rst(rst || start), .in_data(sk_in), .in_valid(p3v), .in_ready(sk_ready),
                                   .out_data(sk_out), .out_valid(sk_v), .out_ready(m_tready));
          assign {m_tuser, m_tlast, m_tdata} = sk_out;
          assign m_tvalid = sk_v;
          // last row tracking at the skid output
          logic [15:0] eol_cnt;
          logic        last_row_out;
 8891937   always_ff @(posedge clk) begin
 8891937     frame_done <= sk_v && m_tready && sk_out[24] && last_row_out && !rst && !start;
          end
          assign last_row_out = (eol_cnt == h - 16'd1);
 8891937   always_ff @(posedge clk) begin
 027144     if (rst || start) eol_cnt <= 16'd0;
 020657     else if (sk_v && m_tready && sk_out[24]) eol_cnt <= eol_cnt + 16'd1;
          end
          assign idle = !active;
          wire unused = &{1'b0, cs_j[11], ujc[11], ox[11], last_sample, g[15], crow[15:5], ur_j2[11]};
        endmodule
        
