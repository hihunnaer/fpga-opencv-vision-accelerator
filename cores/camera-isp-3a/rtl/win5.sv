// win5 -- 5x5 sliding window generator with reflect-101 borders
// (docs/spec.md section 2 "Window generators" and section 5).
//
// Interface
//   * A pixel is consumed on a clock edge with ce && in_valid. Frame start is
//     implicit: the first pixel consumed while idle is (0,0).
//   * width/height (2..MAXW) must be stable from the first pixel of a frame
//     until busy drops.
//   * A window is emitted on a clock edge with ce && out_valid.
//   * Tap (dy,dx), dy,dx in -2..2, is out_win[((dy+2)*5 + (dx+2))*DW +: DW],
//     reflect-101 (== np.pad(mode='reflect'), also for 2-pixel frames where
//     the reflection repeats).
//
// Latency
//   * Window k (raster index of its centre) is produced by the "step" that
//     consumes input pixel k + 2W + 2. After the last input pixel the module
//     performs the remaining 2W + 2 steps by itself, one per ce cycle.
//   * Pipeline: step at ce-edge E0 -> column pushed at the next ce-edge E1 ->
//     out_* registers loaded at the following ce-edge E2. out_valid is high
//     from E2 until the next ce-edge, i.e. 2 ce-cycles after the step.
//     ce=0 freezes everything (counters, memories, pipeline registers).
//   * busy = a frame is in progress (first pixel consumed, last drain step not
//     yet done) or any internal pipeline register still holds a valid item
//     (including out_valid). When busy==0 the module holds nothing.
//
// Micro-architecture
//   Steps run over (xs, ys) with ys = 0..H+2. Steps with ys < H consume an
//   input pixel; steps with ys >= H are drain steps (no input). Step (xs,ys)
//   reads the 4 line buffers at column xs (rows ys-1..ys-4), forms the
//   vertical 5-pixel column for centre row ys-2 (vertical reflect-101 = a
//   3:1/2:1 mux per tap) and pushes it into a 5-deep column shift register.
//   Steps with raster index >= 2W+2 also emit the window whose centre is the
//   next output coordinate (ox, oy); the horizontal reflect-101 is again a
//   3:1/2:1 mux per tap column over the shift register. Columns pushed for
//   positions outside the frame (the first 2 steps of a row belong to the
//   previous row's right border, the last 2 drain steps are virtual) are
//   never selected by the reflect muxes.
//   Generic selection rule (both directions): with centre c and frame size N,
//   tap d is taken from source position c + 2 - reflect(c + d, N), where
//   position 0 is the newest row/column; this is always in 0..4.
//
// Memories: 4 line buffers MAXW x (DW+SBW), each one write port + one
// synchronous read port (simple dual port -> 2 x DP16KD each on ECP5 for
// 2048 x 13). Read and write addresses of the same cycle always differ
// (consecutive steps have different columns, W >= 2).
module win5 #(
  parameter DW   = 12,
  parameter SBW  = 1,
  parameter MAXW = 2048
) (
  input  logic              clk,
  input  logic              rst,
  input  logic              ce,
  input  logic [11:0]       width,
  input  logic [11:0]       height,
  input  logic              in_valid,
  input  logic [DW-1:0]     in_data,
  input  logic [SBW-1:0]    in_sb,
  output logic              out_valid,
  output logic [25*DW-1:0]  out_win,
  output logic [SBW-1:0]    out_sb,
  output logic [10:0]       out_x,
  output logic [10:0]       out_y,
  output logic              out_sof,
  output logic              out_eol,
  output logic              out_eof,
  output logic              busy
);
  localparam integer AW = $clog2(MAXW);
  localparam integer LW = DW + SBW;

  // ------------------------------------------------------------------
  // Stage 0: step / output-coordinate counters
  // ------------------------------------------------------------------
  logic        run;            // frame in progress
  logic [11:0] xs, ys;         // step position (ys = 0..H+2)
  logic [10:0] ox, oy;         // centre of the next emitted window

  logic step_req, step, in_rows, x_last, f_last, emit0;
  logic o_sof, o_eol, o_eof, o_r2;
  logic v_t0, v_t1, v_b2, v_b1, h_is2, w_is2;

  always_comb begin
    in_rows  = (ys < height);
    // idle: wait for a pixel; running: input rows need a pixel, drain doesn't
    step_req = (run && !in_rows) ? 1'b1 : in_valid;
    step     = ce && step_req;
    x_last   = ((xs + 12'd1) == width);
    f_last   = (ys == (height + 12'd2)) && (xs == 12'd1);
    emit0    = (ys >= 12'd3) || ((ys == 12'd2) && (xs >= 12'd2));
    // output-coordinate flags (centre of the window emitted by this step)
    o_sof    = (ox == 11'd0) && (oy == 11'd0);
    o_eol    = (({1'b0, ox} + 12'd1) == width);
    o_eof    = o_eol && (({1'b0, oy} + 12'd1) == height);
    o_r2     = (({1'b0, ox} + 12'd2) == width);
    // vertical reflect flags for the column pushed by this step (row ys-2)
    v_t0     = (ys == 12'd2);                // centre row 0
    v_t1     = (ys == 12'd3);                // centre row 1
    v_b2     = (ys == height);               // centre row H-2
    v_b1     = (ys == (height + 12'd1));     // centre row H-1
    h_is2    = (height == 12'd2);
    w_is2    = (width == 12'd2);
  end

  always_ff @(posedge clk) begin
    if (rst) begin
      run <= 1'b0;
      xs  <= 12'd0;
      ys  <= 12'd0;
      ox  <= 11'd0;
      oy  <= 11'd0;
    end else if (step) begin
      if (f_last) begin
        run <= 1'b0;
        xs  <= 12'd0;
        ys  <= 12'd0;
      end else begin
        run <= 1'b1;
        if (x_last) begin
          xs <= 12'd0;
          ys <= ys + 12'd1;
        end else begin
          xs <= xs + 12'd1;
        end
      end
      if (emit0) begin
        if (o_eof) begin
          ox <= 11'd0;
          oy <= 11'd0;
        end else if (o_eol) begin
          ox <= 11'd0;
          oy <= oy + 11'd1;
        end else begin
          ox <= ox + 11'd1;
        end
      end
    end
  end

  // ------------------------------------------------------------------
  // Line buffers (simple dual port, registered read)
  // ------------------------------------------------------------------
  logic [LW-1:0] lb0 [0:MAXW-1];
  logic [LW-1:0] lb1 [0:MAXW-1];
  logic [LW-1:0] lb2 [0:MAXW-1];
  logic [LW-1:0] lb3 [0:MAXW-1];
  logic [LW-1:0] rd0, rd1, rd2;        // rows ys-1 .. ys-3 of column xs
  // Row ys-4: its sideband bits are never needed (only the centre row's
  // sideband is used), but lb3 keeps the uniform DW+SBW width of the cascade.
  /* verilator lint_off UNUSEDSIGNAL */
  logic [LW-1:0] rd3;
  /* verilator lint_on UNUSEDSIGNAL */

  logic [AW-1:0] raddr;
  assign raddr = xs[AW-1:0];

  always_ff @(posedge clk) if (step) rd0 <= lb0[raddr];
  always_ff @(posedge clk) if (step) rd1 <= lb1[raddr];
  always_ff @(posedge clk) if (step) rd2 <= lb2[raddr];
  always_ff @(posedge clk) if (step) rd3 <= lb3[raddr];

  // ------------------------------------------------------------------
  // Stage 1 registers (loaded by the step)
  // ------------------------------------------------------------------
  logic          s1_valid;
  logic [AW-1:0] s1_addr;
  logic [LW-1:0] s1_pix;
  logic          s1_emit, s1_sof, s1_eol, s1_eof;
  logic [10:0]   s1_x, s1_y;
  logic          s1_vt0, s1_vt1, s1_vb2, s1_vb1, s1_h2;
  logic          s1_hl0, s1_hl1, s1_hr2, s1_hr1, s1_w2;

  always_ff @(posedge clk) begin
    if (rst) s1_valid <= 1'b0;
    else if (ce) s1_valid <= step_req;
  end

  always_ff @(posedge clk) begin
    if (step) begin
      s1_addr <= raddr;
      s1_pix  <= {in_sb, in_data};
      s1_emit <= emit0;
      s1_sof  <= o_sof;
      s1_eol  <= o_eol;
      s1_eof  <= o_eof;
      s1_x    <= ox;
      s1_y    <= oy;
      s1_vt0  <= v_t0;
      s1_vt1  <= v_t1;
      s1_vb2  <= v_b2;
      s1_vb1  <= v_b1;
      s1_h2   <= h_is2;
      s1_hl0  <= (ox == 11'd0);
      s1_hl1  <= (ox == 11'd1);
      s1_hr2  <= o_r2;
      s1_hr1  <= o_eol;
      s1_w2   <= w_is2;
    end
  end

  wire push = ce && s1_valid;

  // line-buffer cascade: lb0 <- new row, lbk <- lb(k-1)
  always_ff @(posedge clk) if (push) lb0[s1_addr] <= s1_pix;
  always_ff @(posedge clk) if (push) lb1[s1_addr] <= rd0;
  always_ff @(posedge clk) if (push) lb2[s1_addr] <= rd1;
  always_ff @(posedge clk) if (push) lb3[s1_addr] <= rd2;

  // vertical reflect: sources S0 = row ys (new), S1..S4 = rows ys-1..ys-4
  logic [DW-1:0] vs0, vs1, vs2, vs3, vs4;
  logic [DW-1:0] vm2, vm1, vz0, vp1, vp2;
  logic [5*DW-1:0] vcol;
  assign vs0  = s1_pix[DW-1:0];
  assign vs1  = rd0[DW-1:0];
  assign vs2  = rd1[DW-1:0];
  assign vs3  = rd2[DW-1:0];
  assign vs4  = rd3[DW-1:0];
  assign vm2  = s1_vt0 ? (s1_h2 ? vs2 : vs0) : (s1_vt1 ? vs2 : vs4);
  assign vm1  = s1_vt0 ? vs1 : vs3;
  assign vz0  = vs2;
  assign vp1  = s1_vb1 ? vs3 : vs1;
  assign vp2  = s1_vb1 ? (s1_h2 ? vs2 : vs4) : (s1_vb2 ? vs2 : vs0);
  assign vcol = {vp2, vp1, vz0, vm1, vm2};   // [(dy+2)*DW +: DW]

  // ------------------------------------------------------------------
  // Stage 2: 5-column shift register (h0 = newest) + window metadata
  // ------------------------------------------------------------------
  logic [5*DW-1:0] h0, h1, h2, h3, h4;
  logic [SBW-1:0]  hsb0, hsb1, hsb2;
  logic            s2_valid;
  logic            s2_sof, s2_eol, s2_eof;
  logic [10:0]     s2_x, s2_y;
  logic            s2_hl0, s2_hl1, s2_hr2, s2_hr1, s2_w2;

  always_ff @(posedge clk) begin
    if (push) begin
      h0   <= vcol;
      h1   <= h0;
      h2   <= h1;
      h3   <= h2;
      h4   <= h3;
      hsb0 <= rd1[LW-1:DW];   // sideband of row ys-2 (centre row, never reflected)
      hsb1 <= hsb0;
      hsb2 <= hsb1;
      s2_sof <= s1_sof;
      s2_eol <= s1_eol;
      s2_eof <= s1_eof;
      s2_x   <= s1_x;
      s2_y   <= s1_y;
      s2_hl0 <= s1_hl0;
      s2_hl1 <= s1_hl1;
      s2_hr2 <= s1_hr2;
      s2_hr1 <= s1_hr1;
      s2_w2  <= s1_w2;
    end
  end

  always_ff @(posedge clk) begin
    if (rst) s2_valid <= 1'b0;
    else if (ce) s2_valid <= s1_valid && s1_emit;
  end

  // horizontal reflect: position k = column pushed k steps ago (centre = 2)
  logic [5*DW-1:0] cm2, cm1, cz0, cp1, cp2;
  logic [25*DW-1:0] win_c;
  always_comb begin
    cm2 = s2_hl0 ? (s2_w2 ? h2 : h0) : (s2_hl1 ? h2 : h4);
    cm1 = s2_hl0 ? h1 : h3;
    cz0 = h2;
    cp1 = s2_hr1 ? h3 : h1;
    cp2 = s2_hr1 ? (s2_w2 ? h2 : h4) : (s2_hr2 ? h2 : h0);
  end

  genvar gy;
  generate
    for (gy = 0; gy < 5; gy = gy + 1) begin : g_row
      assign win_c[(gy*5 + 0)*DW +: DW] = cm2[gy*DW +: DW];
      assign win_c[(gy*5 + 1)*DW +: DW] = cm1[gy*DW +: DW];
      assign win_c[(gy*5 + 2)*DW +: DW] = cz0[gy*DW +: DW];
      assign win_c[(gy*5 + 3)*DW +: DW] = cp1[gy*DW +: DW];
      assign win_c[(gy*5 + 4)*DW +: DW] = cp2[gy*DW +: DW];
    end
  endgenerate

  // ------------------------------------------------------------------
  // Output registers
  // ------------------------------------------------------------------
  always_ff @(posedge clk) begin
    if (rst) out_valid <= 1'b0;
    else if (ce) out_valid <= s2_valid;
  end

  always_ff @(posedge clk) begin
    if (ce && s2_valid) begin
      out_win <= win_c;
      out_sb  <= hsb2;
      out_x   <= s2_x;
      out_y   <= s2_y;
      out_sof <= s2_sof;
      out_eol <= s2_eol;
      out_eof <= s2_eof;
    end
  end

  assign busy = run || s1_valid || s2_valid || out_valid;

`ifndef SYNTHESIS
  // contract checks (frame_guard guarantees these)
  always_ff @(posedge clk) begin
    if (!rst && ce && run && !in_rows) assert (!in_valid);   // no input while draining
    if (!rst && ce && !run && in_valid) assert (width >= 12'd2 && height >= 12'd2 &&
                                                {20'd0, width} <= MAXW);
  end
`endif
endmodule
