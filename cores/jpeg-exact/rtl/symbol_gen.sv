// symbol_gen: zig-zag reorder RAM (ping-pong 2 x 64 x s12) + run/size symbol
// generator. Per-component DC predictors (reset at frame start), zero-run
// counter, ZRL only when a nonzero coefficient follows, EOB when the block ends
// in zeros. One coefficient (or one ZRL) per clock.
// v4.2 restart interval: every `ri` MCUs (ri != 0) the first block of the MCU resets all DC
// predictors and is preceded by a restart token {dc = 1, rs = F0, mag[2:0] = m} (huff_enc ->
// bit_packer: pad to a byte, marker FF D0+m), m = 0..7 cyclic (jchuff.c emit_restart).
module symbol_gen (
  input  logic        clk,
  input  logic        rst,
  input  logic        frame_start,
  input  logic [15:0] ri,          // restart interval in MCUs (0 = none), stable during a frame
  input  logic [2:0]  nbm,         // blocks per MCU: 1 gray, 3 4:4:4, 6 4:2:0
  // quantized {last_blk, comp[1:0], nat[5:0], q[11:0]}
  input  logic [20:0] in_data,
  input  logic        in_valid,
  output logic        in_ready,
  // symbol {last, tbl, dc, rs[7:0], mag[11:0]} (size = rs[3:0])
  output logic [22:0] out_data,
  output logic        out_valid,
  input  logic        out_ready
);
  `include "gen/zigzag.svh"

  // ---------------- zig-zag RAM ----------------
  logic [11:0] zmem [0:127];
  logic [1:0]  zfull;
  logic        wb, rb;
  logic [6:0]  wcnt;
  logic [2:0]  ztag0, ztag1;
  logic        in_fire;
  assign in_ready = !zfull[wb];
  assign in_fire  = in_valid && in_ready;

  always_ff @(posedge clk) begin
    if (in_fire) zmem[{wb, zz_of_nat(in_data[17:12])}] <= in_data[11:0];
  end

  // ---------------- F1: fetch (LUTRAM read) ----------------
  // Two fetch stages decouple the LUTRAM read and the DC difference / size
  // computation from the run/ZRL/EOB state machine (timing: see bug_log B4).
  logic [5:0]  idx;
  logic [2:0]  btag;
  logic        f1v, f2v, f3v;
  logic [11:0] f1_coef;
  logic [5:0]  f1_idx;
  logic [2:0]  f1_tag;
  logic        cef;            // fetch pipeline advance
  logic        consume;        // FSM consumes the F2 item this cycle
  assign btag = rb ? ztag1 : ztag0;
  assign cef  = !f3v || consume;

  logic fetch;
  assign fetch = cef && zfull[rb];

  // restart bookkeeping at the fetch of a block's first coefficient
  logic [2:0]  bk;                 // block within the MCU
  logic        mfirst;             // first MCU of the frame
  logic [15:0] rc;                 // MCUs left in the current interval - 1
  logic        rnow;               // this block starts an MCU that begins a restart interval
  assign rnow = (ri != 16'd0) && (bk == 3'd0) && !mfirst && (rc == 16'd0);
  logic        f1_rst, f2_rst, f3_rst, tokd;
  logic [2:0]  rstm;
  always_ff @(posedge clk) begin
    if (rst || frame_start) begin
      bk <= 3'd0; mfirst <= 1'b1; rc <= 16'd0;
    end else if (fetch && idx == 6'd0) begin
      bk <= (bk == nbm - 3'd1) ? 3'd0 : bk + 3'd1;
      if (bk == 3'd0) begin
        mfirst <= 1'b0;
        rc <= (mfirst || rc == 16'd0) ? ri - 16'd1 : rc - 16'd1;
      end
    end
  end

  // ---------------- F2: classify ----------------
  logic [11:0] pred0, pred1, pred2, pred;
  always_comb begin
    case (f1_tag[1:0])
      2'd1:    pred = pred1;
      2'd2:    pred = pred2;
      default: pred = pred0;
    endcase
  end
  // comp tag 3 = 4:2:0 dummy Y block (libjpeg jccoefct): all AC zero, DC equal to the
  // previous Y block's DC, i.e. coded as DC difference 0 + EOB; predictor unchanged
  logic f1_dummy;
  assign f1_dummy = (f1_tag[1:0] == 2'd3);
  logic signed [12:0] val;
  logic [11:0] pred_e;                 // a restart resets the predictors before this DC
  assign pred_e = f1_rst ? 12'd0 : pred;
  assign val = f1_dummy ? 13'sd0 :
               (f1_idx == 6'd0) ? $signed({f1_coef[11], f1_coef}) - $signed({pred_e[11], pred_e})
                                : $signed({f1_coef[11], f1_coef});
  // ---------------- F3: size / magnitude bits ----------------
  logic signed [12:0] f2_val;
  logic        f2_dc, f2_zero, f2_last, f2_tbl, f2_lastblk;
  logic [11:0] absv;
  assign absv = f2_val[12] ? 12'(-f2_val) : f2_val[11:0];
  logic [3:0] size;
  always_comb begin
    size = 4'd0;
    for (int i = 0; i < 12; i++) if (absv[i]) size = 4'(i + 1);
  end
  logic [11:0] magraw, mag;
  assign magraw = f2_val[12] ? 12'(f2_val - 13'sd1) : f2_val[11:0];
  assign mag    = magraw & ((12'd1 << size) - 12'd1);

  logic        f3_dc, f3_zero, f3_last, f3_tbl, f3_lastblk;
  logic [3:0]  f3_size;
  logic [11:0] f3_mag;

  always_ff @(posedge clk) begin
    if (rst || frame_start) begin
      pred0 <= 12'd0;
      pred1 <= 12'd0;
      pred2 <= 12'd0;
    end else if (cef && f1v && f1_idx == 6'd0) begin
      if (f1_rst) begin pred0 <= 12'd0; pred1 <= 12'd0; pred2 <= 12'd0; end
      if (!f1_dummy) begin
        case (f1_tag[1:0])
          2'd1:    pred1 <= f1_coef;
          2'd2:    pred2 <= f1_coef;
          default: pred0 <= f1_coef;
        endcase
      end
    end
    if (cef) begin
      f1_coef <= zmem[{rb, idx}];
      f1_idx  <= idx;
      f1_tag  <= btag;
      f1_rst  <= fetch && idx == 6'd0 && rnow;
      f2_rst  <= f1_rst;
      f3_rst  <= f2_rst;
      f2_dc      <= (f1_idx == 6'd0);
      f2_zero    <= (f1_coef == 12'd0 || f1_dummy) && (f1_idx != 6'd0);
      f2_last    <= (f1_idx == 6'd63);
      f2_tbl     <= (f1_tag[1:0] == 2'd1) || (f1_tag[1:0] == 2'd2);
      f2_lastblk <= f1_tag[2];
      f2_val     <= val;
      f3_dc      <= f2_dc;
      f3_zero    <= f2_zero;
      f3_last    <= f2_last;
      f3_tbl     <= f2_tbl;
      f3_lastblk <= f2_lastblk;
      f3_size    <= size;
      f3_mag     <= mag;
    end
  end

  // ---------------- symbol FSM ----------------
  logic [5:0]  run;
  logic        ov;
  logic [22:0] od;
  logic        ocan;
  assign ocan      = !ov || out_ready;
  assign out_valid = ov;
  assign out_data  = od;

  logic emit, zrl, eob, tok;
  assign tok     = f3v && f3_dc && f3_rst && !tokd;    // restart token before this DC
  assign zrl     = f3v && !f3_zero && !f3_dc && (run >= 6'd16);
  assign eob     = f3v && f3_zero && f3_last;
  assign emit    = f3v && (!f3_zero || f3_last);
  assign consume = f3v && (!emit || ocan) && !zrl && !tok;

  always_ff @(posedge clk) begin
    if (rst || frame_start) begin
      tokd <= 1'b0; rstm <= 3'd0;
    end else if (ocan && tok) begin
      tokd <= 1'b1; rstm <= rstm + 3'd1;
    end else if (consume) tokd <= 1'b0;
  end

  always_ff @(posedge clk) begin
    if (rst) begin
      ov <= 1'b0;
    end else if (ocan) begin
      ov <= emit;
    end
    if (ocan && emit) begin
      if (tok)
        od <= {1'b0, 1'b0, 1'b1, 8'hF0, 9'd0, rstm};
      else if (f3_dc)
        od <= {1'b0, f3_tbl, 1'b1, 4'd0, f3_size, f3_mag};
      else if (zrl)
        od <= {1'b0, f3_tbl, 1'b0, 8'hF0, 12'd0};
      else if (eob)
        od <= {f3_lastblk, f3_tbl, 1'b0, 8'h00, 12'd0};
      else
        od <= {f3_lastblk && f3_last, f3_tbl, 1'b0, run[3:0], f3_size, f3_mag};
    end
  end

  always_ff @(posedge clk) begin
    if (rst) begin
      idx   <= 6'd0;
      run   <= 6'd0;
      wb    <= 1'b0;
      rb    <= 1'b0;
      wcnt  <= 7'd0;
      zfull <= 2'b00;
      f1v   <= 1'b0;
      f2v   <= 1'b0;
      f3v   <= 1'b0;
    end else begin
      // writer
      if (in_fire) begin
        if (wcnt == 7'd63) begin
          wcnt <= 7'd0;
          zfull[wb] <= 1'b1;
          wb <= !wb;
          if (wb) ztag1 <= in_data[20:18];
          else    ztag0 <= in_data[20:18];
        end else begin
          wcnt <= wcnt + 7'd1;
        end
      end
      // fetch
      if (cef) begin
        f1v <= fetch;
        f2v <= f1v;
        f3v <= f2v;
      end
      if (fetch) begin
        idx <= idx + 6'd1;
        if (idx == 6'd63) begin
          zfull[rb] <= 1'b0;
          rb <= !rb;
        end
      end
      // FSM run counter
      if (f3v && zrl && ocan) begin
        run <= run - 6'd16;
      end else if (consume) begin
        run <= (f3_zero && !f3_last) ? run + 6'd1 : 6'd0;
      end
    end
  end
endmodule
