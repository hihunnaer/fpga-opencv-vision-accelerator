//      // verilator_coverage annotation
        // dec_parser: JFIF marker parser for the baseline decoder (docs/dec_spec.md).
        // One byte per clock. Parses SOI, DQT (8-bit), DHT (Th 0..1), SOF0, SOS, skips APPn/COM and
        // unknown segments, rejects unsupported streams, then forwards the entropy-coded bytes
        // (FF00 un-stuffed) to dec_huff until a marker or TLAST ends the scan. Every file must end with
        // TLAST; after an error the rest of the file is discarded up to TLAST.
        module dec_parser (
          input  logic        clk,
          input  logic        rst,
          input  logic        enable,
          input  logic [7:0]  s_tdata,
          input  logic        s_tlast,
          input  logic        s_tvalid,
          output logic        s_tready,
          input  logic        out_idle,       // previous frame fully output
          input  logic        huff_done,      // all MCUs of the scan decoded (or error-filled)
          // quantisation table write port (zig-zag order)
          output logic        qt_we,
          output logic [7:0]  qt_waddr,       // {tq[1:0], k[5:0]}
          output logic [7:0]  qt_wdata,
          // Huffman table write ports; sel = {class (0 DC, 1 AC), id}
          output logic        hb_we,          // BITS[L]
          output logic [1:0]  hb_sel,
          output logic [3:0]  hb_idx,         // L-1
          output logic [7:0]  hb_data,
          output logic        hv_we,          // HUFFVAL[i]
          output logic [7:0]  hv_idx,
          output logic [7:0]  hv_data,
          output logic        h_build,        // all BITS/HUFFVAL of table hb_sel written
          // frame / scan configuration (valid from scan_start until the next scan_start)
          output logic [11:0] f_w,
          output logic [15:0] f_h,
          output logic [1:0]  f_mode,         // 0 gray, 1 4:4:4, 2 4:2:0, 3 4:2:2
          output logic [5:0]  f_tq,           // {tq2, tq1, tq0}
          output logic [2:0]  f_td,
          output logic [2:0]  f_ta,
          output logic [8:0]  f_mcux,
          output logic [12:0] f_mcuy,
          output logic        f_rgb,          // 3 components in RGB colorspace (no colour conversion)
          output logic [15:0] f_ri,           // restart interval in MCUs (0: no restarts)
          output logic        scan_start,     // pulse
          // entropy-coded bytes
          output logic [7:0]  sb_data,
          output logic        sb_valid,
          input  logic        sb_ready,
          output logic        scan_end,       // no more scan bytes will come (level)
          output logic        scan_rst,       // an RSTn marker was reached; bytes resume after rst_ack (level)
          output logic [2:0]  rst_idx,        // n of that RSTn
          input  logic        rst_ack,        // dec_huff finished the restart
          // errors
          output logic        err_pulse,
          output logic [2:0]  err_code,
          output logic        busy,
          output logic        soi_beat        // first byte of a file accepted (S_SOI0)
        );
          localparam logic [4:0]
            S_SOI0 = 5'd0, S_SOI1 = 5'd1, S_MK = 5'd2, S_MKC = 5'd3, S_LEN0 = 5'd4, S_LEN1 = 5'd5,
            S_SKIP = 5'd6, S_DQT_H = 5'd7, S_DQT_D = 5'd8, S_DHT_H = 5'd9, S_DHT_B = 5'd10,
            S_DHT_V = 5'd11, S_SOF = 5'd12, S_SOS = 5'd13, S_WAIT = 5'd14, S_SCAN = 5'd15,
            S_POST = 5'd16, S_DRAIN = 5'd17, S_IDLE = 5'd18, S_CHK = 5'd19, S_STD = 5'd20;
          `include "std_huff.svh"
          localparam logic [2:0] E_NOSOI = 3'd1, E_UNSUP = 3'd2, E_SYNTAX = 3'd3, E_BADT = 3'd7;
        
          logic [4:0]  state;
          logic [7:0]  mk;             // current marker code
          logic [15:0] rem;            // payload bytes remaining in the segment
          logic [7:0]  cnt;            // byte counter inside a sub-structure
          logic [1:0]  tq;
          logic [11:0] hsum;           // number of HUFFVAL bytes of the current DHT table
          logic [7:0]  sof_cnt;        // SOF0 payload length
          logic        tlast_seen;     // the current file's TLAST has been consumed
          // SOF / SOS fields
          logic [7:0]  sof [0:14];     // raw SOF0 payload (P, H, W, Nc, 3 x 3 bytes)
          logic [7:0]  sos [0:9];      // raw SOS payload (Ns, 3 x 2 bytes, Ss, Se, AhAl)
          logic [3:0]  qdef;           // DQT tables defined in this file
          logic [3:0]  hdef;           // {AC1, AC0, DC1, DC0} defined
          // libjpeg jpeg_make_d_derived_tbl rejects (when a scan uses the table): a code space
          // overflow (next code >= 2^L after the codes of length L) and DC symbols > 15
          logic [3:0]  hbad;           // table is defined but invalid
          logic [17:0] hcode;          // next canonical code while reading BITS
          logic        hover;          // current table invalid so far
          logic        sof_seen;
          logic        prev_ff;        // scan: previous byte was 0xFF
          logic [7:0]  sos_cnt;        // SOS payload length
          logic        th_hi;          // DHT table with Th 2/3: parsed, not stored
          logic [15:0] ri;             // DRI restart interval of this file (0: none)
          logic [15:0] n_ri;
          // colour space (jdapimin.c default_decompress_parms): JFIF APP0 -> YCbCr; else Adobe APP14
          // transform 0 -> RGB; else component IDs 'R','G','B' -> RGB (B35)
          logic        saw_jfif, saw_adobe, app_ok;
          logic [7:0]  adobe_t;
          logic [1:0]  app_m;          // segment being skipped: 1 APP0 (>= 14 bytes), 2 APP14 (>= 12)
          // Annex K tables for DHT slots a scan uses but the file never defined (libjpeg-turbo
          // std_huff_tables, so DHT-less Motion-JPEG frames decode; B36)
          logic [3:0]  ld_mask;
          logic [1:0]  ld_sel;
          logic [1:0]  ld_ph;          // 0 BITS, 1 HUFFVAL, 2 build + wait
          logic [3:0]  used_t, need_std;
        
          logic beat;
          assign beat = s_tvalid && s_tready;
          // frame / scan parameters latched in S_CHK (copied to f_* at scan_start)
          logic [2:0]  chk_code;
          logic [11:0] n_w;
          logic [15:0] n_h;
          logic [1:0]  n_mode;
          logic [5:0]  n_tq;
          logic [2:0]  n_td, n_ta;
          logic [8:0]  n_mcux;
          logic [12:0] n_mcuy;
          logic        n_rgb;
        
          // byte consumption: everywhere except while waiting for the previous frame / huff,
          // and in SCAN when the byte FIFO is full
 001500   always_comb begin
 001500     case (state)
 001682       S_WAIT:  s_tready = 1'b0;
 001683       S_CHK:   s_tready = 1'b0;
 000049       S_STD:   s_tready = 1'b0;
 001640       S_POST:  s_tready = 1'b0;
 001633       S_IDLE:  s_tready = 1'b0;
 1244034       S_SCAN:  s_tready = !scan_end && !scan_rst && (sb_ready || !sb_valid);
 6437738       S_SOI0:  s_tready = enable && out_idle;
 1204978       default: s_tready = 1'b1;
            endcase
          end
          assign busy = (state != S_SOI0) && (state != S_IDLE);
          assign soi_beat = (state == S_SOI0) && beat;
        
          // ---------------- SOF / SOS validation (combinational on the stored bytes) ----------
          logic [15:0] sof_h, sof_w;
          logic [7:0]  sof_nc;
          assign sof_h  = {sof[1], sof[2]};
          assign sof_w  = {sof[3], sof[4]};
          assign sof_nc = sof[5];
          logic        mode_ok;
          logic [1:0]  mode_dec;
 001500   always_comb begin
 001500     mode_ok  = 1'b0;
 001500     mode_dec = 2'd0;
 2653330     if (sof_nc == 8'd1) begin
              // 1 component: the scan is non-interleaved (1 block per MCU) whatever H/V are, but
              // libjpeg still rejects factors outside 1..4 (JERR_BAD_SAMPLING) -> syntax error
 2653330       mode_ok  = 1'b1;
 2653330       mode_dec = 2'd0;
 2263129     end else if (sof_nc == 8'd3 && sof[7] == 8'h11 && sof[10] == 8'h11 && sof[13] == 8'h11) begin
 2263129       mode_ok = 1'b1;
 2263129       mode_dec = 2'd1;
 3096909     end else if (sof_nc == 8'd3 && sof[7] == 8'h22 && sof[10] == 8'h11 && sof[13] == 8'h11) begin
 3096909       mode_ok = 1'b1;
 3096909       mode_dec = 2'd2;
 300899     end else if (sof_nc == 8'd3 && sof[7] == 8'h21 && sof[10] == 8'h11 && sof[13] == 8'h11) begin
 300899       mode_ok = 1'b1;                                   // 4:2:2 (stretch 2)
 300899       mode_dec = 2'd3;
            end
          end
          // libjpeg (jdinput.c) rejects H or V outside 1..4 as a corrupt file -> syntax error
 26680311   function automatic logic samp_bad(input logic [7:0] hv);
 26680311     samp_bad = (hv[7:4] == 4'd0) || (hv[7:4] > 4'd4) || (hv[3:0] == 4'd0) || (hv[3:0] > 4'd4);
          endfunction
          logic any_samp_bad;
          assign any_samp_bad = samp_bad(sof[7]) || (sof_nc > 8'd1 && (samp_bad(sof[10]) || samp_bad(sof[13])));
          logic sof_ok;
          assign sof_ok = (sof[0] == 8'd8) && mode_ok && (sof_w != 16'd0) && (sof_w <= 16'd2048) &&
                          (sof_h != 16'd0) && (sof_h <= 16'd65500) && (sof[8][7:2] == 6'd0) &&   // libjpeg JPEG_MAX_DIMENSION
                          (sof_nc == 8'd1 || (sof[11][7:2] == 6'd0 && sof[14][7:2] == 6'd0));
        
          logic [7:0] ns;
          assign ns = sos[0];
          logic sos_ok, tables_ok, tables_bad;
 001500   always_comb begin
 001500     sos_ok = (ns == sof_nc) && (sos[1] == sof[6]) &&
 001500              ((ns == 8'd1) ? (sos[2][7:5] == 3'd0 && sos[2][3:1] == 3'd0 &&
 001500                               sos[3] == 8'd0 && sos[4] == 8'd63 && sos[5] == 8'd0)
 001500                            : (sos[3] == sof[9] && sos[5] == sof[12] &&
 001500                               sos[2][7:5] == 3'd0 && sos[2][3:1] == 3'd0 &&
 001500                               sos[4][7:5] == 3'd0 && sos[4][3:1] == 3'd0 &&
 001500                               sos[6][7:5] == 3'd0 && sos[6][3:1] == 3'd0 &&
 001500                               sos[7] == 8'd0 && sos[8] == 8'd63 && sos[9] == 8'd0));
          end
          // table presence for the components of the scan
          logic [2:0] td_n, ta_n;
          logic [5:0] tq_n;
          assign td_n = (ns == 8'd1) ? {2'b00, sos[2][4]} : {sos[6][4], sos[4][4], sos[2][4]};
          assign ta_n = (ns == 8'd1) ? {2'b00, sos[2][0]} : {sos[6][0], sos[4][0], sos[2][0]};
          assign tq_n = (sof_nc == 8'd1) ? {4'd0, sof[8][1:0]} : {sof[14][1:0], sof[11][1:0], sof[8][1:0]};
 001500   always_comb begin
 001500     tables_ok = qdef[tq_n[1:0]] && hdef[{1'b0, td_n[0]}] && hdef[{1'b1, ta_n[0]}];
 3214738     if (sof_nc == 8'd3)
 5678699       tables_ok = tables_ok && qdef[tq_n[3:2]] && qdef[tq_n[5:4]] &&
 5678699                   hdef[{1'b0, td_n[1]}] && hdef[{1'b1, ta_n[1]}] &&
 5678699                   hdef[{1'b0, td_n[2]}] && hdef[{1'b1, ta_n[2]}];
 001500     used_t = 4'd0;
 001500     used_t[{1'b0, td_n[0]}] = 1'b1;
 001500     used_t[{1'b1, ta_n[0]}] = 1'b1;
 3214738     if (sof_nc == 8'd3) begin
 5678699       used_t[{1'b0, td_n[1]}] = 1'b1; used_t[{1'b1, ta_n[1]}] = 1'b1;
 5678699       used_t[{1'b0, td_n[2]}] = 1'b1; used_t[{1'b1, ta_n[2]}] = 1'b1;
            end
 001500     need_std = used_t & ~hdef;
 001500     tables_bad = hbad[{1'b0, td_n[0]}] || hbad[{1'b1, ta_n[0]}];
 3214738     if (sof_nc == 8'd3)
 5678699       tables_bad = tables_bad || hbad[{1'b0, td_n[1]}] || hbad[{1'b1, ta_n[1]}] ||
 5678699                    hbad[{1'b0, td_n[2]}] || hbad[{1'b1, ta_n[2]}];
          end
        
 001500   always_comb begin
 001500     ld_sel = 2'd3;
 000049     for (int i = 3; i >= 0; i--) if (ld_mask[i]) ld_sel = 2'(i);
          end
 527630   function automatic [7:0] app_id(input logic [1:0] m, input logic [2:0] i);   // "JFIF\0" / "Adobe"
 527630     case ({m, i})
 074575       5'b01_000: app_id = 8'h4A;  5'b01_001: app_id = 8'h46;  5'b01_010: app_id = 8'h49;
 074537       5'b01_011: app_id = 8'h46;  5'b01_100: app_id = 8'h00;
 000076       5'b10_000: app_id = 8'h41;  5'b10_001: app_id = 8'h64;  5'b10_010: app_id = 8'h6F;
 000038       5'b10_011: app_id = 8'h62;  5'b10_100: app_id = 8'h65;
 154413       default:   app_id = 8'h00;
            endcase
          endfunction
        
          // ---------------- scan byte output register ----------------
          // ---------------- main FSM ----------------
 8891937   always_ff @(posedge clk) begin
 8891937     qt_we      <= 1'b0;
 8891937     hb_we      <= 1'b0;
 8891937     hv_we      <= 1'b0;
 8891937     h_build    <= 1'b0;
 8891937     scan_start <= 1'b0;
 8891937     err_pulse  <= 1'b0;
 124906     if (sb_valid && sb_ready) sb_valid <= 1'b0;
 025504     if (rst) begin
 025504       state      <= S_SOI0;
 025504       sb_valid   <= 1'b0;
 025504       scan_end   <= 1'b0;
 025504       scan_rst   <= 1'b0;
 025504       tlast_seen <= 1'b0;
 025504       qdef       <= 4'd0;
 025504       hdef       <= 4'd0;
 025504       sof_seen   <= 1'b0;
 025504       err_code   <= 3'd0;
 025504       prev_ff    <= 1'b0;
 8866433     end else begin
 1024521       if (beat) tlast_seen <= s_tlast;
 8866433       case (state)
 002067         S_SOI0: if (beat) begin
 002067           qdef <= 4'd0; hdef <= 4'd0; sof_seen <= 1'b0; scan_end <= 1'b0;
 002067           saw_jfif <= 1'b0; saw_adobe <= 1'b0; ri <= 16'd0;
%000000           if (s_tdata == 8'hFF && !s_tlast) state <= S_SOI1;
%000000           else begin err_pulse <= 1'b1; err_code <= E_NOSOI; state <= s_tlast ? S_SOI0 : S_DRAIN; end
                end
 000438         S_SOI1: if (beat) begin
 000005           if (s_tdata == 8'hD8 && !s_tlast) state <= S_MK;
 000005           else begin err_pulse <= 1'b1; err_code <= E_NOSOI; state <= s_tlast ? S_SOI0 : S_DRAIN; end
                end
 006444         S_MK: if (beat) begin
 000033           if (s_tdata == 8'hFF && !s_tlast) state <= S_MKC;
 000033           else begin err_pulse <= 1'b1; err_code <= E_SYNTAX; state <= s_tlast ? S_SOI0 : S_DRAIN; end
                end
 006077         S_MKC: if (beat) begin
 014765           mk <= s_tdata;
 000005           if (s_tlast) begin
 000005             err_pulse <= 1'b1; err_code <= E_SYNTAX; state <= S_SOI0;
 000002           end else if (s_tdata == 8'hFF) begin
 000002             state <= S_MKC;                                   // fill byte
 014737           end else if (s_tdata == 8'hC0 || s_tdata == 8'hC4 || s_tdata == 8'hDB || s_tdata == 8'hDA ||
 014737                        s_tdata[7:4] == 4'hE || s_tdata == 8'hFE || s_tdata == 8'hDD || s_tdata == 8'hDC) begin
 014737             state <= S_LEN0;                                  // DRI checked below, DNL skipped
 000001           end else if (s_tdata[7:3] == 5'b11010) begin
 000001             state <= S_MK;                                    // RSTn between segments: ignored (libjpeg)
 000006           end else if (s_tdata[7:4] == 4'hC) begin
 000014             err_pulse <= 1'b1; err_code <= E_UNSUP; state <= S_DRAIN;   // SOFn, DAC
 000006           end else begin
 000006             err_pulse <= 1'b1; err_code <= E_SYNTAX; state <= S_DRAIN;  // SOI, EOI, RSTn, other
                  end
                end
 004811         S_LEN0: if (beat) begin
 014737           rem[15:8] <= s_tdata;
 000006           if (s_tlast) begin err_pulse <= 1'b1; err_code <= E_SYNTAX; state <= S_SOI0; end
 014731           else state <= S_LEN1;
                end
 004881         S_LEN1: if (beat) begin
 014731           rem <= {rem[15:8], s_tdata} - 16'd2;
 014731           cnt <= 8'd0;
 000003           if (s_tlast || {rem[15:8], s_tdata} < 16'd2) begin
 000003             err_pulse <= 1'b1; err_code <= E_SYNTAX; state <= s_tlast ? S_SOI0 : S_DRAIN;
%000000           end else if (mk == 8'hDD && {rem[15:8], s_tdata} != 16'd4) begin
%000000             err_pulse <= 1'b1; err_code <= E_SYNTAX; state <= S_DRAIN;  // libjpeg JERR_BAD_LENGTH
 000002           end else if ({rem[15:8], s_tdata} == 16'd2) begin
 000002             state <= S_MK;
 014726           end else begin
 014726             app_ok <= 1'b1;
 014726             app_m  <= (mk == 8'hE0 && {rem[15:8], s_tdata} >= 16'd16) ? 2'd1 :
 014726                       (mk == 8'hEE && {rem[15:8], s_tdata} >= 16'd14) ? 2'd2 : 2'd0;
 014726             case (mk)
 003248               8'hDB:   state <= S_DQT_H;
 005920               8'hC4:   state <= S_DHT_H;
 001930               8'hC0:   state <= S_SOF;
 001684               8'hDA:   state <= S_SOS;
 001944               default: state <= S_SKIP;
                    endcase
                  end
                end
 013555         S_SKIP: if (beat) begin
 027770           rem <= rem - 16'd1;
 027770           cnt <= (cnt == 8'd255) ? cnt : cnt + 8'd1;
                  // jdmarker.c examine_app0 / examine_app14
 000020           if (app_m != 2'd0 && cnt < 8'd5 && s_tdata != app_id(app_m, cnt[2:0])) app_ok <= 1'b0;
 001893           if (app_m == 2'd1 && cnt == 8'd4 && app_ok && s_tdata == 8'h00) saw_jfif <= 1'b1;
 000002           if (app_m == 2'd2 && cnt == 8'd11 && app_ok) begin saw_adobe <= 1'b1; adobe_t <= s_tdata; end
                  // DRI (length 4, checked in S_LEN1): restart interval Ri
 000023           if (mk == 8'hDD && cnt == 8'd0) ri[15:8] <= s_tdata;
 000023           if (mk == 8'hDD && cnt == 8'd1) ri[7:0]  <= s_tdata;
 000012           if (s_tlast) begin
 000012             err_pulse <= 1'b1; err_code <= E_SYNTAX; state <= S_SOI0;
 001932           end else if (rem == 16'd1) state <= S_MK;
                end
 000972         S_DQT_H: if (beat) begin
 003258           rem <= rem - 16'd1;
 003258           tq  <= s_tdata[1:0];
 003258           cnt <= 8'd0;
 000007           if (s_tlast || rem < 16'd65) begin
 000007             err_pulse <= 1'b1; err_code <= E_SYNTAX; state <= s_tlast ? S_SOI0 : S_DRAIN;
 000013           end else if (s_tdata[7:4] != 4'd0 || s_tdata[3:2] != 2'd0) begin
 000013             err_pulse <= 1'b1; err_code <= E_UNSUP; state <= S_DRAIN;   // 16-bit DQT / Tq > 3
 003238           end else state <= S_DQT_D;
                end
 075286         S_DQT_D: if (beat) begin
 205289           rem      <= rem - 16'd1;
 205289           cnt      <= cnt + 8'd1;
 205289           qt_we    <= 1'b1;
 205289           qt_waddr <= {tq, cnt[5:0]};
 205289           qt_wdata <= s_tdata;
 000061           if (s_tlast) begin err_pulse <= 1'b1; err_code <= E_SYNTAX; state <= S_SOI0; end
 003177           else if (cnt == 8'd63) begin
 003177             qdef[tq] <= 1'b1;
 003177             state <= (rem == 16'd1) ? S_MK : S_DQT_H;
                  end
                end
 003575         S_DHT_H: if (beat) begin
 005931           rem    <= rem - 16'd1;
 005931           hb_sel <= {s_tdata[4], s_tdata[0]};
 005931           cnt    <= 8'd0;
 005931           hsum   <= 12'd0;
 005931           hcode  <= 18'd0;
 005931           hover  <= 1'b0;
 000004           if (s_tlast || rem < 16'd17) begin
 000004             err_pulse <= 1'b1; err_code <= E_SYNTAX; state <= s_tlast ? S_SOI0 : S_DRAIN;
 000011           end else if (s_tdata[7:5] != 3'd0 || s_tdata[3:2] != 2'd0) begin
 000011             err_pulse <= 1'b1; err_code <= E_UNSUP; state <= S_DRAIN;   // Tc > 1 or Th > 3
 005916           end else state <= S_DHT_B;
 005931           th_hi <= s_tdata[1];          // Th 2/3: parsed and skipped (a scan using it is unsupported)
                end
 029059         S_DHT_B: if (beat) begin
 094373           rem     <= rem - 16'd1;
 094373           cnt     <= cnt + 8'd1;
 094373           hb_we   <= !th_hi;
 094373           hb_idx  <= cnt[3:0];
 094373           hb_data <= s_tdata;
 094373           hsum    <= hsum + {4'd0, s_tdata};
 094373           hcode   <= (hcode + {10'd0, s_tdata}) << 1;
 000604           if (hcode + {10'd0, s_tdata} >= (18'd1 << ({1'b0, cnt[3:0]} + 5'd1))) hover <= 1'b1;
 000035           if (s_tlast) begin err_pulse <= 1'b1; err_code <= E_SYNTAX; state <= S_SOI0; end
 005881           else if (cnt == 8'd15) begin
 005881             cnt <= 8'd0;
 000081             if (hsum + {4'd0, s_tdata} > 12'd256 || {4'd0, hsum + {4'd0, s_tdata}} > rem - 16'd1) begin
 000081               err_pulse <= 1'b1; err_code <= E_SYNTAX; state <= S_DRAIN;
 000002             end else if (hsum + {4'd0, s_tdata} == 12'd0) begin
 000002               h_build <= !th_hi;
%000000               if (!th_hi) begin
 000002                 hdef[hb_sel] <= 1'b1;
 000002                 hbad[hb_sel] <= hover;                  // L = 16 cannot overflow an empty length
                      end
 000002               state <= (rem == 16'd1) ? S_MK : S_DHT_H;
 005798             end else state <= S_DHT_V;
                  end
                end
 133875         S_DHT_V: if (beat) begin
 401401           rem     <= rem - 16'd1;
 401401           cnt     <= cnt + 8'd1;
 401401           hv_we   <= !th_hi;
 401401           hv_idx  <= cnt;
 401401           hv_data <= s_tdata;
 000011           if (!hb_sel[1] && s_tdata > 8'd15) hover <= 1'b1;
 000082           if (s_tlast) begin err_pulse <= 1'b1; err_code <= E_SYNTAX; state <= S_SOI0; end
 005716           else if ({4'd0, cnt} == hsum - 12'd1) begin
 005716             h_build <= !th_hi;
%000000             if (!th_hi) begin
 005716               hdef[hb_sel] <= 1'b1;
 005716               hbad[hb_sel] <= hover || (!hb_sel[1] && s_tdata > 8'd15);
                    end
 005716             state <= (rem == 16'd1) ? S_MK : S_DHT_H;
                  end
                end
 009809         S_SOF: if (beat) begin
 027661           rem <= rem - 16'd1;
 027661           cnt <= cnt + 8'd1;
 002936           if (cnt < 8'd15) sof[cnt[3:0]] <= s_tdata;
 000005           if (s_tlast) begin err_pulse <= 1'b1; err_code <= E_SYNTAX; state <= S_SOI0; end
 001925           else if (rem == 16'd1) begin
 001925             sof_seen <= 1'b1;
 001925             sof_cnt  <= cnt + 8'd1;
 001925             state <= S_MK;
                  end
                end
 005249         S_SOS: if (beat) begin
 014276           rem <= rem - 16'd1;
 014276           cnt <= cnt + 8'd1;
 000059           if (cnt < 8'd10) sos[cnt[3:0]] <= s_tdata;
 000002           if (s_tlast) begin err_pulse <= 1'b1; err_code <= E_SYNTAX; state <= S_SOI0; end
 001682           else if (rem == 16'd1) begin sos_cnt <= cnt + 8'd1; state <= S_CHK; end
                end
 001683         S_CHK: begin
                  // validate the frame + scan into registers (one clock; keeps the checks off the
                  // S_WAIT -> scan_start path, bug B31)
 000001           if (sof_seen && !any_samp_bad && need_std != 4'd0) begin
                    // install the Annex K tables first, then come back to this state
 000001             ld_mask <= need_std;
 000001             ld_ph   <= 2'd0;
 000001             cnt     <= 8'd0;
 000001             state   <= S_STD;
                  end
 000007           if (sof_seen && any_samp_bad)                     chk_code <= E_SYNTAX;
 000003           else if (!sof_seen || !tables_ok)                 chk_code <= (sof_seen && !sof_ok) ? E_UNSUP : E_SYNTAX;
 000021           else if (!sof_ok || !sos_ok || sof_nc > 8'd3 || sos_cnt != 8'd2 * sof_nc + 8'd4 ||
 000021                    sof_cnt != 8'd3 * sof_nc + 8'd6)         chk_code <= E_UNSUP;
 000012           else if (tables_bad)                              chk_code <= E_BADT;   // libjpeg JERR_BAD_HUFF_TABLE
 001640           else                                              chk_code <= 3'd0;
 001683           n_w    <= sof_w[11:0];
 001683           n_h    <= sof_h;
 001683           n_mode <= mode_dec;
 001683           n_tq   <= tq_n;
 001683           n_td   <= td_n;
 001683           n_ta   <= ta_n;
 001683           n_mcux <= (mode_dec[1]) ? 9'((sof_w + 16'd15) >> 4) : 9'((sof_w + 16'd7) >> 3);
 001683           n_mcuy <= (mode_dec == 2'd2) ? 13'((sof_h + 16'd15) >> 4) : 13'((sof_h + 16'd7) >> 3);
 001683           n_ri   <= ri;
 001683           n_rgb  <= (sof_nc == 8'd3) && (saw_jfif ? 1'b0 :
 001683                                         saw_adobe ? (adobe_t == 8'd0) :
 001683                                         (sof[6] == 8'h52 && sof[9] == 8'h47 && sof[12] == 8'h42));
 000001           if (!(sof_seen && !any_samp_bad && need_std != 4'd0)) state <= S_WAIT;
                end
 000049         S_STD: begin
                  // one table at a time: 16 BITS bytes, the HUFFVAL bytes, h_build, 20 idle clocks
                  // (the 16-cycle table builder must finish before the next h_build)
 000049           case (ld_ph)
 000016             2'd0: begin
 000016               hb_we <= 1'b1; hb_sel <= ld_sel; hb_idx <= cnt[3:0]; hb_data <= std_bits(ld_sel, cnt[3:0]);
 000016               cnt   <= (cnt == 8'd15) ? 8'd0 : cnt + 8'd1;
 000001               if (cnt == 8'd15) ld_ph <= 2'd1;
                    end
 000012             2'd1: begin
 000012               hv_we <= 1'b1; hv_idx <= cnt; hv_data <= std_val(ld_sel, cnt);
 000012               cnt   <= (cnt == std_nval(ld_sel[1])) ? 8'd0 : cnt + 8'd1;
 000001               if (cnt == std_nval(ld_sel[1])) begin
 000001                 ld_ph   <= 2'd2;
 000001                 h_build <= 1'b1;
 000001                 hdef[ld_sel] <= 1'b1;
 000001                 hbad[ld_sel] <= 1'b0;
                      end
                    end
 000021             default: begin
 000021               cnt <= cnt + 8'd1;
 000001               if (cnt == 8'd20) begin
 000001                 cnt   <= 8'd0;
 000001                 ld_ph <= 2'd0;
 000001                 ld_mask[ld_sel] <= 1'b0;
%000000                 if ((ld_mask & ~(4'd1 << ld_sel)) == 4'd0) state <= S_CHK;
                      end
                    end
                  endcase
                end
 001682         S_WAIT: begin
                  // report a header error, or wait for the output stage to be idle and start the scan
 000042           if (chk_code != 3'd0) begin
 000042             err_pulse <= 1'b1; err_code <= chk_code; state <= S_DRAIN;
%000000           end else if (out_idle) begin
 001640             f_w    <= n_w;
 001640             f_h    <= n_h;
 001640             f_mode <= n_mode;
 001640             f_tq   <= n_tq;
 001640             f_td   <= n_td;
 001640             f_ta   <= n_ta;
 001640             f_mcux <= n_mcux;
 001640             f_mcuy <= n_mcuy;
 001640             f_rgb  <= n_rgb;
 001640             f_ri   <= n_ri;
 001640             scan_rst <= 1'b0;
 001640             scan_start <= 1'b1;
 001640             scan_end   <= 1'b0;
 001640             sb_valid   <= 1'b0;
 001640             prev_ff    <= 1'b0;
 001640             state      <= S_SCAN;
                  end
                end
 1244034         S_SCAN: begin
 130213           if (beat) begin
 003630             if (prev_ff) begin
 001953               if (s_tdata == 8'h00) begin
 001953                 sb_valid <= 1'b1; sb_data <= 8'hFF; prev_ff <= 1'b0;
 000002               end else if (s_tdata == 8'hFF) begin
 000002                 prev_ff <= 1'b1;                             // fill byte
 000064               end else if (s_tdata[7:3] == 5'b11010 && f_ri != 16'd0) begin
 000064                 scan_rst <= 1'b1;                            // RSTn: dec_huff restarts, then bytes resume
 000064                 rst_idx  <= s_tdata[2:0];
 000064                 prev_ff  <= 1'b0;
 001611               end else begin
 001611                 scan_end <= 1'b1;                            // marker (EOI or other) ends the scan
 001611                 prev_ff  <= 1'b0;
                      end
 003628             end else if (s_tdata == 8'hFF) begin
 003628               prev_ff <= 1'b1;
 122955             end else begin
 122955               sb_valid <= 1'b1; sb_data <= s_tdata;
                    end
 001633             if (s_tlast) scan_end <= 1'b1;
                  end
 000060           if (rst_ack) scan_rst <= 1'b0;
                  // huff_done is a level that dec_huff clears one cycle after scan_start: ignore the
                  // previous file's done while the start pulse is in flight (bug B25)
 001640           if (huff_done && !scan_start) state <= S_POST;
                end
 001640         S_POST: begin
                  // the scan is finished: discard the rest of the file (EOI, trailing bytes) to TLAST
 001640           scan_end <= 1'b1;
 001640           scan_rst <= 1'b0;
 001640           state    <= (tlast_seen || (beat && s_tlast)) ? S_IDLE : S_DRAIN;
                end
 000214         S_DRAIN: if (beat && s_tlast) state <= S_SOI0;
 001633         S_IDLE: state <= S_SOI0;
%000000         default: state <= S_SOI0;
              endcase
            end
          end
          wire unused = &{1'b0, sof_w[15:12], sos[2][7:5], sof[11][7:2]};
        endmodule
        
