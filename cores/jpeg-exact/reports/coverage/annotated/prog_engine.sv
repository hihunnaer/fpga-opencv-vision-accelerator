//      // verilator_coverage annotation
        // prog_engine: v4.1 progressive scan sequencer + field generator (libjpeg jcphuff.c).
        // For every scan of jpeg_simple_progression (gray 6, YCbCr 10): a counting pass (code fields ->
        // huff_opt counters), table generation (huff_opt), header (out_mux: DHT + SOS), emit pass
        // (fields -> prog_huff). DC refinement scans have no tables (header + emit only).
        // Per block: AC scans load Ss..Se into a local 64 x 12 RAM (refinement scans find EOB, the last
        // newly significant position, during the load), then one decision per clock; fields wait for
        // f_ready (emit pass) or go straight to the counters (count pass, raw bits dropped).
        // Reference: golden/jpeg_enc_prog.py (gate P1/P2), same names (EOBRUN, BE, br, EOB).
        module prog_engine #(parameter int AW = 17) (
          input  logic          clk,
          input  logic          rst,
          input  logic          start,          // all coefficients stored
          input  logic [1:0]    mode,           // 0 gray, 1 4:4:4, 2 4:2:0
          input  logic [11:0]   width,
          input  logic [15:0]   height,
          output logic [AW-1:0] c_raddr,        // prog_store, 2 clocks latency
          input  logic [11:0]   c_rdata,
          output logic          cnt_valid,
          output logic [9:0]    cnt_addr,
          output logic          gen_start,
          output logic [3:0]    gen_mask,
          input  logic          gen_done,
          output logic          hdr_go,         // scan header request (descriptor below is stable)
          input  logic          hdr_done,
          output logic [3:0]    sd_mask,        // DHT tables of the scan (t = {th, tc})
          output logic [1:0]    sd_ns,          // 1 or 3 components
          output logic [1:0]    sd_c0,          // component (single-component scans)
          output logic [5:0]    sd_ss,
          output logic [5:0]    sd_se,
          output logic [3:0]    sd_ah,
          output logic [3:0]    sd_al,
          output logic          sd_final,       // last scan of the file
          output logic [32:0]   f_data,         // {term, raw, t[1:0], sym[7:0], nb[4:0], val[15:0]}
          output logic          f_valid,
          input  logic          f_ready,
          output logic          busy
        );
          // ---------------- scan script (jcparam.c jpeg_simple_progression) ----------------
          // {ns[1:0], c0[1:0], Ss[5:0], Se[5:0], Ah[3:0], Al[3:0]}
 000840   function automatic [23:0] script(input logic gray, input logic [3:0] si);
 000180     if (gray) begin
 000180       case (si)
 000030         4'd0: script = {2'd1, 2'd0, 6'd0, 6'd0, 4'd0, 4'd1};
 000030         4'd1: script = {2'd1, 2'd0, 6'd1, 6'd5, 4'd0, 4'd2};
 000030         4'd2: script = {2'd1, 2'd0, 6'd6, 6'd63, 4'd0, 4'd2};
 000030         4'd3: script = {2'd1, 2'd0, 6'd1, 6'd63, 4'd2, 4'd1};
 000030         4'd4: script = {2'd1, 2'd0, 6'd0, 6'd0, 4'd1, 4'd0};
 000030         default: script = {2'd1, 2'd0, 6'd1, 6'd63, 4'd1, 4'd0};
              endcase
 000660     end else begin
 000660       case (si)
 000066         4'd0: script = {2'd3, 2'd0, 6'd0, 6'd0, 4'd0, 4'd1};
 000066         4'd1: script = {2'd1, 2'd0, 6'd1, 6'd5, 4'd0, 4'd2};
 000066         4'd2: script = {2'd1, 2'd2, 6'd1, 6'd63, 4'd0, 4'd1};
 000066         4'd3: script = {2'd1, 2'd1, 6'd1, 6'd63, 4'd0, 4'd1};
 000066         4'd4: script = {2'd1, 2'd0, 6'd6, 6'd63, 4'd0, 4'd2};
 000066         4'd5: script = {2'd1, 2'd0, 6'd1, 6'd63, 4'd2, 4'd1};
 000066         4'd6: script = {2'd3, 2'd0, 6'd0, 6'd0, 4'd1, 4'd0};
 000066         4'd7: script = {2'd1, 2'd2, 6'd1, 6'd63, 4'd1, 4'd0};
 000066         4'd8: script = {2'd1, 2'd1, 6'd1, 6'd63, 4'd1, 4'd0};
 000066         default: script = {2'd1, 2'd0, 6'd1, 6'd63, 4'd1, 4'd0};
              endcase
            end
          endfunction
        
 36310295   function automatic [4:0] bitlen16(input logic [15:0] v);
 36310295     bitlen16 = 5'd0;
 14388064     for (int i = 0; i < 16; i++) if (v[i]) bitlen16 = 5'(i + 1);
          endfunction
        
          // ---------------- state ----------------
          localparam logic [4:0] S_IDLE = 5'd0, S_SINIT = 5'd1, S_PSTART = 5'd2, S_BLK = 5'd3, S_DCW = 5'd4,
            S_DC = 5'd5, S_LOAD = 5'd6, S_AK = 5'd7, S_EOB = 5'd8, S_EOBR = 5'd9, S_GBR = 5'd10, S_GBE = 5'd11,
            S_ZRL = 5'd12, S_SYM = 5'd13, S_BR = 5'd14, S_BEND = 5'd15, S_APP = 5'd16, S_NEXT = 5'd17,
            S_PEND = 5'd18, S_GEN = 5'd19, S_GENW = 5'd20, S_HDR = 5'd21, S_HDRW = 5'd22, S_TERM = 5'd23,
            S_AEOB = 5'd24;
          logic [4:0]  st, ret;
          logic        gray;
          logic [3:0]  si, nscan;
          logic        emit;                     // 0 counting pass, 1 emit pass
          logic [1:0]  ns, c0;
          logic [5:0]  ss, se;
          logic [3:0]  ah, al;
          logic        dcscan, refine;
          assign dcscan = (ss == 6'd0);
          assign refine = (ah != 4'd0);
        
          // geometry
          logic [8:0]  mx;                       // MCUs per row (<= 256)
          logic [12:0] my;                       // MCU rows
          logic [8:0]  wb0;                      // Y blocks per row (4:2:0 scans of Y)
          logic [12:0] hb0;
          logic [2:0]  nbm;                      // blocks per MCU
          localparam int BW = AW - 6;            // block index width
          logic [BW-1:0] mx6;
        
          // walker
          logic [BW-1:0] blk, rowbase, colbase;
          logic [1:0]  ci;
          logic [2:0]  sub;
          logic [8:0]  wx;
          logic [12:0] wy;
          logic [1:0]  wkind;                    // 0 all blocks, 1 stride, 2 Y of 4:2:0
          logic [2:0]  stride;
          logic        wlast;
        
          // per-pass entropy state
          logic [14:0] eobrun;
          logic [9:0]  be;
          logic [12:0] lastdc [0:2];
          // per-block
          logic [11:0] lr [0:63];
          logic [5:0]  k, eob, ldk;
          logic [6:0]  r;
          logic [63:0] brv;
          logic [5:0]  brlen, bp;
          logic [9:0]  gi;
          logic [2:0]  ldw;
          logic [6:0]  ldn;                      // load: reads issued
          logic [5:0]  ldk1, ldk2, ldk3;
          logic        ldv1, ldv2, ldv3;
        
          // correction-bit buffer (1024 x 1, sync read)
          logic        gbuf [0:1023];
          logic        gwe, gq;
          logic [9:0]  gwa, gra;
 18154888   always_ff @(posedge clk) begin
 001032     if (gwe) gbuf[gwa] <= brv[bp];
 18154888     gq <= gbuf[gra];
          end
        
          // ---------------- current coefficient / field values ----------------
          // the local RAM holds {sign, |coef| >> Al}, computed while loading (timing: the per-clock
          // decision then needs no negation or shift)
          logic [10:0] av;                       // |coef| >> al
          logic        cneg;
          assign {cneg, av} = lr[k];
          logic [11:0] ldabs;
          assign ldabs = c_rdata[11] ? 12'(-c_rdata) : c_rdata;
          logic [4:0]  anb;
          assign anb  = bitlen16({5'd0, av});
          logic [10:0] av_q;
          logic [4:0]  anb_q;
          logic        cneg_q;
 18154888   always_ff @(posedge clk) begin av_q <= av; anb_q <= anb; cneg_q <= cneg; end
          logic        tci;                      // table id of the block's component (Y 0, chroma 1)
          assign tci = (ci != 2'd0);
          logic [1:0]  tac;                      // AC table index {th, tc = 1}
          assign tac = {tci, 1'b1};
          logic [4:0]  enb;                      // EOBRUN bit length - 1, registered (timing): every path
                                                 // into S_EOB leaves EOBRUN unchanged for >= 1 clock first
 18154888   always_ff @(posedge clk) enb <= bitlen16({1'b0, eobrun}) - 5'd1;
        
          // DC: t = DC >>> Al, diff = t - last
          // DC pipeline (timing): S_DCW clock 2 registers t = DC >>> Al, clock 3 the difference,
          // clock 4 its size and value bits; S_DC presents registered values only
          logic signed [12:0] dct, ddiff;
          logic signed [12:0] dct_q, ddiff_q;
          logic [4:0]  dnb;
          logic [12:0] dval;
          assign dct   = 13'($signed({c_rdata[11], c_rdata}) >>> al);
          assign ddiff = dct_q - $signed(lastdc[ci]);
 18154888   always_ff @(posedge clk) begin
 18154888     dct_q   <= dct;
 18154888     ddiff_q <= ddiff;
 18154888     dnb     <= bitlen16({3'd0, ddiff_q[12] ? 13'(-ddiff_q) : 13'(ddiff_q)});
 18154888     dval    <= ddiff_q[12] ? 13'(ddiff_q - 13'sd1) : 13'(ddiff_q);
          end
        
          // field presented in each emission state
          logic        fv, fterm, fraw;
          logic [1:0]  ft;
          logic [7:0]  fsym;
          logic [4:0]  fnb;
          logic [15:0] fval;
 000519   always_comb begin
 000519     fv = 1'b0; fterm = 1'b0; fraw = 1'b0; ft = tac; fsym = 8'd0; fnb = 5'd0; fval = 16'd0;
 000519     case (st)
 016860       S_DC: begin
 016860         fv = 1'b1;
 005620         if (refine) begin fraw = 1'b1; fnb = 5'd1; fval = {15'd0, dct_q[0]}; end
 011240         else begin ft = {tci, 1'b0}; fsym = {3'd0, dnb}; fnb = dnb; fval = {3'd0, dval}; end
              end
 024116       S_EOB:  begin fv = 1'b1; fsym = {enb[3:0], 4'd0}; end
 002898       S_EOBR: begin fv = 1'b1; fraw = 1'b1; fnb = enb; fval = {1'b0, eobrun}; end
 002064       S_GBE:  begin fv = (ldw == 3'd1); fraw = 1'b1; fnb = 5'd1; fval = {15'd0, gq}; end   // gq valid one clock after gi
 001296       S_ZRL:  begin fv = 1'b1; fsym = 8'hF0; end
 074528       S_SYM: begin
 074528         fv = 1'b1;
 015710         if (refine) begin fsym = {r[3:0], 4'd1}; fnb = 5'd1; fval = {15'd0, !cneg_q}; end
 015710         else begin fsym = {r[3:0], anb_q[3:0]}; fnb = anb_q; fval = cneg_q ? {5'd0, ~av_q} : {5'd0, av_q}; end
              end
 021680       S_BR:   begin fv = 1'b1; fraw = 1'b1; fnb = 5'd1; fval = {15'd0, brv[bp]}; end
 000140       S_TERM: begin fv = 1'b1; fterm = 1'b1; end
 18011825       default: ;
            endcase
          end
          logic acc;                              // field taken this clock
          assign acc       = fv && (emit ? f_ready : 1'b1);
          assign f_valid   = fv && emit;
          assign f_data    = {fterm, fraw, ft, fsym, fnb, fval};
 18154888   always_ff @(posedge clk) begin                 // registered (timing); S_GEN waits for it
 18154888     cnt_valid <= fv && !emit && !fraw && !fterm && !rst;
 18154888     cnt_addr  <= {ft, fsym};
          end
        
          assign sd_ns = ns; assign sd_c0 = c0; assign sd_ss = ss; assign sd_se = se; assign sd_ah = ah; assign sd_al = al;
          assign sd_final = (si == nscan - 4'd1);
 000519   always_comb begin
 051579     if (dcscan && refine) sd_mask = 4'b0000;
 4485975     else if (dcscan) sd_mask = (ns == 2'd3) ? 4'b0101 : 4'b0001;
 4485975     else sd_mask = (c0 == 2'd0) ? 4'b0010 : 4'b1000;
          end
          assign gen_mask = sd_mask;
          assign busy = (st != S_IDLE);
        
          // coefficient read address
 000519   always_comb begin
 2059878     if (st == S_LOAD) c_raddr = AW'({blk, ldk});
 16095529     else c_raddr = AW'({blk, 6'd0});
          end
          assign gwe = (st == S_APP) && emit;
          assign gwa = be + {4'd0, bp};
          assign gra = gi;
        
          // ---------------- walker: first block / next block ----------------
 000264   task automatic walk_first();
 000264     blk <= '0; sub <= 3'd0; wx <= 9'd0; wy <= 13'd0; rowbase <= '0; colbase <= '0;
 000088     if (ns == 2'd3 || gray) begin
 000088       wkind <= 2'd0; ci <= 2'd0;
 000096     end else if (mode == 2'd1) begin
 000096       wkind <= 2'd1; stride <= 3'd3; blk <= BW'(c0); ci <= c0;
 000040     end else if (c0 != 2'd0) begin
 000040       wkind <= 2'd1; stride <= 3'd6; blk <= BW'(3) + BW'(c0); ci <= c0;
 000040     end else begin
 000040       wkind <= 2'd2; ci <= 2'd0;
            end
          endtask
        
 000519   always_comb begin
 000519     case (wkind)
 15129080       2'd0: wlast = (wx == mx - 9'd1) && (wy == my - 13'd1) && (sub == nbm - 3'd1);
 872968       2'd1: wlast = (wx == mx - 9'd1) && (wy == my - 13'd1);
 2153359       default: wlast = (wx == wb0 - 9'd1) && (wy == hb0 - 13'd1);
            endcase
          end
        
 055876   task automatic walk_next();
 055876     case (wkind)
 030364       2'd0: begin
 030364         blk <= blk + BW'(1);
 009714         if (sub == nbm - 3'd1) begin
 020650           sub <= 3'd0;
 000726           if (wx == mx - 9'd1) begin wx <= 9'd0; wy <= wy + 13'd1; end
 019924           else wx <= wx + 9'd1;
 009714         end else sub <= sub + 3'd1;
                // component of the next block
 000513         if (mode == 2'd1) ci <= (sub == 3'd2) ? 2'd0 : 2'(sub + 3'd1);
 011217         else if (mode == 2'd2) ci <= (sub == 3'd3) ? 2'd1 : (sub == 3'd4) ? 2'd2 : 2'd0;
 018634         else ci <= 2'd0;
              end
 005800       2'd1: begin
 005800         blk <= blk + BW'(stride);
 000440         if (wx == mx - 9'd1) begin wx <= 9'd0; wy <= wy + 13'd1; end
 005360         else wx <= wx + 9'd1;
              end
 019712       default: begin                     // Y blocks of 4:2:0 in raster order
 000544         if (wx == wb0 - 9'd1) begin
 000544           wx <= 9'd0; wy <= wy + 13'd1; colbase <= '0;
 000264           if (wy[0]) begin rowbase <= rowbase + mx6; blk <= rowbase + mx6; end
 000280           else blk <= rowbase + BW'(2);
 019168         end else begin
 019168           wx <= wx + 9'd1;
 009344           if (wx[0]) begin colbase <= colbase + BW'(6); blk <= rowbase + colbase + BW'(6) + BW'({wy[0], 1'b0}); end
 009824           else blk <= blk + BW'(1);
                end
              end
            endcase
          endtask
        
          // ---------------- control ----------------
 18154888   always_ff @(posedge clk) begin
 18154888     gen_start <= 1'b0;
 18154888     hdr_go    <= 1'b0;
 008826     if (rst) begin
 008826       st <= S_IDLE;
 18146062     end else begin
 18146062       case (st)
 000016         S_IDLE: if (start) begin
 000016           gray  <= (mode == 2'd0);
 000016           nscan <= (mode == 2'd0) ? 4'd6 : 4'd10;
 000016           nbm   <= (mode == 2'd0) ? 3'd1 : (mode == 2'd1) ? 3'd3 : 3'd6;
 000005           if (mode == 2'd2) begin
 000005             mx <= 9'((width + 12'd15) >> 4);
 000005             my <= 13'((height + 16'd15) >> 4);
 000005             mx6 <= BW'(12'(((width + 12'd15) >> 4) * 12'd6));
 000011           end else begin
 000011             mx <= 9'((width + 12'd7) >> 3);
 000011             my <= 13'((height + 16'd7) >> 3);
 000011             mx6 <= '0;
                  end
 000016           wb0 <= 9'((width + 12'd7) >> 3);
 000016           hb0 <= 13'((height + 16'd7) >> 3);
 000016           si <= 4'd0;
 000016           st <= S_SINIT;
                end
 000140         S_SINIT: begin
 000140           {ns, c0, ss, se, ah, al} <= script(gray, si);
 000140           st <= S_PSTART;
 000140           emit <= 1'b0;
                end
 000280         S_PSTART: begin
 000016           if (dcscan && refine && !emit) begin       // no tables: header, then emit
 000016             st <= S_HDR;
 000264           end else begin
 000264             eobrun <= 15'd0; be <= 10'd0;
 000264             for (int j = 0; j < 3; j++) lastdc[j] <= 13'd0;
 000264             walk_first();
 000264             st <= S_BLK;
                  end
                end
                // ---- block ----
 056140         S_BLK: begin
 016860           if (dcscan) begin ldw <= 3'd0; st <= S_DCW; end
 039280           else begin
 039280             ldk <= ss; ldn <= 7'd0; ldv1 <= 1'b0; ldv2 <= 1'b0; ldv3 <= 1'b0; eob <= 6'd0;
 039280             st <= S_LOAD;
                  end
                end
 101160         S_DCW: begin                                  // c_raddr = {blk, 0}: data at clock 3, then 3 pipeline clocks
 101160           ldw <= ldw + 3'd1;
 016860           if (ldw == 3'd5) st <= S_DC;
                end
%000000         S_DC: if (acc) begin
 005620           if (!refine) lastdc[ci] <= dct_q;
 016860           st <= S_NEXT;
                end
 2059878         S_LOAD: begin                                 // issue Ss..Se, data 3 clocks later
 2059878           ldv1 <= (ldn <= 7'(se - ss));
 2059878           ldk1 <= ldk;
 2059878           ldv2 <= ldv1;
 2059878           ldk2 <= ldk1;
 2059878           ldv3 <= ldv2;
 2059878           ldk3 <= ldk2;
 117840           if (ldn <= 7'(se - ss)) begin ldk <= ldk + 6'd1; ldn <= ldn + 7'd1; end
 117840           if (ldv3) begin
 1942038             lr[ldk3] <= {c_rdata[11], 11'(ldabs >> al)};
 058818             if (refine && 11'(ldabs >> al) == 11'd1) eob <= ldk3;
                  end
 039280           if (ldv3 && ldk3 == se) begin
 039280             k <= ss; r <= 7'd0; brlen <= 6'd0; bp <= 6'd0;
 039280             st <= S_AK;
                  end
                end
                // ---- one coefficient decision per clock ----
 1975696         S_AK: begin
 008454           if (k > se || (k == 6'd0)) begin            // k wrapped past 63
 008454             st <= S_BEND;
 1822086           end else if (av == 11'd0) begin
 1822086             r <= r + 7'd1;
 030812             if (k == 6'd63) st <= S_BEND; else k <= k + 6'd1;
 023108           end else if (!refine) begin
 007398             if (eobrun != 15'd0) begin ret <= S_AK; st <= S_EOB; end
 015710             else if (r > 7'd15) st <= S_ZRL;
 015710             else st <= S_SYM;
 122048           end else begin
 001298             if (r > 7'd15 && k <= eob) begin
 000002               if (eobrun != 15'd0) begin ret <= S_AK; st <= S_EOB; end
 001296               else st <= S_ZRL;
 045424             end else if (av > 11'd1) begin
 045424               brv[brlen] <= av[0];
 045424               brlen <= brlen + 6'd1;
 000002               if (k == 6'd63) st <= S_BEND; else k <= k + 6'd1;
 016508             end else if (eobrun != 15'd0) begin ret <= S_AK; st <= S_EOB; end
 058818             else st <= S_SYM;
                  end
                end
%000000         S_ZRL: if (acc) begin
 001296           r <= r - 7'd16;
 000014           if (refine && brlen != 6'd0) begin bp <= 6'd0; st <= emit ? S_BR : S_AK; if (!emit) brlen <= 6'd0; end
 001268           else st <= S_AK;
                end
%000000         S_SYM: if (acc) begin
 074528           r <= 7'd0;
 021018           if (refine && brlen != 6'd0) begin
 021018             bp <= 6'd0;
 010509             if (emit) st <= S_BR; else begin brlen <= 6'd0; st <= (k == 6'd63) ? S_BEND : S_AK; end
 053510           end else st <= (k == 6'd63) ? S_BEND : S_AK;
 000012           if (k != 6'd63) k <= k + 6'd1;
 000012           else k <= 6'd0;                             // marks "past Se" for S_AK
                end
%000000         S_BR: if (acc) begin                          // block correction bits, oldest first
 010523           if (bp == brlen - 6'd1) begin brlen <= 6'd0; bp <= 6'd0; st <= (k == 6'd0) ? S_BEND : S_AK; end
 011157           else bp <= bp + 6'd1;
                end
                // ---- end of block ----
 039280         S_BEND: begin
 019640           if (!refine) begin
 001134             if (r != 7'd0) begin
 018506               eobrun <= eobrun + 15'd1;
 018506               if (eobrun == 15'h7FFE) begin ret <= S_NEXT; st <= S_AEOB; end
 018506               else st <= S_NEXT;
 001134             end else st <= S_NEXT;
 000012           end else if (r != 7'd0 || brlen != 6'd0) begin
 019628             eobrun <= eobrun + 15'd1;
 019628             bp <= 6'd0;
 019628             st <= (brlen != 6'd0) ? S_APP : S_AEOB;
 019628             ret <= S_NEXT;
 000012           end else st <= S_NEXT;
                end
 002064         S_APP: begin                                  // buf += br (bit RAM written in emit pass)
 000662           if (bp == brlen - 6'd1) begin
 001402             be <= be + {4'd0, brlen}; brlen <= 6'd0; bp <= 6'd0; st <= S_AEOB;
 000662           end else bp <= bp + 6'd1;
                end
 019628         S_AEOB: begin                                 // EOBRUN at 0x7FFF / buffered bits > 937
 019628           if (eobrun == 15'h7FFF || be > 10'd937) st <= S_EOB;
 019628           else st <= ret;
                end
                // ---- EOBRUN (+ buffered correction bits) ----
%000000         S_EOB: if (acc) st <= (enb != 5'd0) ? S_EOBR : S_GBR;
%000000         S_EOBR: if (acc) st <= S_GBR;
 024116         S_GBR: begin
 024116           eobrun <= 15'd0;
 000587           if (be == 10'd0 || !emit) begin be <= 10'd0; st <= ret; end
 000587           else begin gi <= 10'd0; ldw <= 3'd0; st <= S_GBE; end
                end
 002064         S_GBE: begin                                  // gq = gbuf[gi] one clock after gi
 001032           if (ldw == 3'd0) ldw <= 3'd1;
%000000           else if (acc) begin
 001032             ldw <= 3'd0;
 000445             if (gi == be - 10'd1) begin be <= 10'd0; st <= ret; end
 000445             else gi <= gi + 10'd1;
                  end
                end
 056140         S_NEXT: begin
 000264           if (wlast) st <= S_PEND;
 055876           else begin walk_next(); st <= S_BLK; end
                end
                // ---- end of pass ----
 000472         S_PEND: begin
 000208           if (!dcscan && eobrun != 15'd0) begin ret <= S_PEND; st <= S_EOB; end
 000124           else if (!emit) begin ldw <= 3'd0; st <= S_GEN; end
 000140           else st <= S_TERM;
                end
 000744         S_GEN: begin                                  // counter port register + huff_opt's counting pipeline drain
 000744           ldw <= ldw + 3'd1;
 000124           if (ldw == 3'd5) begin gen_start <= 1'b1; st <= S_GENW; end
                end
 000124         S_GENW: if (gen_done) st <= S_HDR;
 000140         S_HDR: begin hdr_go <= 1'b1; st <= S_HDRW; end
 000140         S_HDRW: if (hdr_done) begin emit <= 1'b1; st <= S_PSTART; end
%000000         S_TERM: if (acc) begin
 000016           if (si == nscan - 4'd1) st <= S_IDLE;
 000124           else begin si <= si + 4'd1; st <= S_SINIT; end
                end
%000000         default: st <= S_IDLE;
              endcase
            end
          end
        
        endmodule
        
