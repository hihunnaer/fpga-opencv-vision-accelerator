// Producer: for every scale of the (driver-computed) scale table
//   1. resizes the frame buffer with OpenCV INTER_LINEAR_EXACT (from the ORIGINAL image,
//      driver-computed per-axis (index, c1) coefficient tables, 2 cycles / pixel),
//   2. builds the integral image mod 2^18 row by row and writes it into the band
//      memories (circular buffer of BAND_SLOTS integral rows, row 0 = zero row),
//   3. computes the 22x22 normalisation-rectangle sum / square sum of every window
//      with a running box filter (column sums over 22 rows + 22-column window),
//      nf = 484*sqsum - sum^2, gate nf > NF_THR, and
//   4. sends passing windows through the exact rsqrt pipeline into the window queue.
// All stalls happen at token issue; tokens already issued never stall.
// SPDX-License-Identifier: MIT
module haar_producer #(
  parameter integer MAX_W      = 320,
  parameter integer MAX_H      = 240,
  parameter integer FBAW       = 17,
  parameter integer BAW        = 14,
  parameter integer COEF_AW    = 12,
  parameter integer QD         = 64,
  parameter integer TW         = 6
) (
  input  logic               clk,
  input  logic               rst,
  input  logic               start,
  input  logic [10:0]        cfg_w,
  input  logic [10:0]        cfg_h,
  input  logic [6:0]         cfg_nscales,
  input  logic [31:0]        cfg_nf_thr,
  input  logic               cfg_bank,
  // scale table RAM (32-bit words, address {bank, idx[5:0], word[1:0]})
  output logic [8:0]         st_raddr,
  input  logic [31:0]        st_rdata,
  // coefficient RAM ({c1[8:0], i[11:0]}, address {bank, idx})
  output logic [COEF_AW:0]   cf_raddr,
  input  logic [20:0]        cf_rdata,
  // frame buffer read ports
  output logic [FBAW-1:0]    fb_addr_a,
  output logic [FBAW-1:0]    fb_addr_b,
  input  logic [7:0]         fb_data_a,
  input  logic [7:0]         fb_data_b,
  // band write (broadcast to every band copy)
  output logic               bw_en,
  output logic               bw_en_next,     // bw_en one cycle ahead (engines stall issue)
  output logic [BAW-1:0]     bw_addr,
  output logic [17:0]        bw_data,
  // window queue
  output logic               push_v,
  output logic [5:0]         push_scale,
  output logic [10:0]        push_x,
  output logic [10:0]        push_y,
  output logic [15:0]        push_g,
  output logic [31:0]        push_vnf,
  output logic               push_adj,
  input  logic [TW:0]        q_count,
  input  logic               q_empty,
  input  logic [15:0]        q_oldest_g,
  output logic [15:0]        g_done,
  output logic               done,
  // statistics
  output logic [31:0]        st_positions,
  output logic [31:0]        st_varpass,
  output logic [31:0]        st_stall
);
  localparam integer ROWLEN = MAX_W + 1;
  localparam integer BAND_SLOTS = 32;

  // ------------------------------------------------------------------ scale state
  typedef enum logic [3:0] {
    S_IDLE, S_LOAD0, S_LOAD1, S_LOAD2, S_LOAD3, S_ZWAIT, S_ZROW, S_ROW0, S_ROW1, S_ROW2,
    S_ROWW, S_PIX, S_FIN
  } state_t;
  state_t state;

  logic [6:0]  sidx;
  logic [11:0] sw, sh, ylim;
  logic [1:0]  step;
  logic [15:0] xb, yb;
  logic [15:0] g_next;       // global index of the next integral row to be written
  logic [15:0] g0;           // global index of integral row 0 of this scale
  logic [11:0] dy, dx;
  logic [11:0] iy0;
  logic [8:0]  c1y;
  logic [FBAW-1:0] rowa, rowb;

  localparam [15:0] BS16 = BAND_SLOTS[15:0];
  // queue state registered for timing: oldest_g only increases and empty only matters for
  // rows written ahead of every queued window, so a one-cycle-old value is conservative
  logic        qe_r;
  logic [15:0] qold_r;
  always_ff @(posedge clk) begin
    qe_r   <= q_empty;
    qold_r <= q_oldest_g;
  end
  logic [15:0] grow;         // global integral row written by the pixel row dy
  assign grow = g0 + {4'd0, dy} + 16'd1;
  /* verilator lint_off UNUSEDSIGNAL */
  logic [11:0] iy1;
  logic [23:0] rowa_p, rowb_p;   // source row start addresses (only FBAW bits used)
  assign iy1 = (iy0 == {1'b0, cfg_h} - 12'd1) ? iy0 : iy0 + 12'd1;
  assign rowa_p = {12'd0, iy0} * {13'd0, cfg_w};
  assign rowb_p = {12'd0, iy1} * {13'd0, cfg_w};
  logic [15:0] cf_x, cf_y;   // coefficient table addresses (only COEF_AW bits used)
  /* verilator lint_on UNUSEDSIGNAL */
  assign cf_x = xb + {4'd0, dx};
  assign cf_y = yb + {4'd0, dy};
  // band slot availability for global row gw
  function automatic logic band_ok(input [15:0] gw, input empty, input [15:0] oldest);
    logic [15:0] d;
    begin
      d = gw - oldest;
      band_ok = empty || (d < BS16);
    end
  endfunction

  // ------------------------------------------------------------------ token pipeline
  // stage arrays (index = stage number); P = pixel token, Z = zero-write token
  logic        tv [1:9];
  logic        tz [1:9];
  logic        tfirst [1:9];     // first pixel token of the row
  logic        tlast [1:9];      // last token of an integral row (row complete when written)
  logic [11:0] tdx [1:9];
  logic [11:0] tdy [1:9];
  logic [15:0] tg [1:9];         // global integral row written by the token
  logic [BAW-1:0] taddr [1:9];   // band address written by the token
  logic        tcand [1:9];      // token is a grid window candidate
  logic [5:0]  tsc [1:9];        // scale index of the token (the FSM may already be on the next scale)
  logic [8:0]  tc1x [1:9];
  logic [8:0]  tc1y [1:9];
  logic [FBAW-1:0] trowb [1:9];
  logic [11:0] tix0, tix1;

  logic        issue_p, issue_z, issue_last;
  logic        prev_issue_p;
  logic        cand0;
  logic [BAW-1:0] addr0;
  logic        zfirst;

  // reservation of queue entries for candidate tokens in flight
  logic [TW+1:0] rsv;
  logic          rsv_inc, rsv_dec_rej;
  logic          credit_ok;
  localparam integer QLIM_I = QD - 1;
  localparam [TW+1:0] QLIM = QLIM_I[TW+1:0];
  assign credit_ok = ({1'b0, q_count} + rsv) < QLIM;

  // potential window at (dx, dy) of the scaled image
  logic [11:0] wx0, wy0;
  assign wx0 = dx - 12'd23;
  assign wy0 = dy - 12'd23;
  assign cand0 = (dx >= 12'd23) && (dy >= 12'd23) && (wy0 < ylim) && (wx0 + 12'd24 <= sw) &&
                 ((step != 2'd2) || (!wx0[0] && !wy0[0]));

  function automatic [BAW-1:0] baddr(input [4:0] slot, input [11:0] col);
    /* verilator lint_off UNUSEDSIGNAL */
    reg [31:0] t;
    /* verilator lint_on UNUSEDSIGNAL */
    begin
      t = {27'd0, slot} * ROWLEN + {20'd0, col};
      baddr = t[BAW-1:0];
    end
  endfunction

  logic pipe_busy;      // any token in stages 1..5 (column state hazards)
  logic pipe_any;
  always @* begin
    pipe_busy = 1'b0;
    pipe_any = 1'b0;
    for (int k = 1; k <= 6; k++) pipe_busy = pipe_busy | tv[k];
    for (int k = 1; k <= 9; k++) pipe_any = pipe_any | tv[k];
  end

  // ------------------------------------------------------------------ control FSM
  always @* begin
    issue_p = 1'b0;
    issue_z = 1'b0;
    issue_last = 1'b0;
    addr0 = '0;
    zfirst = 1'b0;
    st_raddr = {cfg_bank, sidx[5:0], 2'd0};
    cf_raddr = {cfg_bank, cf_y[COEF_AW-1:0]};
    case (state)
      S_LOAD0: st_raddr = {cfg_bank, sidx[5:0], 2'd0};
      S_LOAD1: st_raddr = {cfg_bank, sidx[5:0], 2'd1};
      S_LOAD2: st_raddr = {cfg_bank, sidx[5:0], 2'd2};
      S_ZROW: begin
        issue_z = 1'b1;
        addr0 = baddr(g0[4:0], dx);
        issue_last = (dx == sw);
      end
      S_ROW0: cf_raddr = {cfg_bank, cf_y[COEF_AW-1:0]};
      S_ROWW: begin
        // prefetch the x coefficient of dx = 0 (a pixel token always follows a
        // non-issue cycle, so its coefficient is read one cycle ahead of issue)
        cf_raddr = {cfg_bank, cf_x[COEF_AW-1:0]};
        if (band_ok(grow, qe_r, qold_r)) begin
          issue_z = 1'b1;
          addr0 = baddr(grow[4:0], 12'd0);
        end
      end
      S_PIX: begin
        cf_raddr = {cfg_bank, cf_x[COEF_AW-1:0]};
        if (!prev_issue_p && (!cand0 || credit_ok)) begin
          issue_p = 1'b1;
          addr0 = baddr(grow[4:0], dx + 12'd1);
          issue_last = (dx == sw - 12'd1);
          zfirst = (dx == 12'd0);
        end
      end
      default: ;
    endcase
  end
  assign rsv_inc = issue_p && cand0;

  always_ff @(posedge clk) begin
    if (rst) begin
      state <= S_IDLE;
      sidx <= 7'd0;
      g_next <= 16'd0;
      g0 <= 16'd0;
      done <= 1'b0;
      prev_issue_p <= 1'b0;
      dx <= 12'd0; dy <= 12'd0;
      st_stall <= 32'd0;
    end else begin
      prev_issue_p <= issue_p;
      case (state)
        S_IDLE: if (start) begin
          sidx <= 7'd0;
          done <= 1'b0;
          st_stall <= 32'd0;
          state <= S_LOAD0;
        end
        S_LOAD0: begin
          if (sidx >= cfg_nscales || sidx >= 7'd64) state <= S_FIN;
          else state <= S_LOAD1;
        end
        S_LOAD1: begin   // word 0 arrives
          sw <= st_rdata[11:0];
          sh <= st_rdata[27:16];
          state <= S_LOAD2;
        end
        S_LOAD2: begin   // word 1 arrives
          step <= st_rdata[1:0];
          ylim <= st_rdata[27:16];
          state <= S_LOAD3;
        end
        S_LOAD3: begin   // word 2 arrives
          xb <= st_rdata[15:0];
          yb <= st_rdata[31:16];
          g0 <= g_next;
          dx <= 12'd0;
          dy <= 12'd0;
          if (ylim == 12'd0 || sw < 12'd24 || sh < 12'd24 || sw > MAX_W[11:0] || sh > MAX_H[11:0]) begin
            sidx <= sidx + 7'd1;     // no window on this scale: skip it
            state <= S_LOAD0;
          end else begin
            g_next <= g_next + {4'd0, sh} + 16'd1;
            state <= S_ZWAIT;
          end
        end
        S_ZWAIT: begin
          if (band_ok(g0, qe_r, qold_r)) state <= S_ZROW;
          else st_stall <= st_stall + 32'd1;
        end
        S_ZROW: begin
          if (dx == sw) begin
            dx <= 12'd0;
            state <= S_ROW0;
          end else dx <= dx + 12'd1;
        end
        S_ROW0: begin    // wait for column-state hazards, read y coefficient
          if (dy == sh) begin
            sidx <= sidx + 7'd1;
            state <= S_LOAD0;
          end else if (!pipe_busy) state <= S_ROW1;
        end
        S_ROW1: begin
          iy0 <= cf_rdata[11:0];
          c1y <= cf_rdata[20:12];
          state <= S_ROW2;
        end
        S_ROW2: begin
          rowa <= rowa_p[FBAW-1:0];
          rowb <= rowb_p[FBAW-1:0];
          state <= S_ROWW;
        end
        S_ROWW: begin
          if (issue_z) begin
            dx <= 12'd0;
            state <= S_PIX;
          end else st_stall <= st_stall + 32'd1;
        end
        S_PIX: begin
          if (issue_p) begin
            if (dx == sw - 12'd1) begin
              dx <= 12'd0;
              dy <= dy + 12'd1;
              state <= S_ROW0;
            end else dx <= dx + 12'd1;
          end else if (!prev_issue_p) st_stall <= st_stall + 32'd1;
        end
        S_FIN: begin
          if (!pipe_any && rsv == '0 && !rs_busy) begin
            done <= 1'b1;
            state <= S_IDLE;
          end
        end
        default: state <= S_IDLE;
      endcase
    end
  end

  // ------------------------------------------------------------------ stage 1 (issue + 1)
  // coefficient for x arrives; FB row A read issued
  logic [11:0] ix0_c, ix1_c;
  logic [20:0] cfq;    // x coefficient of the token in stage 1 (registered at issue)
  assign ix0_c = cfq[11:0];
  assign ix1_c = (cfq[11:0] == {1'b0, cfg_w} - 12'd1) ? cfq[11:0] : cfq[11:0] + 12'd1;

  // frame buffer address mux: stage 1 reads row A, stage 2 reads row B
  always @* begin
    if (tv[2] && !tz[2]) begin
      fb_addr_a = trowb[2] + {{(FBAW-12){1'b0}}, tix0};
      fb_addr_b = trowb[2] + {{(FBAW-12){1'b0}}, tix1};
    end else begin
      fb_addr_a = rowa + {{(FBAW-12){1'b0}}, ix0_c};
      fb_addr_b = rowa + {{(FBAW-12){1'b0}}, ix1_c};
    end
  end

  // line memories (read at stage 1, written at stage 5)
  logic [17:0] lbii_rd;
  logic [7:0]  pdl_rd;
  logic [33:0] csq_rd;
  logic [4:0]  pdl_row;          // dy mod 22 for the row being issued
  localparam integer PDL_AW = $clog2(22 * MAX_W);
  logic [PDL_AW-1:0] pdl_raddr;
  /* verilator lint_off UNUSEDSIGNAL */
  logic [31:0] pdl_t;
  /* verilator lint_on UNUSEDSIGNAL */
  assign pdl_t = {27'd0, pdl_row} * MAX_W + {20'd0, dx};
  assign pdl_raddr = pdl_t[PDL_AW-1:0];

  // stage registers
  logic [7:0]  fa0, fa1, fb0, fb1;
  logic [15:0] h0_s4, h0_s5, h1_s5;
  logic [7:0]  pix_s5;           // pixel of the token in stage 6
  /* verilator lint_off UNUSEDSIGNAL */
  logic [23:0] vint;
  /* verilator lint_on UNUSEDSIGNAL */
  assign vint = {8'd0, 16'd256 - {7'd0, tc1y[5]}} * {8'd0, h0_s5} + {15'd0, tc1y[5]} * {8'd0, h1_s5} + 24'd32768;
  logic [7:0]  pold [2:6];
  logic [15:0] pq [3:6];         // p_old^2
  logic [33:0] csold [2:6];
  logic [17:0] lbii [2:6];
  logic [PDL_AW-1:0] tpdl [1:6];

  // stage 5 results
  logic [17:0] rowacc;
  logic [17:0] rowacc_n, ii_n;
  logic [12:0] cs_n;
  logic [20:0] cq_n;
  logic [7:0]  po5;
  logic [33:0] cso5;
  always @* begin
    po5  = pold[6];
    cso5 = csold[6];
    rowacc_n = (tfirst[6] ? 18'd0 : rowacc) + {10'd0, pix_s5};
    ii_n = ((tdy[6] != 12'd0) ? lbii[6] : 18'd0) + rowacc_n;
    cs_n = cso5[12:0] + {5'd0, pix_s5} - {5'd0, po5};
    cq_n = cso5[33:13] + {5'd0, pix_s5} * {5'd0, pix_s5} - {5'd0, pq[6]};
  end

  // band write at stage 5
  assign bw_en   = tv[6];
  assign bw_en_next = tv[5];   // the token pipeline never stalls: tv[6] <= tv[5]
  assign bw_addr = taddr[6];
  assign bw_data = tz[6] ? 18'd0 : ii_n;

  haar_ram_sdp #(.DW(18), .DEPTH(ROWLEN), .AW($clog2(ROWLEN))) u_lbii (
    .clk(clk), .we(tv[6] && !tz[6]), .waddr(tdx[6][$clog2(ROWLEN)-1:0] + 1'b1), .wdata(ii_n),
    .raddr(dx[$clog2(ROWLEN)-1:0] + 1'b1), .rdata(lbii_rd));
  haar_ram_sdp #(.DW(8), .DEPTH(22 * MAX_W), .AW(PDL_AW)) u_pdl (
    .clk(clk), .we(tv[6] && !tz[6]), .waddr(tpdl[6]), .wdata(pix_s5),
    .raddr(pdl_raddr), .rdata(pdl_rd));
  haar_ram_sdp #(.DW(34), .DEPTH(MAX_W), .AW($clog2(MAX_W))) u_csq (
    .clk(clk), .we(tv[6] && !tz[6]), .waddr(tdx[6][$clog2(MAX_W)-1:0]), .wdata({cq_n, cs_n}),
    .raddr(dx[$clog2(MAX_W)-1:0]), .rdata(csq_rd));

  // ------------------------------------------------------------------ stage 6/7: box sums, nf
  logic [12:0] hsr_s [0:21];
  logic [20:0] hsr_q [0:21];
  logic [16:0] hs;
  logic [24:0] hq;
  logic [34:0] nf7;
  logic        c7_v, c7_pass;
  /* verilator lint_off UNUSEDSIGNAL */
  logic [11:0] c7_dx, c7_dy;       // bit 11 unused (coordinates are 11 bits)
  /* verilator lint_on UNUSEDSIGNAL */
  logic [15:0] c7_g;
  logic [5:0]  c7_sc;
  logic        prev_pass;
  logic [16:0] hs_n;
  logic [24:0] hq_n;
  always @* begin
    hs_n = (tfirst[7] ? 17'd0 : hs) + {4'd0, cs6} - (tfirst[7] ? 17'd0 : {4'd0, hsr_s[21]});
    hq_n = (tfirst[7] ? 25'd0 : hq) + {4'd0, cq6} - (tfirst[7] ? 25'd0 : {4'd0, hsr_q[21]});
  end
  logic [12:0] cs6;
  logic [20:0] cq6;

  // ------------------------------------------------------------------ rsqrt
  localparam integer SBW = 6 + 11 + 11 + 16 + 1;
  logic          rs_in_v, rs_out_v;
  logic [SBW-1:0] rs_in_sb, rs_out_sb;
  logic [31:0]   rs_vnf;
  logic [6:0]    rs_cnt;
  logic          rs_busy;
  assign rs_busy = (rs_cnt != 7'd0);
  haar_rsqrt #(.SBW(SBW)) u_rsqrt (
    .clk(clk), .rst(rst),
    .in_valid(rs_in_v), .in_nf(nf7[31:0]), .in_sb(rs_in_sb),
    .out_valid(rs_out_v), .out_vnf(rs_vnf), .out_sb(rs_out_sb));

  logic adj8;
  assign rs_in_v  = c7_v && c7_pass;
  assign rs_in_sb = {c7_sc, c7_dx[10:0] - 11'd23, c7_dy[10:0] - 11'd23, c7_g, adj8};
  assign adj8     = prev_pass;
  assign push_v     = rs_out_v;
  assign push_vnf   = rs_vnf;
  assign {push_scale, push_x, push_y, push_g, push_adj} = rs_out_sb;
  assign rsv_dec_rej = c7_v && !c7_pass;

  // ------------------------------------------------------------------ sequential datapath
  always_ff @(posedge clk) begin
    if (rst) begin
      for (int k = 1; k <= 9; k++) tv[k] <= 1'b0;
      rsv <= '0;
      rs_cnt <= 7'd0;
      g_done <= 16'd0;
      c7_v <= 1'b0;
      pdl_row <= 5'd0;
      st_positions <= 32'd0;
      st_varpass <= 32'd0;
      prev_pass <= 1'b0;
      rowacc <= 18'd0;
    end else begin
      if (state == S_IDLE && start) begin
        st_positions <= 32'd0;
        st_varpass <= 32'd0;
      end
      // pixel-delay row pointer: reset at each scale, advance per pixel row
      if (state == S_LOAD3) pdl_row <= 5'd0;
      else if (state == S_PIX && issue_p && dx == sw - 12'd1)
        pdl_row <= (pdl_row == 5'd21) ? 5'd0 : pdl_row + 5'd1;
      // reservations
      rsv <= rsv + (rsv_inc ? 1 : 0) - (rsv_dec_rej ? 1 : 0) - (push_v ? 1 : 0);
      rs_cnt <= rs_cnt + (rs_in_v ? 7'd1 : 7'd0) - (rs_out_v ? 7'd1 : 7'd0);
      // stage 1
      tv[1]     <= issue_p || issue_z;
      tz[1]     <= issue_z;
      tfirst[1] <= zfirst;
      tlast[1]  <= issue_last;
      tdx[1]    <= dx;
      tdy[1]    <= dy;
      tg[1]     <= (state == S_ZROW) ? g0 : grow;
      taddr[1]  <= addr0;
      tcand[1]  <= issue_p && cand0;
      tsc[1]    <= sidx[5:0];
      tc1y[1]   <= c1y;
      trowb[1]  <= rowb;
      tpdl[1]   <= pdl_raddr;
      // stage 1 -> 2 (x coefficient arrives in stage 1)
      cfq <= cf_rdata;
      tix0 <= ix0_c;
      tix1 <= ix1_c;
      tc1x[2] <= cfq[20:12];
      for (int k = 2; k <= 9; k++) begin
        tv[k] <= tv[k-1];
        tz[k] <= tz[k-1];
        tfirst[k] <= tfirst[k-1];
        tlast[k] <= tlast[k-1];
        tdx[k] <= tdx[k-1];
        tdy[k] <= tdy[k-1];
        tg[k] <= tg[k-1];
        taddr[k] <= taddr[k-1];
        tcand[k] <= tcand[k-1];
        tsc[k] <= tsc[k-1];
        tc1y[k] <= tc1y[k-1];
        trowb[k] <= trowb[k-1];
      end
      for (int k = 3; k <= 9; k++) tc1x[k] <= tc1x[k-1];
      for (int k = 2; k <= 6; k++) tpdl[k] <= tpdl[k-1];
      // line-memory read data (read issued at stage-1 issue time, valid in stage 1)
      pold[2]  <= (tdy[1] >= 12'd22) ? pdl_rd : 8'd0;     // rows < 22: nothing leaves the 22-row column sum
      csold[2] <= (tdy[1] != 12'd0) ? csq_rd : 34'd0;      // first row of a scale: empty column sums
      pq[3]    <= {8'd0, pold[2]} * {8'd0, pold[2]};
      lbii[2]  <= lbii_rd;
      for (int k = 3; k <= 6; k++) begin
        pold[k] <= pold[k-1];
        if (k > 3) pq[k] <= pq[k-1];
        csold[k] <= csold[k-1];
        lbii[k] <= lbii[k-1];
      end
      // FB data registered first (deep EBR output mux), then the multiplies:
      // stage 2: row A pixels arrive    stage 3: row B pixels arrive, h0 from row A
      // stage 4: h1 from row B          stage 5: vertical interpolation -> pixel (stage 6)
      fa0 <= fb_data_a; fa1 <= fb_data_b;                    // end of stage 2
      fb0 <= fb_data_a; fb1 <= fb_data_b;                    // end of stage 3 (row B)
      h0_s4 <= (16'd256 - {7'd0, tc1x[3]}) * {8'd0, fa0} + {7'd0, tc1x[3]} * {8'd0, fa1};
      h0_s5 <= h0_s4;
      h1_s5 <= (16'd256 - {7'd0, tc1x[4]}) * {8'd0, fb0} + {7'd0, tc1x[4]} * {8'd0, fb1};
      pix_s5 <= vint[23:16];
      // stage 5 state update
      if (tv[6] && !tz[6]) rowacc <= rowacc_n;
      if (tv[6] && tlast[6]) g_done <= tg[6] + 16'd1;
      // stage 6: column sums of the token
      cs6 <= cso5[12:0];     // column sums of rows dy-22..dy-1 (before update)
      cq6 <= cso5[33:13];
      // horizontal box (stage 6 -> 7)
      if (tv[7] && !tz[7]) begin
        hs <= hs_n;
        hq <= hq_n;
        hsr_s[0] <= cs6;
        hsr_q[0] <= cq6;
        for (int k = 1; k < 22; k++) begin
          hsr_s[k] <= tfirst[7] ? 13'd0 : hsr_s[k-1];
          hsr_q[k] <= tfirst[7] ? 21'd0 : hsr_q[k-1];
        end
      end
      // stage 7: nf and the variance gate
      nf7 <= 35'd484 * {10'd0, hq} - {18'd0, hs} * {18'd0, hs};   // box ending at column dx-1
      c7_v <= tv[7] && !tz[7] && tcand[7];
      c7_dx <= tdx[7];
      c7_dy <= tdy[7];
      c7_g  <= tg[7] - 16'd24;      // window top = integral row (dy+1) - 24
      c7_sc <= tsc[7];
      // stage 8: (combinational into rsqrt) adjacency flag
      if (c7_v) begin
        prev_pass <= c7_pass;
        st_positions <= st_positions + 32'd1;
        if (c7_pass) st_varpass <= st_varpass + 32'd1;
      end
      if (tv[7] && !tz[7] && tfirst[7]) prev_pass <= 1'b0;
    end
  end
  assign c7_pass = (nf7 > {3'd0, cfg_nf_thr});

`ifndef SYNTHESIS
  always @(posedge clk) begin
    if (!rst && push_v && ({1'b0, q_count} >= QLIM)) $error("haar_producer: queue overflow");
  end
`endif
endmodule
