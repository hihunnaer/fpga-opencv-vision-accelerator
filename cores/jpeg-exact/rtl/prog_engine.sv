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
  function automatic [23:0] script(input logic gray, input logic [3:0] si);
    if (gray) begin
      case (si)
        4'd0: script = {2'd1, 2'd0, 6'd0, 6'd0, 4'd0, 4'd1};
        4'd1: script = {2'd1, 2'd0, 6'd1, 6'd5, 4'd0, 4'd2};
        4'd2: script = {2'd1, 2'd0, 6'd6, 6'd63, 4'd0, 4'd2};
        4'd3: script = {2'd1, 2'd0, 6'd1, 6'd63, 4'd2, 4'd1};
        4'd4: script = {2'd1, 2'd0, 6'd0, 6'd0, 4'd1, 4'd0};
        default: script = {2'd1, 2'd0, 6'd1, 6'd63, 4'd1, 4'd0};
      endcase
    end else begin
      case (si)
        4'd0: script = {2'd3, 2'd0, 6'd0, 6'd0, 4'd0, 4'd1};
        4'd1: script = {2'd1, 2'd0, 6'd1, 6'd5, 4'd0, 4'd2};
        4'd2: script = {2'd1, 2'd2, 6'd1, 6'd63, 4'd0, 4'd1};
        4'd3: script = {2'd1, 2'd1, 6'd1, 6'd63, 4'd0, 4'd1};
        4'd4: script = {2'd1, 2'd0, 6'd6, 6'd63, 4'd0, 4'd2};
        4'd5: script = {2'd1, 2'd0, 6'd1, 6'd63, 4'd2, 4'd1};
        4'd6: script = {2'd3, 2'd0, 6'd0, 6'd0, 4'd1, 4'd0};
        4'd7: script = {2'd1, 2'd2, 6'd1, 6'd63, 4'd1, 4'd0};
        4'd8: script = {2'd1, 2'd1, 6'd1, 6'd63, 4'd1, 4'd0};
        default: script = {2'd1, 2'd0, 6'd1, 6'd63, 4'd1, 4'd0};
      endcase
    end
  endfunction

  function automatic [4:0] bitlen16(input logic [15:0] v);
    bitlen16 = 5'd0;
    for (int i = 0; i < 16; i++) if (v[i]) bitlen16 = 5'(i + 1);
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
  always_ff @(posedge clk) begin
    if (gwe) gbuf[gwa] <= brv[bp];
    gq <= gbuf[gra];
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
  always_ff @(posedge clk) begin av_q <= av; anb_q <= anb; cneg_q <= cneg; end
  logic        tci;                      // table id of the block's component (Y 0, chroma 1)
  assign tci = (ci != 2'd0);
  logic [1:0]  tac;                      // AC table index {th, tc = 1}
  assign tac = {tci, 1'b1};
  logic [4:0]  enb;                      // EOBRUN bit length - 1, registered (timing): every path
                                         // into S_EOB leaves EOBRUN unchanged for >= 1 clock first
  always_ff @(posedge clk) enb <= bitlen16({1'b0, eobrun}) - 5'd1;

  // DC: t = DC >>> Al, diff = t - last
  // DC pipeline (timing): S_DCW clock 2 registers t = DC >>> Al, clock 3 the difference,
  // clock 4 its size and value bits; S_DC presents registered values only
  logic signed [12:0] dct, ddiff;
  logic signed [12:0] dct_q, ddiff_q;
  logic [4:0]  dnb;
  logic [12:0] dval;
  assign dct   = 13'($signed({c_rdata[11], c_rdata}) >>> al);
  assign ddiff = dct_q - $signed(lastdc[ci]);
  always_ff @(posedge clk) begin
    dct_q   <= dct;
    ddiff_q <= ddiff;
    dnb     <= bitlen16({3'd0, ddiff_q[12] ? 13'(-ddiff_q) : 13'(ddiff_q)});
    dval    <= ddiff_q[12] ? 13'(ddiff_q - 13'sd1) : 13'(ddiff_q);
  end

  // field presented in each emission state
  logic        fv, fterm, fraw;
  logic [1:0]  ft;
  logic [7:0]  fsym;
  logic [4:0]  fnb;
  logic [15:0] fval;
  always_comb begin
    fv = 1'b0; fterm = 1'b0; fraw = 1'b0; ft = tac; fsym = 8'd0; fnb = 5'd0; fval = 16'd0;
    case (st)
      S_DC: begin
        fv = 1'b1;
        if (refine) begin fraw = 1'b1; fnb = 5'd1; fval = {15'd0, dct_q[0]}; end
        else begin ft = {tci, 1'b0}; fsym = {3'd0, dnb}; fnb = dnb; fval = {3'd0, dval}; end
      end
      S_EOB:  begin fv = 1'b1; fsym = {enb[3:0], 4'd0}; end
      S_EOBR: begin fv = 1'b1; fraw = 1'b1; fnb = enb; fval = {1'b0, eobrun}; end
      S_GBE:  begin fv = (ldw == 3'd1); fraw = 1'b1; fnb = 5'd1; fval = {15'd0, gq}; end   // gq valid one clock after gi
      S_ZRL:  begin fv = 1'b1; fsym = 8'hF0; end
      S_SYM: begin
        fv = 1'b1;
        if (refine) begin fsym = {r[3:0], 4'd1}; fnb = 5'd1; fval = {15'd0, !cneg_q}; end
        else begin fsym = {r[3:0], anb_q[3:0]}; fnb = anb_q; fval = cneg_q ? {5'd0, ~av_q} : {5'd0, av_q}; end
      end
      S_BR:   begin fv = 1'b1; fraw = 1'b1; fnb = 5'd1; fval = {15'd0, brv[bp]}; end
      S_TERM: begin fv = 1'b1; fterm = 1'b1; end
      default: ;
    endcase
  end
  logic acc;                              // field taken this clock
  assign acc       = fv && (emit ? f_ready : 1'b1);
  assign f_valid   = fv && emit;
  assign f_data    = {fterm, fraw, ft, fsym, fnb, fval};
  always_ff @(posedge clk) begin                 // registered (timing); S_GEN waits for it
    cnt_valid <= fv && !emit && !fraw && !fterm && !rst;
    cnt_addr  <= {ft, fsym};
  end

  assign sd_ns = ns; assign sd_c0 = c0; assign sd_ss = ss; assign sd_se = se; assign sd_ah = ah; assign sd_al = al;
  assign sd_final = (si == nscan - 4'd1);
  always_comb begin
    if (dcscan && refine) sd_mask = 4'b0000;
    else if (dcscan) sd_mask = (ns == 2'd3) ? 4'b0101 : 4'b0001;
    else sd_mask = (c0 == 2'd0) ? 4'b0010 : 4'b1000;
  end
  assign gen_mask = sd_mask;
  assign busy = (st != S_IDLE);

  // coefficient read address
  always_comb begin
    if (st == S_LOAD) c_raddr = AW'({blk, ldk});
    else c_raddr = AW'({blk, 6'd0});
  end
  assign gwe = (st == S_APP) && emit;
  assign gwa = be + {4'd0, bp};
  assign gra = gi;

  // ---------------- walker: first block / next block ----------------
  task automatic walk_first();
    blk <= '0; sub <= 3'd0; wx <= 9'd0; wy <= 13'd0; rowbase <= '0; colbase <= '0;
    if (ns == 2'd3 || gray) begin
      wkind <= 2'd0; ci <= 2'd0;
    end else if (mode == 2'd1) begin
      wkind <= 2'd1; stride <= 3'd3; blk <= BW'(c0); ci <= c0;
    end else if (c0 != 2'd0) begin
      wkind <= 2'd1; stride <= 3'd6; blk <= BW'(3) + BW'(c0); ci <= c0;
    end else begin
      wkind <= 2'd2; ci <= 2'd0;
    end
  endtask

  always_comb begin
    case (wkind)
      2'd0: wlast = (wx == mx - 9'd1) && (wy == my - 13'd1) && (sub == nbm - 3'd1);
      2'd1: wlast = (wx == mx - 9'd1) && (wy == my - 13'd1);
      default: wlast = (wx == wb0 - 9'd1) && (wy == hb0 - 13'd1);
    endcase
  end

  task automatic walk_next();
    case (wkind)
      2'd0: begin
        blk <= blk + BW'(1);
        if (sub == nbm - 3'd1) begin
          sub <= 3'd0;
          if (wx == mx - 9'd1) begin wx <= 9'd0; wy <= wy + 13'd1; end
          else wx <= wx + 9'd1;
        end else sub <= sub + 3'd1;
        // component of the next block
        if (mode == 2'd1) ci <= (sub == 3'd2) ? 2'd0 : 2'(sub + 3'd1);
        else if (mode == 2'd2) ci <= (sub == 3'd3) ? 2'd1 : (sub == 3'd4) ? 2'd2 : 2'd0;
        else ci <= 2'd0;
      end
      2'd1: begin
        blk <= blk + BW'(stride);
        if (wx == mx - 9'd1) begin wx <= 9'd0; wy <= wy + 13'd1; end
        else wx <= wx + 9'd1;
      end
      default: begin                     // Y blocks of 4:2:0 in raster order
        if (wx == wb0 - 9'd1) begin
          wx <= 9'd0; wy <= wy + 13'd1; colbase <= '0;
          if (wy[0]) begin rowbase <= rowbase + mx6; blk <= rowbase + mx6; end
          else blk <= rowbase + BW'(2);
        end else begin
          wx <= wx + 9'd1;
          if (wx[0]) begin colbase <= colbase + BW'(6); blk <= rowbase + colbase + BW'(6) + BW'({wy[0], 1'b0}); end
          else blk <= blk + BW'(1);
        end
      end
    endcase
  endtask

  // ---------------- control ----------------
  always_ff @(posedge clk) begin
    gen_start <= 1'b0;
    hdr_go    <= 1'b0;
    if (rst) begin
      st <= S_IDLE;
    end else begin
      case (st)
        S_IDLE: if (start) begin
          gray  <= (mode == 2'd0);
          nscan <= (mode == 2'd0) ? 4'd6 : 4'd10;
          nbm   <= (mode == 2'd0) ? 3'd1 : (mode == 2'd1) ? 3'd3 : 3'd6;
          if (mode == 2'd2) begin
            mx <= 9'((width + 12'd15) >> 4);
            my <= 13'((height + 16'd15) >> 4);
            mx6 <= BW'(12'(((width + 12'd15) >> 4) * 12'd6));
          end else begin
            mx <= 9'((width + 12'd7) >> 3);
            my <= 13'((height + 16'd7) >> 3);
            mx6 <= '0;
          end
          wb0 <= 9'((width + 12'd7) >> 3);
          hb0 <= 13'((height + 16'd7) >> 3);
          si <= 4'd0;
          st <= S_SINIT;
        end
        S_SINIT: begin
          {ns, c0, ss, se, ah, al} <= script(gray, si);
          st <= S_PSTART;
          emit <= 1'b0;
        end
        S_PSTART: begin
          if (dcscan && refine && !emit) begin       // no tables: header, then emit
            st <= S_HDR;
          end else begin
            eobrun <= 15'd0; be <= 10'd0;
            for (int j = 0; j < 3; j++) lastdc[j] <= 13'd0;
            walk_first();
            st <= S_BLK;
          end
        end
        // ---- block ----
        S_BLK: begin
          if (dcscan) begin ldw <= 3'd0; st <= S_DCW; end
          else begin
            ldk <= ss; ldn <= 7'd0; ldv1 <= 1'b0; ldv2 <= 1'b0; ldv3 <= 1'b0; eob <= 6'd0;
            st <= S_LOAD;
          end
        end
        S_DCW: begin                                  // c_raddr = {blk, 0}: data at clock 3, then 3 pipeline clocks
          ldw <= ldw + 3'd1;
          if (ldw == 3'd5) st <= S_DC;
        end
        S_DC: if (acc) begin
          if (!refine) lastdc[ci] <= dct_q;
          st <= S_NEXT;
        end
        S_LOAD: begin                                 // issue Ss..Se, data 3 clocks later
          ldv1 <= (ldn <= 7'(se - ss));
          ldk1 <= ldk;
          ldv2 <= ldv1;
          ldk2 <= ldk1;
          ldv3 <= ldv2;
          ldk3 <= ldk2;
          if (ldn <= 7'(se - ss)) begin ldk <= ldk + 6'd1; ldn <= ldn + 7'd1; end
          if (ldv3) begin
            lr[ldk3] <= {c_rdata[11], 11'(ldabs >> al)};
            if (refine && 11'(ldabs >> al) == 11'd1) eob <= ldk3;
          end
          if (ldv3 && ldk3 == se) begin
            k <= ss; r <= 7'd0; brlen <= 6'd0; bp <= 6'd0;
            st <= S_AK;
          end
        end
        // ---- one coefficient decision per clock ----
        S_AK: begin
          if (k > se || (k == 6'd0)) begin            // k wrapped past 63
            st <= S_BEND;
          end else if (av == 11'd0) begin
            r <= r + 7'd1;
            if (k == 6'd63) st <= S_BEND; else k <= k + 6'd1;
          end else if (!refine) begin
            if (eobrun != 15'd0) begin ret <= S_AK; st <= S_EOB; end
            else if (r > 7'd15) st <= S_ZRL;
            else st <= S_SYM;
          end else begin
            if (r > 7'd15 && k <= eob) begin
              if (eobrun != 15'd0) begin ret <= S_AK; st <= S_EOB; end
              else st <= S_ZRL;
            end else if (av > 11'd1) begin
              brv[brlen] <= av[0];
              brlen <= brlen + 6'd1;
              if (k == 6'd63) st <= S_BEND; else k <= k + 6'd1;
            end else if (eobrun != 15'd0) begin ret <= S_AK; st <= S_EOB; end
            else st <= S_SYM;
          end
        end
        S_ZRL: if (acc) begin
          r <= r - 7'd16;
          if (refine && brlen != 6'd0) begin bp <= 6'd0; st <= emit ? S_BR : S_AK; if (!emit) brlen <= 6'd0; end
          else st <= S_AK;
        end
        S_SYM: if (acc) begin
          r <= 7'd0;
          if (refine && brlen != 6'd0) begin
            bp <= 6'd0;
            if (emit) st <= S_BR; else begin brlen <= 6'd0; st <= (k == 6'd63) ? S_BEND : S_AK; end
          end else st <= (k == 6'd63) ? S_BEND : S_AK;
          if (k != 6'd63) k <= k + 6'd1;
          else k <= 6'd0;                             // marks "past Se" for S_AK
        end
        S_BR: if (acc) begin                          // block correction bits, oldest first
          if (bp == brlen - 6'd1) begin brlen <= 6'd0; bp <= 6'd0; st <= (k == 6'd0) ? S_BEND : S_AK; end
          else bp <= bp + 6'd1;
        end
        // ---- end of block ----
        S_BEND: begin
          if (!refine) begin
            if (r != 7'd0) begin
              eobrun <= eobrun + 15'd1;
              if (eobrun == 15'h7FFE) begin ret <= S_NEXT; st <= S_AEOB; end
              else st <= S_NEXT;
            end else st <= S_NEXT;
          end else if (r != 7'd0 || brlen != 6'd0) begin
            eobrun <= eobrun + 15'd1;
            bp <= 6'd0;
            st <= (brlen != 6'd0) ? S_APP : S_AEOB;
            ret <= S_NEXT;
          end else st <= S_NEXT;
        end
        S_APP: begin                                  // buf += br (bit RAM written in emit pass)
          if (bp == brlen - 6'd1) begin
            be <= be + {4'd0, brlen}; brlen <= 6'd0; bp <= 6'd0; st <= S_AEOB;
          end else bp <= bp + 6'd1;
        end
        S_AEOB: begin                                 // EOBRUN at 0x7FFF / buffered bits > 937
          if (eobrun == 15'h7FFF || be > 10'd937) st <= S_EOB;
          else st <= ret;
        end
        // ---- EOBRUN (+ buffered correction bits) ----
        S_EOB: if (acc) st <= (enb != 5'd0) ? S_EOBR : S_GBR;
        S_EOBR: if (acc) st <= S_GBR;
        S_GBR: begin
          eobrun <= 15'd0;
          if (be == 10'd0 || !emit) begin be <= 10'd0; st <= ret; end
          else begin gi <= 10'd0; ldw <= 3'd0; st <= S_GBE; end
        end
        S_GBE: begin                                  // gq = gbuf[gi] one clock after gi
          if (ldw == 3'd0) ldw <= 3'd1;
          else if (acc) begin
            ldw <= 3'd0;
            if (gi == be - 10'd1) begin be <= 10'd0; st <= ret; end
            else gi <= gi + 10'd1;
          end
        end
        S_NEXT: begin
          if (wlast) st <= S_PEND;
          else begin walk_next(); st <= S_BLK; end
        end
        // ---- end of pass ----
        S_PEND: begin
          if (!dcscan && eobrun != 15'd0) begin ret <= S_PEND; st <= S_EOB; end
          else if (!emit) begin ldw <= 3'd0; st <= S_GEN; end
          else st <= S_TERM;
        end
        S_GEN: begin                                  // counter port register + huff_opt's counting pipeline drain
          ldw <= ldw + 3'd1;
          if (ldw == 3'd5) begin gen_start <= 1'b1; st <= S_GENW; end
        end
        S_GENW: if (gen_done) st <= S_HDR;
        S_HDR: begin hdr_go <= 1'b1; st <= S_HDRW; end
        S_HDRW: if (hdr_done) begin emit <= 1'b1; st <= S_PSTART; end
        S_TERM: if (acc) begin
          if (si == nscan - 4'd1) st <= S_IDLE;
          else begin si <= si + 4'd1; st <= S_SINIT; end
        end
        default: st <= S_IDLE;
      endcase
    end
  end

endmodule
