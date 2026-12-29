// peak_unit — per-pixel peak extraction on the histogram scan stream (docs/spec.md §4 steps 3-10).
//
// Front end (FE): accepts the scan stream (bin 0 .. B-1, 1 bin/clk), shifts it into a 7-sample
//   window (cleared at sc_first = zero padding left), then shifts 3 zeros (flush, zero padding
//   right) during which sc_ready = 0. Per-pixel side-band (cfg, PC, L) is latched at sc_first (F).
//   A new scan is started only if the output path has a free slot (credit counter `used_q` over the
//   output FIFO), so nothing behind the FE ever has to stall: m_axis_depth back-pressure ends up
//   as sc_ready = 0 on the first beat of a scan, which stalls the hist_unit swap and s_axis_evt.
// FIR (5 register stages): window -> pre-add (3 adders) -> 4 multipliers -> 2 adds -> y (u27).
// Argmax (1 stage): first strict maximum, ym1 latched with the new max, yp1 = next y after it.
// Back end (BE, one pixel at a time, 15 clk): diff/den/num -> magnitudes, valid, conf -> frac_div
//   (1+7 clk) -> sign fix-up, k*256+frac -> scaler product (s36) -> >>16, +OFF, clamp -> FIFO.
// Minimum spacing between two pixels at the argmax output is B+3 >= 19 clk > BE latency, so the
// BE of pixel N overlaps the scan of pixel N+1 and never blocks.
// Debug histogram: scan beats of a pixel whose cfg dbg bit is set are copied into a 2-entry FIFO
//   to m_axis_hist; while that FIFO is full the scan stalls (lossless).
module peak_unit #(
  parameter int LOG2B_P    = 10,
  parameter int CFG_W      = 104,
  parameter int OFIFO_LOG2 = 3
) (
  input  logic             clk,
  input  logic             rst,
  // scan stream from hist_unit
  input  logic             sc_valid,
  output logic             sc_ready,
  input  logic [15:0]      sc_data,
  input  logic             sc_first,
  input  logic             sc_last,
  input  logic [19:0]      sc_pc,
  input  logic [CFG_W-1:0] sc_cfg,
  input  logic [3:0]       sc_l,
  // depth output
  output logic [31:0]      m_depth_tdata,
  output logic             m_depth_tuser,
  output logic             m_depth_tlast,
  output logic             m_depth_tvalid,
  input  logic             m_depth_tready,
  // debug histogram output
  output logic [15:0]      m_hist_tdata,
  output logic             m_hist_tlast,
  output logic             m_hist_tvalid,
  input  logic             m_hist_tready
);
  localparam int AW = LOG2B_P;        // bin index width
  localparam int JW = LOG2B_P + 1;    // window position (0 .. B+2)
  localparam int OD = 1 << OFIFO_LOG2;
  // cfg layout (packed by dtof_top)
  localparam int C_TAPS = 0, C_TDET = 32, C_MM = 64, C_OFF = 80, C_CS = 96;
  localparam int C_SOF = 101, C_EOL = 102, C_DBG = 103;

  // ================================================================ front end
  logic          fe_busy;
  logic [1:0]    fl_cnt;
  logic [JW-1:0] j_q, j_new;
  logic [OFIFO_LOG2:0] used_q;
  logic          hf_in_ready, sc_dbg, can_start, sc_fire, first_fire, flush, shift, pop_depth;
  logic [111:0]  x_q;   // x0 (oldest) = [15:0] ... x6 (newest) = [111:96]

  assign sc_dbg     = sc_cfg[C_DBG];
  assign can_start  = !fe_busy && (fl_cnt == 2'd0) && (used_q != (OFIFO_LOG2+1)'(OD));
  assign sc_ready   = (fe_busy || can_start) && (!sc_dbg || hf_in_ready);
  assign sc_fire    = sc_valid && sc_ready;
  assign first_fire = sc_fire && !fe_busy;
  assign flush      = (fl_cnt != 2'd0);
  assign shift      = sc_fire || flush;
  assign j_new      = first_fire ? '0 : j_q + 1'b1;

  // per-pixel side band, latched at the first scan beat
  logic [31:0] f_taps, f_tdet;
  logic [15:0] f_mm, f_off;
  logic [4:0]  f_cs;
  logic        f_sof, f_eol;
  logic [19:0] f_pc;
  logic [3:0]  f_l;

  always_ff @(posedge clk) begin
    if (rst) begin
      fe_busy <= 1'b0;
      fl_cnt  <= 2'd0;
      j_q     <= '0;
      used_q  <= '0;
    end else begin
      if (first_fire) fe_busy <= 1'b1;
      if (sc_fire && sc_last) begin
        fe_busy <= 1'b0;
        fl_cnt  <= 2'd3;
      end else if (flush) begin
        fl_cnt  <= fl_cnt - 2'd1;
      end
      if (shift) j_q <= j_new;
      used_q <= used_q + (OFIFO_LOG2+1)'(first_fire) - (OFIFO_LOG2+1)'(pop_depth);
    end
  end

  always_ff @(posedge clk) begin
    if (shift) x_q <= first_fire ? {sc_data, 96'd0} : {(flush ? 16'd0 : sc_data), x_q[111:16]};
    if (first_fire) begin
      f_taps <= sc_cfg[C_TAPS +: 32];
      f_tdet <= sc_cfg[C_TDET +: 32];
      f_mm   <= sc_cfg[C_MM +: 16];
      f_off  <= sc_cfg[C_OFF +: 16];
      f_cs   <= sc_cfg[C_CS +: 5];
      f_sof  <= sc_cfg[C_SOF];
      f_eol  <= sc_cfg[C_EOL];
      f_pc   <= sc_pc;
      f_l    <= sc_l;
    end
  end

  // background bg = (PC >> L) * (h0 + 2*(h1+h2+h3)), valid 2 clk after F is loaded
  logic [19:0] pcs_full;
  logic [15:0] pcs_q;
  logic [10:0] sumh_q;
  logic [26:0] bg_q;
  assign pcs_full = f_pc >> f_l;
  always_ff @(posedge clk) begin
    pcs_q  <= pcs_full[15:0];      // L >= 4 so bits 19:16 are zero
    sumh_q <= {3'b0, f_taps[7:0]}
              + {({2'b0, f_taps[15:8]} + {2'b0, f_taps[23:16]} + {2'b0, f_taps[31:24]}), 1'b0};
    bg_q   <= pcs_q * sumh_q;
  end

  // ================================================================ FIR
  // stage 0: window position
  logic          v0, last0;
  logic [AW-1:0] idx0;
  logic [JW-1:0] jm3;
  assign jm3 = j_new - JW'(3);
  always_ff @(posedge clk) begin
    if (rst) begin
      v0 <= 1'b0; last0 <= 1'b0;
    end else begin
      v0    <= shift && (j_new >= JW'(3));
      last0 <= flush && (fl_cnt == 2'd1);
    end
    idx0 <= jm3[AW-1:0];
  end

  // stage 1: pre-add; taps for the multiplier stage are taken from F when idx 0 enters stage 1
  logic          v1, last1;
  logic [AW-1:0] idx1;
  logic [15:0]   c1;
  logic [16:0]   s1, s2, s3;
  logic [31:0]   y_taps;
  always_ff @(posedge clk) begin
    if (rst) begin
      v1 <= 1'b0; last1 <= 1'b0;
    end else begin
      v1 <= v0; last1 <= last0;
    end
    idx1 <= idx0;
    c1   <= x_q[48 +: 16];
    s1   <= {1'b0, x_q[32 +: 16]} + {1'b0, x_q[64 +: 16]};
    s2   <= {1'b0, x_q[16 +: 16]} + {1'b0, x_q[80 +: 16]};
    s3   <= {1'b0, x_q[0  +: 16]} + {1'b0, x_q[96 +: 16]};
    if (v0 && idx0 == '0) y_taps <= f_taps;
  end

  // stage 2: 4 multipliers
  logic          v2, last2;
  logic [AW-1:0] idx2;
  logic [23:0]   m0;
  logic [24:0]   m1, m2, m3;
  always_ff @(posedge clk) begin
    if (rst) begin
      v2 <= 1'b0; last2 <= 1'b0;
    end else begin
      v2 <= v1; last2 <= last1;
    end
    idx2 <= idx1;
    m0   <= y_taps[7:0]   * c1;
    m1   <= y_taps[15:8]  * s1;
    m2   <= y_taps[23:16] * s2;
    m3   <= y_taps[31:24] * s3;
  end

  // stage 3/4: adder tree
  logic          v3, last3, v4, last4;
  logic [AW-1:0] idx3, idx4;
  logic [25:0]   a01, a23;
  logic [26:0]   y4;
  always_ff @(posedge clk) begin
    if (rst) begin
      v3 <= 1'b0; last3 <= 1'b0; v4 <= 1'b0; last4 <= 1'b0;
    end else begin
      v3 <= v2; last3 <= last2; v4 <= v3; last4 <= last3;
    end
    idx3 <= idx2;
    a01  <= {2'b0, m0} + {1'b0, m1};
    a23  <= {1'b0, m2} + {1'b0, m3};
    idx4 <= idx3;
    y4   <= {1'b0, a01} + {1'b0, a23};
  end

  // ================================================================ argmax
  logic [26:0]   ymax, ym1_q, yp1_q, yprev;
  logic [AW-1:0] k_q;
  logic          cap, done5;
  logic          newmax;
  // back-end copy of the side band, taken when bin 0 reaches the argmax (F still holds this pixel)
  logic [26:0]   a_bg;
  logic [31:0]   a_tdet;
  logic [15:0]   a_mm, a_off;
  logic [4:0]    a_cs;
  logic          a_sof, a_eol;

  assign newmax = (idx4 == '0) || (y4 > ymax);

  always_ff @(posedge clk) begin
    if (rst) begin
      done5 <= 1'b0;
      cap   <= 1'b0;
    end else begin
      done5 <= v4 && last4;
      if (v4) begin
        if (newmax) cap <= 1'b1;
        else        cap <= 1'b0;
      end
    end
    if (v4) begin
      yprev <= y4;
      if (newmax) begin
        ymax  <= y4;
        k_q   <= idx4;
        ym1_q <= (idx4 == '0) ? 27'd0 : yprev;
        yp1_q <= 27'd0;
      end else if (cap) begin
        yp1_q <= y4;
      end
      if (idx4 == '0) begin
        a_bg   <= bg_q;
        a_tdet <= f_tdet;
        a_mm   <= f_mm;
        a_off  <= f_off;
        a_cs   <= f_cs;
        a_sof  <= f_sof;
        a_eol  <= f_eol;
      end
    end
  end

  // ================================================================ back end
  // BE1: differences
  logic                b1;
  logic [AW-1:0]       b_k;
  logic signed [27:0]  b_sd;     // ym1 - yp1
  logic signed [28:0]  b_ds;     // ym1 + yp1 - 2*y0   (den = 2*b_ds)
  logic signed [27:0]  b_diff;   // y0 - bg
  logic [31:0]         b_tdet;
  logic [15:0]         b_mm, b_off;
  logic [4:0]          b_cs;
  logic                b_sof, b_eol;
  always_ff @(posedge clk) begin
    if (rst) b1 <= 1'b0;
    else     b1 <= done5;
    if (done5) begin
      b_k    <= k_q;
      b_sd   <= $signed({1'b0, ym1_q}) - $signed({1'b0, yp1_q});
      b_ds   <= $signed({2'b0, ym1_q}) + $signed({2'b0, yp1_q}) - $signed({1'b0, ymax, 1'b0});
      b_diff <= $signed({1'b0, ymax}) - $signed({1'b0, a_bg});
      b_tdet <= a_tdet;
      b_mm   <= a_mm;
      b_off  <= a_off;
      b_cs   <= a_cs;
      b_sof  <= a_sof;
      b_eol  <= a_eol;
    end
  end

  // BE2: magnitudes, signs, detect, confidence
  logic        b2;
  logic [26:0] c_a;
  logic [29:0] c_d;
  logic        c_neg, c_valid;
  logic [7:0]  c_conf;
  logic [27:0] sd_abs;
  logic [28:0] ds_abs;
  logic [26:0] diff_sh;
  assign sd_abs  = b_sd[27] ? 28'(-b_sd) : 28'(b_sd);
  assign ds_abs  = b_ds[28] ? 29'(-b_ds) : 29'(b_ds);
  assign diff_sh = b_diff[26:0] >> b_cs;
  always_ff @(posedge clk) begin
    if (rst) b2 <= 1'b0;
    else     b2 <= b1;
    if (b1) begin
      c_a     <= sd_abs[26:0];                       // |ym1-yp1| < 2^27
      c_d     <= {ds_abs[28:0], 1'b0};               // |den| = 2*|ds| < 2^30
      c_neg   <= (b_sd[27] != b_ds[28]) && (b_sd != 28'sd0);
      c_valid <= !b_diff[27] && ({5'd0, b_diff[26:0]} > b_tdet);
      c_conf  <= (b_diff[27] || b_diff == 28'sd0) ? 8'd0 :
                 ((diff_sh[26:8] != 19'd0) ? 8'd255 : diff_sh[7:0]);
    end
  end

  // divider (start = b2)
  logic       dv_busy, dv_done;
  logic [7:0] dv_q;
  frac_div u_div (
    .clk(clk), .rst(rst), .start(b2), .a(c_a), .d(c_d),
    .busy(dv_busy), .done(dv_done), .q(dv_q)
  );

  // BE3: sign fix-up, k*256 + frac  (s19)
  logic               b3;
  logic signed [18:0] e_kf;
  logic signed [18:0] frac_s;
  assign frac_s = c_neg ? -$signed({11'd0, dv_q}) : $signed({11'd0, dv_q});
  always_ff @(posedge clk) begin
    if (rst) b3 <= 1'b0;
    else     b3 <= dv_done;
    if (dv_done) e_kf <= $signed({1'b0, b_k, 8'd0}) + frac_s;
  end

  // BE4: scaler product P = kf * MM (s36), registered output (DSP friendly)
  logic               b4;
  logic signed [35:0] g_p;
  always_ff @(posedge clk) begin
    if (rst) b4 <= 1'b0;
    else     b4 <= b3;
    if (b3) g_p <= e_kf * $signed({1'b0, b_mm});
  end

  // BE5: S = P >>> 16, D = S + OFF, clamp to u16; output word
  logic               b5;
  logic signed [20:0] h_d;
  logic [15:0]        h_depth;
  logic [33:0]        o_word;
  assign h_d     = $signed({g_p[35], g_p[35:16]}) + $signed({{5{b_off[15]}}, b_off});
  assign h_depth = h_d[20] ? 16'd0 : ((h_d[19:16] != 4'd0) ? 16'hFFFF : h_d[15:0]);
  always_ff @(posedge clk) begin
    if (rst) b5 <= 1'b0;
    else     b5 <= b4;
    if (b4) o_word <= {b_eol, b_sof, c_valid, 7'd0, c_conf, h_depth};
  end

  // ================================================================ output FIFOs
  logic        of_in_ready;
  logic [33:0] of_out;
  dtof_fifo #(.W(34), .LOG2D(OFIFO_LOG2)) u_ofifo (
    .clk(clk), .rst(rst),
    .in_valid(b5), .in_ready(of_in_ready), .in_data(o_word),
    .out_valid(m_depth_tvalid), .out_ready(m_depth_tready), .out_data(of_out)
  );
  assign m_depth_tdata = of_out[31:0];
  assign m_depth_tuser = of_out[32];
  assign m_depth_tlast = of_out[33];
  assign pop_depth     = m_depth_tvalid && m_depth_tready;

  logic [16:0] hf_out;
  dtof_fifo #(.W(17), .LOG2D(1)) u_hfifo (
    .clk(clk), .rst(rst),
    .in_valid(sc_fire && sc_dbg), .in_ready(hf_in_ready), .in_data({sc_last, sc_data}),
    .out_valid(m_hist_tvalid), .out_ready(m_hist_tready), .out_data(hf_out)
  );
  assign m_hist_tdata = hf_out[15:0];
  assign m_hist_tlast = hf_out[16];

`ifdef SIM_ASSERT
  logic [JW-1:0] bmax;
  assign bmax = JW'((1 << f_l) - 1);
  always @(posedge clk) begin
    if (!rst) begin
      if (sc_fire) begin
        assert (sc_first == !fe_busy) else $fatal(1, "peak_unit: sc_first mismatch");
        assert (first_fire || (sc_last == (j_new == bmax))) else $fatal(1, "peak_unit: sc_last at wrong bin");
      end
      assert (!(sc_valid && flush && sc_ready)) else $fatal(1, "peak_unit: scan accepted during flush");
      assert (!(done5 && (b1 || b2 || dv_busy || b3 || b4 || b5))) else $fatal(1, "peak_unit: back end overrun");
      assert (!(b5 && !of_in_ready)) else $fatal(1, "peak_unit: output FIFO overflow");
      assert (used_q <= (OFIFO_LOG2+1)'(OD)) else $fatal(1, "peak_unit: credit counter overflow");
    end
  end
`endif

  /* verilator lint_off UNUSEDSIGNAL */
  logic unused_ok;
  assign unused_ok = ^{pcs_full[19:16], sc_cfg, dv_busy, sc_first, jm3[AW], sd_abs[27], g_p[15:0],
                      of_in_ready};   // cfg is read via F; others only checked under SIM_ASSERT
  /* verilator lint_on UNUSEDSIGNAL */
endmodule
