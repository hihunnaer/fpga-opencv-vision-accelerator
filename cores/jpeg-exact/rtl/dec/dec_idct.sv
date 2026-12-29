// dec_idct: coefficient blocks -> dequantisation -> 2-D islow IDCT -> 8-bit samples.
//   coefficient records {end, wr, comp, k, val} from dec_huff are dequantised (val * Q[tq][k])
//   and stored at their natural position in one of two block banks (64 x s16 + valid mask);
//   column pass (idct1d PASS 1) -> ping-pong workspace 2 x 8 x 8 x s18 -> row pass (PASS 2)
//   -> 2 result slots -> serializer: 64 samples per block, row-major, 1 per clock.
module dec_idct (
  input  logic        clk,
  input  logic        rst,
  input  logic        start,
  // quantisation tables (written by dec_parser, zig-zag order)
  input  logic        qt_we,
  input  logic [7:0]  qt_waddr,
  input  logic [7:0]  qt_wdata,
  input  logic [5:0]  tq,           // {tq2, tq1, tq0}
  // coefficient records
  input  logic [25:0] c_data,
  input  logic        c_valid,
  output logic        c_ready,
  // samples
  output logic [7:0]  s_data,
  output logic        s_valid,
  input  logic        s_ready
);
  `include "zigzag.svh"

  logic [7:0] qtab [0:255];
  always_ff @(posedge clk) if (qt_we) qtab[qt_waddr] <= qt_wdata;

  // ---------------- coefficient banks ----------------
  logic [1023:0] cb0, cb1;          // 64 x s16 each
  logic [63:0]   m0, m1;            // written flags (unwritten = 0)
  logic [1:0]    full;
  logic          wb, rb;
  logic          c_end, c_wr;
  logic [1:0]    c_comp;
  logic [5:0]    c_k, c_nat;
  logic [15:0]   c_val;
  assign {c_end, c_wr, c_comp, c_k, c_val} = c_data;
  assign c_nat   = nat_of_zz(c_k);
  assign c_ready = !full[wb];
  logic [1:0]  tq_c;
  always_comb begin
    case (c_comp)
      2'd1:    tq_c = tq[3:2];
      2'd2:    tq_c = tq[5:4];
      default: tq_c = tq[1:0];
    endcase
  end
  logic [7:0]  qv;
  assign qv = qtab[{tq_c, c_k}];
  logic signed [23:0] deq;
  assign deq = $signed(c_val) * $signed({1'b0, qv});
  logic fire;
  assign fire = c_valid && c_ready;

  logic launch_c, rel;              // column launch, bank release (at column 7)
  logic [2:0] ccol;

  genvar gk;
  generate
    for (gk = 0; gk < 64; gk++) begin : g_cb
      always_ff @(posedge clk) begin
        if (fire && c_wr && c_nat == 6'(gk)) begin
          if (wb) cb1[16*gk +: 16] <= deq[15:0];
          else    cb0[16*gk +: 16] <= deq[15:0];
        end
      end
    end
  endgenerate
  always_ff @(posedge clk) begin
    if (rst || start) begin
      full <= 2'b00;
      wb   <= 1'b0;
      m0   <= 64'd0;
      m1   <= 64'd0;
    end else begin
      if (fire && c_wr) begin
        if (wb) m1[c_nat] <= 1'b1;
        else    m0[c_nat] <= 1'b1;
      end
      if (fire && c_end) begin
        full[wb] <= 1'b1;
        wb <= !wb;
      end
      if (rel) begin
        full[rb] <= 1'b0;
        if (rb) m1 <= 64'd0;
        else    m0 <= 64'd0;
      end
    end
  end

  // ---------------- column pass ----------------
  logic [1023:0] cbr;
  logic [63:0]   mr;
  assign cbr = rb ? cb1 : cb0;
  assign mr  = rb ? m1 : m0;
  logic [143:0] cvec;
  // constant-index loops only: a variable part-select (x[16*(8*r+ccol) +: 16]) becomes a
  // full-width $shiftx in Yosys 0.33 (~100k LUT4 for this module, bug B28)
  always_comb begin
    cvec = 144'd0;
    for (int r = 0; r < 8; r++)
      for (int c = 0; c < 8; c++)
        if (ccol == 3'(c) && mr[8*r + c])
          cvec[18*r +: 18] = {{2{cbr[16*(8*r + c) + 15]}}, cbr[16*(8*r + c) +: 16]};
  end
  logic [1:0] wsfull;
  logic       wsw;                  // workspace bank written by the column pass
  assign launch_c = full[rb] && !wsfull[wsw];
  assign rel      = launch_c && (ccol == 3'd7);
  // registered launch (the 64-entry mux is a long path)
  logic         lc_q;
  logic [143:0] cvec_q;
  logic [2:0]   lcol_q;
  logic         lws_q;
  // AVX2 islow shortcut (B34): when no coefficient of rows 1..7 (natural 8..63) is nonzero in
  // the whole block, the workspace is in0 << PASS1_BITS in 16-bit lanes (wraps) instead of
  // the saturating column pass. Written AC coefficients are never zero, so the mask decides.
  logic         ldco_q;
  logic [15:0]  lin0_q;
  always_ff @(posedge clk) begin
    lc_q   <= launch_c && !rst && !start;
    cvec_q <= cvec;
    lcol_q <= ccol;
    lws_q  <= wsw;
    ldco_q <= (mr[63:8] == 56'd0);
    lin0_q <= 16'(cvec[15:0] << 2);
  end
  logic         cv;
  logic [143:0] cres;
  idct1d #(.PASS(1)) u_col (.clk(clk), .in_valid(lc_q), .in_vec(cvec_q), .out_valid(cv), .out_vec(cres));
  logic [2:0]  cpcol [0:3];
  logic        cpws  [0:3];
  logic        cpdco [0:3];
  logic [15:0] cpin0 [0:3];
  always_ff @(posedge clk) begin
    cpcol[0] <= lcol_q; cpws[0] <= lws_q; cpdco[0] <= ldco_q; cpin0[0] <= lin0_q;
    for (int i = 1; i < 4; i++) begin
      cpcol[i] <= cpcol[i-1]; cpws[i] <= cpws[i-1]; cpdco[i] <= cpdco[i-1]; cpin0[i] <= cpin0[i-1];
    end
  end
  logic [143:0] cres_w;              // column result after the DC-only shortcut
  always_comb begin
    for (int r = 0; r < 8; r++)
      cres_w[18*r +: 18] = cpdco[3] ? {{2{cpin0[3][15]}}, cpin0[3]} : cres[18*r +: 18];
  end
  // workspace: ws[bank][row][col], s18
  logic [1151:0] ws0, ws1;          // 64 x 18
  logic          set_ws;
  assign set_ws = cv && (cpcol[3] == 3'd7);
  always_ff @(posedge clk) begin
    if (cv) begin
      for (int r = 0; r < 8; r++)
        for (int c = 0; c < 8; c++)
          if (cpcol[3] == 3'(c)) begin
            if (cpws[3]) ws1[18*(8*r + c) +: 18] <= cres_w[18*r +: 18];
            else         ws0[18*(8*r + c) +: 18] <= cres_w[18*r +: 18];
          end
    end
  end
  always_ff @(posedge clk) begin
    if (rst || start) begin
      rb   <= 1'b0;
      ccol <= 3'd0;
      wsw  <= 1'b0;
    end else if (launch_c) begin
      ccol <= ccol + 3'd1;
      if (ccol == 3'd7) begin
        rb  <= !rb;
        wsw <= !wsw;
      end
    end
  end

  // ---------------- row pass ----------------
  logic       wsr;                  // workspace bank read by the row pass
  logic [2:0] rrow;
  logic [1:0] slot_busy, slot_valid;
  logic       lsel, ssel;
  logic       launch_r;
  assign launch_r = wsfull[wsr] && !slot_busy[lsel];
  logic [143:0] rvec;
  logic [1151:0] wsr_v;
  assign wsr_v = wsr ? ws1 : ws0;
  always_comb begin
    rvec = 144'd0;
    for (int i = 0; i < 8; i++)
      if (rrow == 3'(i)) rvec = wsr_v[144*i +: 144];
  end
  always_ff @(posedge clk) begin
    if (rst || start) begin
      wsfull <= 2'b00;
      wsr    <= 1'b0;
      rrow   <= 3'd0;
    end else begin
      if (set_ws) wsfull[cpws[3]] <= 1'b1;
      if (launch_r) begin
        rrow <= rrow + 3'd1;
        if (rrow == 3'd7) begin
          wsfull[wsr] <= 1'b0;
          wsr <= !wsr;
        end
      end
    end
  end
  logic         rlq;
  logic [143:0] rvec_q;
  logic         rsl_q;
  always_ff @(posedge clk) begin
    rlq    <= launch_r && !rst && !start;
    rvec_q <= rvec;
    rsl_q  <= lsel;
  end
  logic         rv;
  logic [143:0] rres;
  idct1d #(.PASS(2)) u_row (.clk(clk), .in_valid(rlq), .in_vec(rvec_q), .out_valid(rv), .out_vec(rres));
  logic rps [0:3];
  always_ff @(posedge clk) begin
    rps[0] <= rsl_q;
    for (int i = 1; i < 4; i++) rps[i] <= rps[i-1];
  end

  // ---------------- result slots + serializer ----------------
  logic [63:0] slot0, slot1;        // 8 samples each
  logic [2:0]  u;
  always_ff @(posedge clk) begin
    if (rv) begin
      for (int i = 0; i < 8; i++) begin
        if (rps[3]) slot1[8*i +: 8] <= rres[18*i +: 8];
        else        slot0[8*i +: 8] <= rres[18*i +: 8];
      end
    end
  end
  assign s_valid = slot_valid[ssel];
  logic [63:0] slot_r;
  assign slot_r = ssel ? slot1 : slot0;
  always_comb begin
    s_data = 8'd0;
    for (int i = 0; i < 8; i++)
      if (u == 3'(i)) s_data = slot_r[8*i +: 8];
  end
  always_ff @(posedge clk) begin
    if (rst || start) begin
      slot_busy  <= 2'b00;
      slot_valid <= 2'b00;
      lsel <= 1'b0;
      ssel <= 1'b0;
      u    <= 3'd0;
    end else begin
      if (launch_r) begin
        slot_busy[lsel] <= 1'b1;
        lsel <= !lsel;
      end
      if (rv) slot_valid[rps[3]] <= 1'b1;
      if (s_valid && s_ready) begin
        u <= u + 3'd1;
        if (u == 3'd7) begin
          slot_valid[ssel] <= 1'b0;
          slot_busy[ssel]  <= 1'b0;
          ssel <= !ssel;
        end
      end
    end
  end
  wire unused = &{1'b0, deq[23:16]};
endmodule
