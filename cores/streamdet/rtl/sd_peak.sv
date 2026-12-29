// sd_peak -- per-cell argmax + 3x3 local-maximum detection (docs/contract.md §3).
//
// Input : head cells (NCH x int16, channel c at s_data[16c +: 16]) in raster order on a
//         cfg_wg x cfg_hg grid (both >= 2). NCH = 12 (logits, w, h) or 14 (+ centre offset dx, dy
//         in ch12/13, v2.2).
// Output: one record per detection in raster order (m_eof=0), then one end-of-frame record
//         (m_eof=1) after the last detection of the frame.
//
// Box fields (contract §3): w/h = clamp(ch10/11, 0, WH_MAX) (WH_MAX = 1023 for packet v1, 511 for v2);
// m_dx/m_dy = offset code clamp(ch12/13, -4, 3) + 4 (NCH = 14), the cell-centre code 4 for NCH = 12.
//
// Storage: a 2-row cell memory (simple dual port, 2*2^clog2(MAX_WG) x 46 bit {dx,dy,cls,score,w,h},
// address {row parity, col}) + a 3x3 window of scores in registers. The depth is rounded up to
// a power of two so that the concatenated address stays in range for any MAX_WG (stretch 5:
// MAX_WG = 40 at MAX_W = 320; with depth 2*MAX_WG the odd-row half {1, col} overflowed,
// docs/bug_log.md). For power-of-two MAX_WG (all earlier tops) the memory is unchanged.
// When cell (R,C) arrives the window is shifted by one column {R-2[C], R-1[C], new} and the
// cell (R-1, C-1) is decided; at the end of a row one more (empty) column is shifted in to
// decide (R-1, Wg-1). After the last cell of the frame a virtual row R = Hg (no input, all
// cells absent) is walked through the same datapath, which decides the last grid row --
// the frame end itself flushes the last row, the unit never waits for the next frame.
//
// Sequencer per cell: IN -> RD0 -> RD1 -> SH -> EV [-> SHE -> EV] -> (next)  (~5-7 clocks per
// cell; the head stream delivers one cell per 64*F clocks, so this is far from critical).
//
// Property relied on by sd_ovl_progress (video overlay, docs/overlay.md): after the last cell of
// head row R (s_eol) is accepted, the next clock with s_ready = 1 comes after every detection of
// grid rows <= R-1 has been decided and loaded into the m_* register (the end-of-row evaluation
// of row R-1 runs before S_IN); after the last head row the unit runs the virtual row and loads
// the end-of-frame record before it is ready again.
`default_nettype none
module sd_peak #(
    parameter int MAX_WG = 16,
    parameter int NCH    = 12,       // head channels: 12, or 14 with the centre-offset channels (v2.2)
    parameter int WH_MAX = 1023      // w/h clamp: 1023 (packet v1, 10-bit fields) or 511 (v2, 9-bit fields)
) (
    input  wire          clk,
    input  wire          rst_n,
    input  wire [7:0]    cfg_wg,
    input  wire [7:0]    cfg_hg,
    input  wire [15:0]   cfg_thresh,
    input  wire          s_valid,
    output wire          s_ready,
    input  wire [16*NCH-1:0] s_data,
    input  wire          s_sof,
    input  wire          s_eol,
    output reg           m_valid,
    input  wire          m_ready,
    output reg           m_eof,
    output reg  [5:0]    m_y,
    output reg  [5:0]    m_x,
    output reg  [3:0]    m_cls,
    output reg  [15:0]   m_score,
    output reg  [9:0]    m_w,
    output reg  [9:0]    m_h,
    output reg  [2:0]    m_dx,       // centre offset codes (centre = 8*cell + code), 4 = cell centre
    output reg  [2:0]    m_dy
);
    localparam int CW = (MAX_WG > 1) ? $clog2(MAX_WG) : 1;
    localparam int MD = 2 << CW;     // {row parity, CW-bit col}: power of two >= 2*MAX_WG

    localparam logic [2:0] S_IN = 3'd0, S_RD0 = 3'd1, S_RD1 = 3'd2, S_SH = 3'd3,
                           S_EV = 3'd4, S_SHE = 3'd5, S_EOF = 3'd6, S_EVP = 3'd7;

    reg [2:0] state;
    reg [7:0] R;                 // row of the arriving cell (Hg = virtual flush row)
    reg [7:0] C;
    reg       end_ev;            // current EV is the end-of-row evaluation

    // ------------------------------------------------------------ argmax / box of input
    // Pipelined over the sequencer states (the cell record n_cell is first used in S_SH):
    //   S_IN  accept : in_r <= s_data
    //   S_RD0        : tournament level 1+2 from in_r -> 3 candidates {0..3}, {4..7}, {8,9} (+ w/h clamp)
    //   S_RD1        : level 3+4 -> n_cell
    // Each pairwise compare keeps the left (lower-index) candidate unless the right one is
    // strictly greater, and every left subtree holds only lower indices than its right
    // subtree, so ties resolve to the smallest class index (contract §3) as in the serial loop.
    // (The original single-cycle 9-deep serial compare chain limited Fmax to ~15-19 MHz,
    // docs/bug_log_system.md #1.)
    reg  [16*NCH-1:0] in_r;
    reg  [3:0]  c_cls0, c_cls1, c_cls2;
    reg  signed [15:0] c_sc0, c_sc1, c_sc2;
    reg  [9:0]  a_w, a_h;
    reg  [5:0]  a_o;                 // {dx, dy} offset codes

    localparam logic [14:0] WHM = 15'(WH_MAX);
    // offset code: clamp(v, -4, 3) + 4 (for -4 <= v <= 3 this is v[2:0] + 4 mod 8)
    function automatic [2:0] ocode(input [15:0] v);
        if ($signed(v) < -16'sd4)     ocode = 3'd0;
        else if ($signed(v) > 16'sd3) ocode = 3'd7;
        else                          ocode = v[2:0] + 3'd4;
    endfunction
    wire [2:0] o_dx, o_dy;
    if (NCH >= 14) begin : g_ofs
        assign o_dx = ocode(in_r[207:192]);
        assign o_dy = ocode(in_r[223:208]);
    end else begin : g_noofs
        assign o_dx = 3'd4;
        assign o_dy = 3'd4;
    end

    function automatic [19:0] pick(input [19:0] l, input [19:0] r);   // {cls, score}
        pick = ($signed(r[15:0]) > $signed(l[15:0])) ? r : l;
    endfunction
    wire [19:0] l1_01 = pick({4'd0, in_r[ 15:  0]}, {4'd1, in_r[ 31: 16]});
    wire [19:0] l1_23 = pick({4'd2, in_r[ 47: 32]}, {4'd3, in_r[ 63: 48]});
    wire [19:0] l1_45 = pick({4'd4, in_r[ 79: 64]}, {4'd5, in_r[ 95: 80]});
    wire [19:0] l1_67 = pick({4'd6, in_r[111: 96]}, {4'd7, in_r[127:112]});
    wire [19:0] l1_89 = pick({4'd8, in_r[143:128]}, {4'd9, in_r[159:144]});
    wire [19:0] l2_03 = pick(l1_01, l1_23);
    wire [19:0] l2_47 = pick(l1_45, l1_67);
    wire [19:0] l3_07 = pick({c_cls0, c_sc0}, {c_cls1, c_sc1});
    wire [19:0] l4_09 = pick(l3_07, {c_cls2, c_sc2});
    // ------------------------------------------------------------ 2-row cell memory
    reg [45:0] mem [0:MD-1];
    reg [45:0] q;
    reg        rd_en, wr_en;
    reg [CW:0] rd_addr;
    reg [45:0] n_cell;           // {dx, dy, cls, score, w, h} of the arriving cell
    wire [CW:0] wr_addr = {R[0], CW'(C)};
    always @(posedge clk) begin
        if (wr_en) mem[wr_addr] <= n_cell;
    end
    always @(posedge clk) begin
        if (rd_en) q <= mem[rd_addr];
    end

    // ------------------------------------------------------------ 3x3 window
    // score registers s_<row><col>, row t = R-2, m = R-1, b = R; col 0 = left, 2 = right
    reg signed [15:0] st0, st1, st2, sm0, sm1, sm2, sb0, sb1, sb2;
    reg               cv0, cv1, cv2;       // column valid (inside the grid)
    reg [29:0]        mid1, mid2;          // {dx, dy, cls, w, h} of the middle row, cols 1 and 2
    reg signed [15:0] top_q;               // R-2[C] captured in RD1
    // v2.3 (timing): the quasi-static grid size is registered (as THRESH below and the frame-size limits of the
    // conv / pool layers): head cells arrive many clocks after a size write, which only happens while idle
    reg  [7:0] wgm1, hg;
    always @(posedge clk) begin
        wgm1 <= cfg_wg - 8'd1;
        hg   <= cfg_hg;
    end
    wire rv_t = (R >= 8'd2);
    wire rv_m = (R >= 8'd1);
    wire rv_b = (R < hg);
    wire last_c = (C == wgm1);

    // THRESH is registered locally and the detection decision is registered in S_EVP before
    // S_EV uses it (timing: CSR -> compare -> output-register enable was the critical path,
    // docs/bug_log_system.md #3). The window registers do not change between S_EVP and S_EV.
    reg  signed [15:0] thr;
    reg                is_det_r;
    always @(posedge clk) thr <= $signed(cfg_thresh);
    wire signed [15:0] sc  = sm1;
    // earlier neighbours must be strictly smaller, later ones smaller or equal
    wire e_t0 = !(rv_t && cv0) || (st0 < sc);
    wire e_t1 = !(rv_t && cv1) || (st1 < sc);
    wire e_t2 = !(rv_t && cv2) || (st2 < sc);
    wire e_m0 = !cv0 || (sm0 < sc);
    wire l_m2 = !cv2 || (sm2 <= sc);
    wire l_b0 = !(rv_b && cv0) || (sb0 <= sc);
    wire l_b1 = !(rv_b && cv1) || (sb1 <= sc);
    wire l_b2 = !(rv_b && cv2) || (sb2 <= sc);
    wire is_det = cv1 && (sc > thr) && e_t0 && e_t1 && e_t2 && e_m0 && l_m2 && l_b0 && l_b1 && l_b2;

    wire slot_free = !m_valid || m_ready;
    assign s_ready = (state == S_IN);
    wire accept = s_valid && s_ready;

    always @* begin
        rd_en   = 1'b0;
        rd_addr = {R[0], CW'(C)};               // RD0: R-2 row (same parity as R)
        wr_en   = 1'b0;
        case (state)
            S_RD0: rd_en = 1'b1;
            S_RD1: begin rd_en = 1'b1; rd_addr = {~R[0], CW'(C)}; end  // R-1 row
            S_SH:  wr_en = rv_b;                // real rows only
            default: ;
        endcase
    end

    // next grid position after the current one has been processed
    wire       r_virt  = (R == hg);           // virtual flush row
    wire [7:0] adv_C   = last_c ? 8'd0 : C + 8'd1;
    wire [7:0] adv_R   = last_c ? (r_virt ? 8'd0 : R + 8'd1) : R;
    wire [2:0] adv_state = last_c ? (r_virt ? S_EOF : ((R + 8'd1 == hg) ? S_RD0 : S_IN))
                                  : (r_virt ? S_RD0 : S_IN);

    always @(posedge clk) begin
        if (!rst_n) begin
            state <= S_IN;
            R <= '0; C <= '0; end_ev <= 1'b0;
            m_valid <= 1'b0; m_eof <= 1'b0;
            m_y <= '0; m_x <= '0; m_cls <= '0; m_score <= '0; m_w <= '0; m_h <= '0;
            m_dx <= 3'd4; m_dy <= 3'd4;
            cv0 <= 1'b0; cv1 <= 1'b0; cv2 <= 1'b0;
            n_cell <= '0;
        end else begin
            if (m_valid && m_ready) m_valid <= 1'b0;
            case (state)
                S_IN: if (accept) begin
                    in_r  <= s_data;
                    state <= S_RD0;
                end
                S_RD0: begin
                    {c_cls0, c_sc0} <= l2_03;
                    {c_cls1, c_sc1} <= l2_47;
                    {c_cls2, c_sc2} <= l1_89;
                    a_w <= in_r[175] ? 10'd0 : ((in_r[174:160] > WHM) ? WHM[9:0] : in_r[169:160]);
                    a_h <= in_r[191] ? 10'd0 : ((in_r[190:176] > WHM) ? WHM[9:0] : in_r[185:176]);
                    a_o <= {o_dx, o_dy};
                    state <= S_RD1;
                end
                S_RD1: begin
                    top_q  <= $signed(q[35:20]);
                    n_cell <= {a_o, l4_09, a_w, a_h};
                    state  <= S_SH;
                end
                S_SH: begin
                    if (C == 8'd0) begin
                        cv0 <= 1'b0; cv1 <= 1'b0;
                    end else begin
                        st0 <= st1; sm0 <= sm1; sb0 <= sb1; cv0 <= cv1;
                        st1 <= st2; sm1 <= sm2; sb1 <= sb2; cv1 <= cv2; mid1 <= mid2;
                    end
                    st2  <= top_q;
                    sm2  <= $signed(q[35:20]);
                    mid2 <= {q[45:36], q[19:0]};
                    sb2  <= $signed(n_cell[35:20]);
                    cv2  <= 1'b1;
                    end_ev <= 1'b0;
                    if (rv_m && C != 8'd0) state <= S_EVP;
                    else begin C <= adv_C; R <= adv_R; state <= adv_state; end
                end
                S_SHE: begin                    // shift in the empty column right of the row
                    st0 <= st1; sm0 <= sm1; sb0 <= sb1; cv0 <= cv1;
                    st1 <= st2; sm1 <= sm2; sb1 <= sb2; cv1 <= cv2; mid1 <= mid2;
                    cv2 <= 1'b0;
                    end_ev <= 1'b1;
                    state  <= S_EVP;
                end
                S_EVP: begin
                    is_det_r <= is_det;
                    state    <= S_EV;
                end
                S_EV: if (!is_det_r || slot_free) begin
                    if (is_det_r) begin
                        m_valid <= 1'b1;
                        m_eof   <= 1'b0;
                        m_y     <= 6'(R - 8'd1);
                        m_x     <= end_ev ? 6'(C) : 6'(C - 8'd1);
                        m_cls   <= mid1[23:20];
                        m_score <= sm1;
                        m_w     <= mid1[19:10];
                        m_h     <= mid1[9:0];
                        m_dx    <= mid1[29:27];
                        m_dy    <= mid1[26:24];
                    end
                    if (!end_ev && last_c) state <= S_SHE;
                    else begin C <= adv_C; R <= adv_R; state <= adv_state; end
                end
                S_EOF: if (slot_free) begin
                    m_valid <= 1'b1;
                    m_eof   <= 1'b1;
                    state   <= S_IN;
                end
            endcase
        end
    end

`ifndef SYNTHESIS
    always @(posedge clk) begin
        if (rst_n && accept) begin
            if (s_sof != (R == 0 && C == 0)) $error("sd_peak: sof mismatch at %0d,%0d", R, C);
            if (s_eol != last_c)              $error("sd_peak: eol mismatch at %0d,%0d", R, C);
        end
    end
`endif
endmodule
`default_nettype wire
