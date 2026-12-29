// ccl_blob: single-pass streaming connected-component labelling (CCL) with per-component bounding
// boxes (CCL chain demo, stretch 5). Normative behaviour: docs/spec.md §9.
//
// Input  : 1-bit mask AXI4-Stream, AXI4-Stream video conventions: TDATA[0] = foreground (bits 7:1
//          ignored), TUSER[0] = SOF on the first pixel of a frame, TLAST = EOL on the last pixel of
//          each line, raster order.
// Output : per frame one packet of 64-bit records on m_axis (TUSER[0] on the first record of the
//          packet, TLAST on the last = the trailer):
//            box     : {1'b0, count[62:48] (15 bit, saturating), ymax[47:36], ymin[35:24],
//                       xmax[23:12], xmin[11:0]}
//            trailer : {1'b1, label_overflow[62], truncated[61], too_wide[60], too_tall[59], 11'b0,
//                       n_box[47:32], n_comp[31:16], n_labels[15:0]}
//          Box records are those components with count >= cfg_min_area, in increasing root label
//          order = raster order of each component's first (top-most, then left-most) pixel.
//          n_box = number of box records in the packet, n_comp = number of components (incl. those
//          below cfg_min_area), n_labels = provisional labels allocated in the frame.
//
// Connectivity: 8-connected. Algorithm: one pass, one label per foreground pixel from its causal
// neighbours (L, UL, U, UR; decision tree: U if labelled, else {L or UL} and UR, at most one merge per
// pixel), a line buffer of the previous row's labels (MAX_W entries), an equivalence table
// (parent pointer per label, the smaller label is kept as root, find follows parent pointers from a
// possibly stale line-buffer label), and the box / pixel count per root, merged on union. Labels are
// allocated sequentially from 1 at each SOF (nothing is cleared: entries are only read once written
// in the current frame / previous row).
//
// Frame framing: a frame starts at a SOF pixel and ends after the TLAST of line h-1, h = cfg_h
// latched at SOF (cfg_h = 0 -> MAX_H; cfg_h > MAX_H -> MAX_H and too_tall = 1: the frame is closed
// after MAX_H lines, the lines after it are outside any frame). Pixels outside a frame (before the
// first SOF, after the end of a frame) are accepted and ignored. A SOF arriving inside a frame closes
// that frame (truncated = 1; the SOF beat is held with TREADY = 0 until the packet is out, then opens
// the next frame); a frame with fewer than h lines is therefore emitted only at the next SOF. Pixels
// at column >= MAX_W are treated as background (too_wide = 1). Lines need not have equal length:
// an up neighbour (UL / U / UR, also UR of a line's last pixel) is used iff the previous line had
// that column (and it is < MAX_W).
//
// Label-table overflow: when a foreground pixel needs a new label and MAX_LABELS labels are already
// allocated, the pixel is treated as background (label 0, it connects nothing) and label_overflow
// is set in the trailer. The result is deterministic (golden/ccl_ref.py models it exactly).
//
// Throughput: multi-cycle per pixel, counted from acceptance to the next possible acceptance:
// background or new label 4 clk, join one component 7 clk, union of two 11 clk, + 3 clk per parent
// hop of each find (no path compression: a hop count is bounded only by the labels of the frame), +2
// clk at each EOL. End-of-frame emission: 3 clk per allocated label + 2 for the trailer (without
// output stalls), while TREADY is held low on the input. Meant to sit behind the dToF engine (hundreds of clk per
// pixel) or any source with enough blanking; TREADY back-pressure makes it lossless in any case.
// cfg_min_area / cfg_h are sampled at SOF acceptance.
module ccl_blob #(
  parameter int MAX_W      = 64,    // line-buffer length (columns >= MAX_W are background), <= 4096
  parameter int MAX_H      = 64,    // max lines per frame, <= 4096
  parameter int MAX_LABELS = 255    // provisional labels per frame (label table entries 1..MAX_LABELS), <= 65535
) (
  input  logic        clk,
  input  logic        rst,
  input  logic [15:0] cfg_h,
  input  logic [15:0] cfg_min_area,
  input  logic [7:0]  s_axis_tdata,
  input  logic        s_axis_tuser,
  input  logic        s_axis_tlast,
  input  logic        s_axis_tvalid,
  output logic        s_axis_tready,
  output logic [63:0] m_axis_tdata,
  output logic        m_axis_tuser,
  output logic        m_axis_tlast,
  output logic        m_axis_tvalid,
  input  logic        m_axis_tready
);
  localparam int XW = (MAX_W > 2) ? $clog2(MAX_W) : 1;      // column coordinate
  localparam int XC = XW + 1;                               // column counter (saturates at MAX_W)
  localparam int YW = (MAX_H > 2) ? $clog2(MAX_H) : 1;      // row coordinate
  localparam int YC = YW + 1;                               // row counter (0 .. MAX_H)
  localparam int LW = $clog2(MAX_LABELS + 1);               // label (0 = none)
  localparam int CW = $clog2(MAX_W * MAX_H + 1);            // pixel count of a component
  localparam int BW = 2 * XW + 2 * YW + CW;                 // box part {xmin, xmax, ymin, ymax, cnt}
  localparam int RW = LW + BW;                              // table record {parent, box}

  generate
    if (MAX_W < 2 || MAX_W > 4096 || MAX_H < 1 || MAX_H > 4096 || MAX_LABELS < 1 || MAX_LABELS > 65535)
    begin : g_bad_params
      ccl_blob_unsupported_parameter u_bad ();
    end
  endgenerate

  localparam logic [3:0] S_IDLE = 4'd0, S_UR = 4'd1, S_DEC = 4'd2, S_FIND = 4'd3, S_UPD = 4'd4,
                         S_UPD2 = 4'd5, S_WB = 4'd6, S_PF = 4'd7, S_PF2 = 4'd8, S_EM_RD = 4'd9,
                         S_EM_CHK = 4'd10, S_EM_TR = 4'd11, S_FB = 4'd12,
                         S_FW = 4'd13, S_EM_W = 4'd14;
  localparam logic [XC-1:0] MAXW_C = XC'(MAX_W);
  localparam logic [LW-1:0] MAXL_C = LW'(MAX_LABELS);

  logic [3:0] st;

  // ---------------------------------------------------------------- memories (1R sync + 1W each)
  logic [LW-1:0] lb [0:MAX_W-1];
  logic [XW-1:0] lb_raddr, lb_waddr;
  logic [LW-1:0] lb_q, lb_wdata;
  logic          lb_we;
  always_ff @(posedge clk) begin
    if (lb_we) lb[lb_waddr] <= lb_wdata;
    lb_q <= lb[lb_raddr];
  end

  logic [RW-1:0] tab [0:MAX_LABELS];
  logic [LW-1:0] tab_raddr, tab_waddr;
  logic [RW-1:0] tab_q, tab_wdata, tq;
  logic          tab_we;
  // tab_q (EBR data out) is registered again into tq; every table consumer uses tq (2-cycle read)
  always_ff @(posedge clk) begin
    if (tab_we) tab[tab_waddr] <= tab_wdata;
    tab_q <= tab[tab_raddr];
    tq    <= tab_q;      // second register stage: nothing but a FF sits on the EBR output (Fmax)
  end

  // ---------------------------------------------------------------- state
  logic          in_frame;
  logic [XC-1:0] x, pw;            // next column / width of the previous line (valid line-buffer entries)
  logic [YC-1:0] y, h_q;
  logic [CW:0]   mina_q;           // cfg_min_area, saturated to all ones (> any count) when >= 2^CW
  logic [LW-1:0] nl;               // labels allocated in this frame
  logic          f_ovf, f_trunc, f_wide, f_tall;
  logic          px_m, px_last;
  logic [XC-1:0] px_x;
  logic [YC-1:0] px_y;
  logic [LW-1:0] l_q, ul_q, u_q, ur_q;   // causal neighbour labels (L current row; UL/U/UR previous row)
  logic [LW-1:0] fcur, ra, rb, b_lab, lab;
  logic          fslot, has_b;
  logic [BW-1:0] rec_a, rec_b;
  logic [LW:0]   el;               // emission index 1 .. nl
  logic [LW-1:0] nbox, ncomp;      // <= nl <= MAX_LABELS
  logic          first_rec;

  logic [CW:0]   mina_sat;
  generate
    if (CW < 16) begin : g_mina_sat
      assign mina_sat = (cfg_min_area >= 16'(1 << CW)) ? '1 : {1'b0, cfg_min_area[CW-1:0]};
    end else begin : g_mina_wide
      assign mina_sat = (CW + 1)'(cfg_min_area);
    end
  endgenerate

  logic [YC-1:0] h_eff;
  assign h_eff = (cfg_h == 16'd0 || cfg_h > 16'(MAX_H)) ? YC'(MAX_H) : cfg_h[YC-1:0];

  // pixel geometry
  logic          px_wide, ur_ok;
  logic [XC-1:0] px_x1;
  logic [XW-1:0] cx;
  logic [YW-1:0] cy;
  assign px_wide = (px_x >= MAXW_C);
  assign px_x1   = px_x + XC'(1);
  assign ur_ok   = (px_x1 < pw);           // incl. a line's last pixel (previous line longer)
  assign cx      = px_x[XW-1:0];
  assign cy      = px_y[YW-1:0];

  // neighbour decision (S_DEC)
  logic [LW-1:0] ur, na, nb;
  assign ur = ur_ok ? lb_q : '0;
  assign na = (u_q != '0) ? u_q : ((l_q != '0) ? l_q : ul_q);
  assign nb = (u_q == '0) ? ur : '0;

  // table record fields
  logic [LW-1:0] t_par;
  logic [BW-1:0] t_box;
  assign t_par = tq[RW-1 -: LW];
  assign t_box = tq[BW-1:0];

  function automatic logic [BW-1:0] bmerge(input logic [BW-1:0] a, input logic [BW-1:0] b);
    logic [XW-1:0] axn, axx, bxn, bxx;
    logic [YW-1:0] ayn, ayx, byn, byx;
    logic [CW-1:0] ac, bc;
    {axn, axx, ayn, ayx, ac} = a;
    {bxn, bxx, byn, byx, bc} = b;
    bmerge = {(axn < bxn) ? axn : bxn, (axx > bxx) ? axx : bxx,
              (ayn < byn) ? ayn : byn, (ayx > byx) ? ayx : byx, ac + bc};
  endfunction

  logic [BW-1:0] pix_box;
  assign pix_box = {cx, cx, cy, cy, CW'(1)};

  logic [LW-1:0] lo, hi;
  logic [BW-1:0] rec_hi;
  assign lo     = (ra < rb) ? ra : rb;
  assign hi     = (ra < rb) ? rb : ra;
  assign rec_hi = (ra < rb) ? rec_b : rec_a;
  logic merge2;
  assign merge2 = has_b && (ra != rb);

  // emission
  logic [XW-1:0] e_xn, e_xx;
  logic [YW-1:0] e_yn, e_yx;
  logic [CW-1:0] e_c;
  assign {e_xn, e_xx, e_yn, e_yx, e_c} = t_box;
  logic e_root, e_qual, out_free;
  assign e_root   = (t_par == el[LW-1:0]);
  assign e_qual   = e_root && ({1'b0, e_c} >= mina_q);
  assign out_free = !m_axis_tvalid || m_axis_tready;
  logic [14:0] e_c15;
  generate
    if (CW > 15) begin : g_sat
      assign e_c15 = (e_c > CW'(32767)) ? 15'h7FFF : e_c[14:0];
    end else begin : g_nosat
      assign e_c15 = 15'(e_c);
    end
  endgenerate
  logic [63:0] box_word, trl_word;
  assign box_word = {1'b0, e_c15, 12'(e_yx), 12'(e_yn), 12'(e_xx), 12'(e_xn)};
  assign trl_word = {1'b1, f_ovf, f_trunc, f_wide, f_tall, 11'd0, 16'(nbox), 16'(ncomp), 16'(nl)};

  /* verilator lint_off UNUSEDSIGNAL */
  logic [6:0] unused_tdata;          // TDATA[7:1]: padding of the 1-bit mask byte, ignored
  /* verilator lint_on UNUSEDSIGNAL */
  assign unused_tdata = s_axis_tdata[7:1];

  logic early_sof, acc;
  assign early_sof     = s_axis_tvalid && s_axis_tuser && in_frame;
  assign s_axis_tready = (st == S_IDLE) && !(s_axis_tuser && in_frame);
  assign acc           = s_axis_tvalid && s_axis_tready;

  // ---------------------------------------------------------------- memory ports (combinational)
  always_comb begin
    lb_raddr  = '0;
    if (st == S_UR) lb_raddr = px_x1[XW-1:0];
    lb_we     = (st == S_WB) && !px_wide;
    lb_waddr  = cx;
    lb_wdata  = lab;

    tab_raddr = fcur;
    if (st == S_DEC)                                   tab_raddr = (na != '0) ? na : nb;
    else if (st == S_EM_RD || st == S_EM_W || st == S_EM_CHK) tab_raddr = el[LW-1:0];
    tab_we    = 1'b0;
    tab_waddr = ra;
    tab_wdata = {ra, bmerge(rec_a, pix_box)};
    if (st == S_DEC && px_m && !px_wide && na == '0 && nb == '0 && nl != MAXL_C) begin
      tab_we    = 1'b1;                                // new label nl + 1
      tab_waddr = nl + LW'(1);
      tab_wdata = {nl + LW'(1), pix_box};
    end else if (st == S_UPD) begin
      tab_we    = 1'b1;
      if (merge2) begin
        tab_waddr = lo;
        tab_wdata = {lo, bmerge(bmerge(rec_a, rec_b), pix_box)};
      end
    end else if (st == S_UPD2) begin
      tab_we    = 1'b1;                                // hi -> lo
      tab_waddr = hi;
      tab_wdata = {lo, rec_hi};
    end
  end

  // ---------------------------------------------------------------- control
  always_ff @(posedge clk) begin
    if (rst) begin
      st            <= S_IDLE;
      in_frame      <= 1'b0;
      x             <= '0;
      y             <= '0;
      pw            <= '0;
      h_q           <= YC'(MAX_H);
      mina_q        <= '0;
      nl            <= '0;
      f_ovf         <= 1'b0;
      f_trunc       <= 1'b0;
      f_wide        <= 1'b0;
      f_tall        <= 1'b0;
      px_m          <= 1'b0;
      px_last       <= 1'b0;
      px_x          <= '0;
      px_y          <= '0;
      l_q           <= '0;
      ul_q          <= '0;
      u_q           <= '0;
      ur_q          <= '0;
      fcur          <= '0;
      ra            <= '0;
      rb            <= '0;
      b_lab         <= '0;
      lab           <= '0;
      fslot         <= 1'b0;
      has_b         <= 1'b0;
      rec_a         <= '0;
      rec_b         <= '0;
      el            <= '0;
      nbox          <= '0;
      ncomp         <= '0;
      first_rec     <= 1'b0;
      m_axis_tvalid <= 1'b0;
      m_axis_tdata  <= '0;
      m_axis_tuser  <= 1'b0;
      m_axis_tlast  <= 1'b0;
    end else begin
      if (m_axis_tvalid && m_axis_tready) m_axis_tvalid <= 1'b0;
      case (st)
        S_IDLE: begin
          if (early_sof) begin                         // SOF inside a frame: close it (truncated)
            in_frame  <= 1'b0;
            f_trunc   <= 1'b1;
            el        <= (LW + 1)'(1);
            nbox      <= '0;
            ncomp     <= '0;
            first_rec <= 1'b1;
            st        <= S_EM_RD;
          end else if (acc) begin
            px_m    <= s_axis_tdata[0];
            px_last <= s_axis_tlast;
            if (s_axis_tuser) begin
              in_frame <= 1'b1;
              nl       <= '0;
              f_ovf    <= 1'b0;
              f_trunc  <= 1'b0;
              f_wide   <= 1'b0;
              f_tall   <= (cfg_h > 16'(MAX_H));
              pw       <= '0;
              h_q      <= h_eff;
              mina_q   <= mina_sat;
              l_q      <= '0;
              ul_q     <= '0;
              u_q      <= '0;
              px_x     <= '0;
              px_y     <= '0;
              st       <= S_UR;
            end else begin
              px_x <= x;
              px_y <= y;
              if (in_frame) st <= S_UR;
            end
          end
        end
        S_UR: st <= S_DEC;                             // line-buffer read of column x + 1 issued
        S_DEC: begin
          ur_q  <= ur;
          has_b <= (na != '0) && (nb != '0);
          b_lab <= nb;
          fslot <= 1'b0;
          fcur  <= (na != '0) ? na : nb;
          if (!px_m || px_wide) begin
            lab <= '0;
            if (px_wide) f_wide <= 1'b1;
            st  <= S_WB;
          end else if (na == '0 && nb == '0) begin
            if (nl == MAXL_C) begin                    // label table full: pixel dropped
              lab   <= '0;
              f_ovf <= 1'b1;
            end else begin
              lab <= nl + LW'(1);
              nl  <= nl + LW'(1);
            end
            st <= S_WB;
          end else begin
            st <= S_FW;
          end
        end
        S_FB: st <= S_FW;                              // read of tab[fcur] issued
        S_FW: st <= S_FIND;                            // tab_q valid, tq next cycle
        S_FIND: begin                                  // tq = tab[fcur]
          if (t_par == fcur) begin
            if (!fslot) begin
              ra    <= fcur;
              rec_a <= t_box;
              if (has_b) begin
                fslot <= 1'b1;
                fcur  <= b_lab;
                st    <= S_FB;
              end else begin
                st <= S_UPD;
              end
            end else begin
              rb    <= fcur;
              rec_b <= t_box;
              st    <= S_UPD;
            end
          end else begin
            fcur <= t_par;
            st   <= S_FB;
          end
        end
        S_UPD: begin
          lab <= merge2 ? lo : ra;
          st  <= merge2 ? S_UPD2 : S_WB;
        end
        S_UPD2: st <= S_WB;
        S_WB: begin
          l_q  <= lab;
          ul_q <= u_q;
          u_q  <= ur_q;
          if (px_last) begin
            x    <= '0;
            y    <= px_y + YC'(1);
            pw   <= px_wide ? MAXW_C : px_x1;
            l_q  <= '0;
            ul_q <= '0;
            if (px_y + YC'(1) == h_q) begin            // end of frame
              in_frame  <= 1'b0;
              el        <= (LW + 1)'(1);
              nbox      <= '0;
              ncomp     <= '0;
              first_rec <= 1'b1;
              st        <= S_EM_RD;
            end else begin
              st <= S_PF;
            end
          end else begin
            x  <= px_wide ? MAXW_C : px_x1;
            y  <= px_y;
            st <= S_IDLE;
          end
        end
        S_PF: st <= S_PF2;                             // line-buffer read of column 0 issued
        S_PF2: begin
          u_q <= (pw != '0) ? lb_q : '0;
          st  <= S_IDLE;
        end
        S_EM_RD: st <= (el > {1'b0, nl}) ? S_EM_TR : S_EM_W;
        S_EM_W:  st <= S_EM_CHK;
        S_EM_CHK: begin                                // tq = tab[el]
          if (!e_qual) begin
            if (e_root) ncomp <= ncomp + LW'(1);
            el <= el + (LW + 1)'(1);
            st <= S_EM_RD;
          end else if (out_free) begin
            m_axis_tvalid <= 1'b1;
            m_axis_tdata  <= box_word;
            m_axis_tuser  <= first_rec;
            m_axis_tlast  <= 1'b0;
            first_rec     <= 1'b0;
            nbox          <= nbox + LW'(1);
            ncomp         <= ncomp + LW'(1);
            el            <= el + (LW + 1)'(1);
            st            <= S_EM_RD;
          end
        end
        S_EM_TR: begin
          if (out_free) begin
            m_axis_tvalid <= 1'b1;
            m_axis_tdata  <= trl_word;
            m_axis_tuser  <= first_rec;
            m_axis_tlast  <= 1'b1;
            first_rec     <= 1'b0;
            st            <= S_IDLE;
          end
        end
        default: st <= S_IDLE;
      endcase
    end
  end

`ifdef FORMAL
`ifdef FV_REACH_UNION
  // formal/ccl_blob.sby task reach_union: this assertion is EXPECTED TO FAIL; its counterexample is the
  // witness (and its step the depth) at which a union of two components (S_UPD2) is reachable.
  always_ff @(posedge clk) begin
    if (!rst) assert (st != S_UPD2);
  end
`endif
`endif
endmodule
