// h264_deblock.sv -- in-loop deblocking filter (H.264 8.7) on the reconstruction stream.
//
// Input : reconstruction MBs from h264_mb_core in MB raster order (32-bit words:
//         64 Y, 16 Cb, 16 Cr; 4 samples/word, lowest x in [7:0]) + per-MB metadata
//         {dbk, qP (0 for I_PCM), mbx, mby, w_mbs, h_mbs}.
// Output: the decoder output picture (deblocked when dbk=1) in the same MB format and
//         order, one MB row later (an MB is final only after the MB below it is filtered).
//
// Window: registers holding the current MB plus the 4 already-filtered columns to its left
// and the 4 rows above it (luma 20x20, chroma 10x12 per component).
// "Rotating window": during vertical-edge filtering the window rows rotate by one position
// per cycle, during horizontal-edge filtering the columns rotate, so every line is read at
// a FIXED position and written back at a FIXED position (no position decoders/muxes).
// A line goes select -> filter (3 register stages) -> write back; by the write cycle the
// line has rotated four places, so the write targets the position it moves into.
// Order (8.7): luma vertical edges left->right (each over all rows), luma horizontal edges
// top->bottom, then Cb/Cr the same. All MBs are intra: bS = 4 on MB edges, 3 inside;
// qPav = (qPp + qPq + 1) >> 1, chroma with QPc of each MB; filterOffsetA/B = 0.
// The window is then written to a 2-bank MB-row buffer (top rows of the MB above, left
// columns of the MB to the left, the current MB) and the MB above, now final, is emitted.
module h264_deblock #(
    parameter int MAX_W = 2048
) (
    input  logic        clk,
    input  logic        rst_n,
    input  logic [31:0] s_tdata,
    input  logic        s_tvalid,
    output logic        s_tready,
    input  logic        s_tlast,
    input  logic        s_tuser,
    input  logic [71:0] s_tmeta,     // {inter, mvx, mvy, nz16, dbk, qP, mbx, mby, w_mbs, h_mbs}
    output logic [31:0] m_tdata,
    output logic        m_tvalid,
    input  logic        m_tready,
    output logic        m_tlast,
    output logic        m_tuser,
    input  logic        out_en,       // 0: output words are discarded (applied at MB boundaries)
    output logic        m_tpop,       // a word leaves (accepted, or discarded with out_en = 0): reference store
    output logic        busy
);
    `include "h264_deblock_tables.svh"

    localparam logic [2:0] E_LOAD = 3'd0, E_TOP = 3'd1, E_FILT = 3'd2, E_WB = 3'd3, E_OUT = 3'd4, E_FLUSH = 3'd5;
    localparam int YAW = $clog2(2*16*(MAX_W/4));
    localparam int CAW = $clog2(2*2*8*(MAX_W/8));
    logic [2:0] st;

    // ---------------------------------------------------------------- MB metadata
    logic       dbk;
    logic [5:0] qp_c, qp_left, qp_top;
    logic [7:0] mbx, mby, w_mbs, h_mbs;
    logic [5:0] qp_row [0:MAX_W/16-1];
    // P pictures (Stretch 6): inter flag, mv (quarter samples), 4x4 nonzero map of the current MB,
    // the left MB (right column) and the top MB (bottom row, line buffer)
    logic        in_c, in_l, in_t;
    logic signed [7:0] mvx_c, mvy_c, mvx_l, mvy_l, mvx_t, mvy_t;
    logic [15:0] nz_c;
    logic [3:0]  nz_l, nz_t;          // left: blocks 3,7,11,15 ; top: blocks 12..15
    logic [20:0] mv_row [0:MAX_W/16-1];

    // ---------------------------------------------------------------- window registers
    // luma wy[row][col*8 +: 8], 20x20: rows 0..3 = MB above (its rows 12..15), cols 0..3 =
    // MB to the left (its cols 12..15). chroma wc{b,r}[row], 10x12: rows 0..1 above, cols 0..3 left.
    logic [159:0] wy  [0:19];
    logic [95:0]  wcb [0:9];
    logic [95:0]  wcr [0:9];
    logic [31:0]  lsy [0:15];         // left columns for the next MB (luma)
    logic [31:0]  lsc [0:15];         // chroma: [comp*8 + row]

    // ---------------------------------------------------------------- row buffer (2 banks)
    logic [31:0] rby [0:2*16*(MAX_W/4)-1];
    logic [31:0] rbc [0:2*2*8*(MAX_W/8)-1];
    logic        rby_we, rbc_we;
    logic [YAW-1:0] rby_wa, rby_ra;
    logic [CAW-1:0] rbc_wa, rbc_ra;
    logic [31:0] rb_wd, rby_q, rbc_q;
    always_ff @(posedge clk) begin
        if (rby_we) rby[rby_wa] <= rb_wd;
        if (rbc_we) rbc[rbc_wa] <= rb_wd;
        rby_q <= rby[rby_ra];
        rbc_q <= rbc[rbc_ra];
    end
    // luma address {bank, row[3:0], xw}, chroma {bank, comp, row[2:0], cxw}
    function automatic [YAW-1:0] ya(input logic b, input logic [3:0] r, input logic [8:0] xw);
        begin
            ya = {b, r, xw[$clog2(MAX_W/4)-1:0]};
        end
    endfunction
    function automatic [CAW-1:0] ca(input logic b, input logic c, input logic [2:0] r, input logic [7:0] xw);
        begin
            ca = {b, c, r, xw[$clog2(MAX_W/8)-1:0]};
        end
    endfunction

    // ---------------------------------------------------------------- counters
    logic [7:0] cnt;
    logic       ldrot;         // E_LOAD: rotation bubble after a completed row
    logic [2:0] ph;            // 0 luma V, 1 luma H, 2 Cb V, 3 Cr V, 4 Cb H, 5 Cr H
    logic [6:0] fc;            // cycle inside the phase (luma 0..79, chroma 0..23)
    logic [3:0] wrow;          // E_WB row counter
    logic [2:0] wslot;         // E_WB slot within a row
    logic [1:0] wsec;          // E_WB section: 0 top, 1 luma, 2 Cb, 3 Cr

    // ---------------------------------------------------------------- filter issue
    logic       lumaph, hph;   // phase is luma / horizontal
    assign lumaph = (ph == 3'd0) || (ph == 3'd1);
    assign hph    = (ph == 3'd1) || (ph == 3'd4) || (ph == 3'd5);
    logic       f_comp;
    assign f_comp = (ph == 3'd3) || (ph == 3'd5);
    logic [1:0] l_e;
    always_comb l_e = lumaph ? fc[5:4] : {1'b0, fc[3]};
    logic       iss;           // a line is issued this cycle
    assign iss = (st == E_FILT) && (lumaph ? (fc < 7'd64) : (fc < 7'd16));
    // mvs differ by >= 4 quarter samples across the left / top MB edge: the mvs are constant for
    // the whole MB (loaded in E_LOAD / E_TOP, >= 25 cycles before E_FILT), so registered (timing)
    logic mvd_l, mvd_t;
    always_ff @(posedge clk) begin
        logic signed [8:0] lx, ly, tx, ty;
        lx = 9'(mvx_c) - 9'(mvx_l); ly = 9'(mvy_c) - 9'(mvy_l);
        tx = 9'(mvx_c) - 9'(mvx_t); ty = 9'(mvy_c) - 9'(mvy_t);
        mvd_l <= lx >= 9'sd4 || lx <= -9'sd4 || ly >= 9'sd4 || ly <= -9'sd4;
        mvd_t <= tx >= 9'sd4 || tx <= -9'sd4 || ty >= 9'sd4 || ty <= -9'sd4;
    end
    logic [2:0] l_bs;
    always_comb begin
        logic [1:0] le, seg;
        logic       mbe, ip, nzq, nzp;
        le  = lumaph ? l_e : {l_e[0], 1'b0};
        seg = lumaph ? fc[3:2] : fc[2:1];
        mbe = (le == 2'd0);
        ip  = mbe ? (hph ? !in_t : !in_l) : !in_c;
        nzq = '0; nzp = '0;
        for (int k = 0; k < 16; k++)
            if ((hph ? {le, seg} : {seg, le}) == 4'(k)) nzq = nz_c[k];
        if (mbe) begin
            for (int k = 0; k < 4; k++) if (seg == 2'(k)) nzp = hph ? nz_t[k] : nz_l[k];
        end else
            for (int k = 0; k < 16; k++)
                if ((hph ? {le - 2'd1, seg} : {seg, le - 2'd1}) == 4'(k)) nzp = nz_c[k];
        if (!in_c || ip)  l_bs = mbe ? 3'd4 : 3'd3;
        else if (nzq || nzp) l_bs = 3'd2;
        else if (mbe && (hph ? mvd_t : mvd_l)) l_bs = 3'd1;
        else l_bs = 3'd0;
    end
    logic l_skip;              // MB edge without neighbour, filter off or bS 0: not filtered
    assign l_skip = !dbk || (l_e == 2'd0 && (hph ? (mby == 8'd0) : (mbx == 8'd0))) || (l_bs == 3'd0);
    // boundary strength of the line (8.7.2.1): intra (I pictures, I_PCM) 4 on MB edges / 3 inside;
    // P: 2 if either 4x4 luma block has a nonzero level, 1 if the mvs differ by >= 4 quarter
    // samples (only across MB edges: one mv per MB), else 0.  Chroma lines use the luma edge
    // 0 / 8 and the luma block of the line (golden pframe.bs_p).

    // ---------------------------------------------------------------- stage 1: fixed-position line select
    logic [31:0] sel_p, sel_q;     // p0 / q0 at [7:0]
    always_comb begin
        logic [95:0] cr;
        cr = f_comp ? wcr[2] : wcb[2];
        sel_p = '0; sel_q = '0;
        case (ph)
            3'd0: for (int e = 0; e < 4; e++) if (l_e == 2'(e)) begin       // row 4, cols 4e..4e+7
                sel_p = {wy[4][(4*e+0)*8 +: 8], wy[4][(4*e+1)*8 +: 8], wy[4][(4*e+2)*8 +: 8], wy[4][(4*e+3)*8 +: 8]};
                sel_q = {wy[4][(4*e+7)*8 +: 8], wy[4][(4*e+6)*8 +: 8], wy[4][(4*e+5)*8 +: 8], wy[4][(4*e+4)*8 +: 8]};
            end
            3'd1: for (int e = 0; e < 4; e++) if (l_e == 2'(e)) begin       // col 4, rows 4e..4e+7
                sel_p = {wy[4*e+0][4*8 +: 8], wy[4*e+1][4*8 +: 8], wy[4*e+2][4*8 +: 8], wy[4*e+3][4*8 +: 8]};
                sel_q = {wy[4*e+7][4*8 +: 8], wy[4*e+6][4*8 +: 8], wy[4*e+5][4*8 +: 8], wy[4*e+4][4*8 +: 8]};
            end
            3'd2, 3'd3: for (int e = 0; e < 2; e++) if (l_e[0] == 1'(e)) begin   // row 2, p1 at col 4e+2
                sel_p = {16'd0, cr[(4*e+2)*8 +: 8], cr[(4*e+3)*8 +: 8]};
                sel_q = {16'd0, cr[(4*e+5)*8 +: 8], cr[(4*e+4)*8 +: 8]};
            end
            default: for (int e = 0; e < 2; e++) if (l_e[0] == 1'(e)) begin      // col 4, p1 at row 4e
                if (f_comp) begin
                    sel_p = {16'd0, wcr[4*e+0][4*8 +: 8], wcr[4*e+1][4*8 +: 8]};
                    sel_q = {16'd0, wcr[4*e+3][4*8 +: 8], wcr[4*e+2][4*8 +: 8]};
                end else begin
                    sel_p = {16'd0, wcb[4*e+0][4*8 +: 8], wcb[4*e+1][4*8 +: 8]};
                    sel_q = {16'd0, wcb[4*e+3][4*8 +: 8], wcb[4*e+2][4*8 +: 8]};
                end
            end
        endcase
    end

    // qP average and table lookups
    logic [5:0] qpc_c, qpc_l, qpc_t;
    h264_chroma_qp u_c0 (.qp(qp_c), .qpc(qpc_c));
    h264_chroma_qp u_c1 (.qp(qp_left), .qpc(qpc_l));
    h264_chroma_qp u_c2 (.qp(qp_top), .qpc(qpc_t));
    logic [5:0] qav;
    always_comb begin
        /* verilator lint_off UNUSEDSIGNAL */
        logic [6:0] s;           // bit 0 dropped by the >>1
        /* verilator lint_on UNUSEDSIGNAL */
        logic [5:0] qn, qc;
        qc = lumaph ? qp_c : qpc_c;
        if (l_e != 2'd0) qn = qc;
        else if (hph) qn = lumaph ? qp_top : qpc_t;
        else          qn = lumaph ? qp_left : qpc_l;
        s = 7'(qn) + 7'(qc) + 7'd1;
        qav = s[6:1];
    end

    logic        s1_v;
    logic [2:0]  s1_ph;
    logic [1:0]  s1_e;
    logic [31:0] s1_p, s1_q;
    logic [2:0]  s1_bs;
    logic [7:0]  s1_alpha;
    logic [4:0]  s1_beta, s1_tc0;
    always_ff @(posedge clk) begin
        /* verilator lint_off UNUSEDSIGNAL */
        logic [14:0] t;          // tC0 for bS 3 / 2 / 1 at [14:10] / [9:5] / [4:0]
        /* verilator lint_on UNUSEDSIGNAL */
        s1_v <= rst_n && iss && !l_skip;
        s1_ph <= ph; s1_e <= l_e;
        s1_p <= sel_p; s1_q <= sel_q;
        s1_bs <= l_bs;
        s1_alpha <= dbk_alpha(qav);
        s1_beta  <= dbk_beta(qav);
        t = dbk_tc0(qav);
        case (l_bs)
            3'd3:    s1_tc0 <= t[14:10];
            3'd2:    s1_tc0 <= t[9:5];
            3'd1:    s1_tc0 <= t[4:0];
            default: s1_tc0 <= 5'd0;
        endcase
    end

    // ---------------------------------------------------------------- stage 2: filter
    logic [31:0] f_p, f_q;
    // pipelined filter: its register is stage 2, its combinational output feeds the write-back
    h264_dbk_filter_p u_f (.clk(clk), .p(s1_p), .q(s1_q), .bs(s1_bs), .chroma(s1_ph >= 3'd2), .alpha(s1_alpha),
                           .beta(s1_beta), .tc0(s1_tc0), .po(f_p), .qo(f_q));
    logic        s2_v;
    logic [2:0]  s2_ph;
    logic [1:0]  s2_e;
    logic [31:0] s2_p, s2_q;
    // filter (2 internal stages) then outputs registered: the write-back happens 4 cycles after
    // the issue, when the line has rotated 4 places (luma row/col 15, chroma row 5 / col 7)
    logic        f_v, g_v;
    logic [2:0]  f_ph, g_ph;
    logic [1:0]  f_e, g_e;
    always_ff @(posedge clk) begin
        f_v <= rst_n && s1_v;
        f_ph <= s1_ph; f_e <= s1_e;
        g_v <= rst_n && f_v;
        g_ph <= f_ph; g_e <= f_e;
        s2_v <= rst_n && g_v;
        s2_ph <= g_ph; s2_e <= g_e;
        s2_p <= f_p; s2_q <= f_q;
    end

    // ---------------------------------------------------------------- rotation controls
    logic rot_yr, rot_yc, rot_cbr, rot_crr, rot_cbc, rot_crc;
    assign rot_yr  = (st == E_LOAD && ldrot && cnt <= 8'd64) || (st == E_FILT && ph == 3'd0) ||
                     (st == E_WB && wsec == 2'd1 && wslot == 3'd4);
    assign rot_yc  = (st == E_FILT && ph == 3'd1);
    assign rot_cbr = (st == E_LOAD && ldrot && cnt > 8'd64 && cnt <= 8'd80) || (st == E_FILT && ph == 3'd2) ||
                     (st == E_WB && wsec == 2'd2 && wslot == 3'd2);
    assign rot_crr = (st == E_LOAD && ldrot && cnt > 8'd80) || (st == E_FILT && ph == 3'd3) ||
                     (st == E_WB && wsec == 2'd3 && wslot == 3'd2);
    assign rot_cbc = (st == E_FILT && ph == 3'd4);
    assign rot_crc = (st == E_FILT && ph == 3'd5);

    // ---------------------------------------------------------------- RB reads / writes
    logic       rd_v;
    logic [4:0] rd_i;
    logic       out_bank;
    logic [7:0] out_mb;
    logic       oissue;
    logic [6:0] oword;
    logic       wb_en, wb_isc;
    logic [31:0] wb_d;
    logic [YAW-1:0] wb_ya;
    logic [CAW-1:0] wb_ca;
    always_comb begin
        logic bc, bu;
        logic [95:0] cr;
        bc = mby[0]; bu = ~mby[0];
        cr = (wsec == 2'd3) ? wcr[2] : wcb[2];
        wb_en = 1'b0; wb_isc = 1'b0; wb_d = '0; wb_ya = '0; wb_ca = '0;
        case (wsec)
            2'd0: begin   // top rows: cnt 0..15 luma (row 12+cnt[3:2], word cnt[1:0]), 16..23 chroma
                wb_en = (mby != 8'd0) && dbk && (cnt < 8'd24);
                if (cnt < 8'd16) begin
                    for (int i = 0; i < 4; i++)
                        for (int w = 0; w < 4; w++)
                            if (cnt[3:2] == 2'(i) && cnt[1:0] == 2'(w)) wb_d = wy[i][(4 + 4*w)*8 +: 32];
                    wb_ya = ya(bu, 4'd12 + {2'd0, cnt[3:2]}, 9'({mbx, 2'b00}) + 9'(cnt[1:0]));
                end else begin
                    wb_isc = 1'b1;
                    for (int i = 0; i < 2; i++)
                        for (int w = 0; w < 2; w++)
                            if (cnt[1] == 1'(i) && cnt[0] == 1'(w))
                                wb_d = cnt[2] ? wcr[i][(4 + 4*w)*8 +: 32] : wcb[i][(4 + 4*w)*8 +: 32];
                    wb_ca = ca(bu, cnt[2], {2'b11, cnt[1]}, 8'({mbx, 1'b0}) + 8'(cnt[0]));
                end
            end
            2'd1: begin   // luma rows at the fixed position 4: slots 0..3 current words, 4 left word
                if (wslot == 3'd4) begin
                    wb_en = (mbx != 8'd0); wb_d = wy[4][31:0];
                    wb_ya = ya(bc, wrow, 9'({mbx, 2'b00}) - 9'd1);
                end else begin
                    wb_en = 1'b1;
                    for (int w = 0; w < 4; w++) if (wslot[1:0] == 2'(w)) wb_d = wy[4][(4 + 4*w)*8 +: 32];
                    wb_ya = ya(bc, wrow, 9'({mbx, 2'b00}) + 9'(wslot[1:0]));
                end
            end
            default: begin  // chroma rows at the fixed position 2: slots 0..1 current, 2 left
                wb_isc = 1'b1;
                if (wslot == 3'd2) begin
                    wb_en = (mbx != 8'd0); wb_d = cr[31:0];
                    wb_ca = ca(bc, wsec[0], wrow[2:0], 8'({mbx, 1'b0}) - 8'd1);
                end else begin
                    wb_en = 1'b1; wb_d = wslot[0] ? cr[8*8 +: 32] : cr[4*8 +: 32];
                    wb_ca = ca(bc, wsec[0], wrow[2:0], 8'({mbx, 1'b0}) + 8'(wslot[0]));
                end
            end
        endcase
    end
    always_comb begin
        rby_we = (st == E_WB) && wb_en && !wb_isc;
        rbc_we = (st == E_WB) && wb_en && wb_isc;
        rby_wa = wb_ya; rbc_wa = wb_ca; rb_wd = wb_d;
        rby_ra = '0; rbc_ra = '0;
        if (st == E_TOP) begin
            rby_ra = ya(~mby[0], 4'd12 + {2'd0, cnt[3:2]}, 9'({mbx, 2'b00}) + 9'(cnt[1:0]));
            rbc_ra = ca(~mby[0], cnt[2], {2'b11, cnt[1]}, 8'({mbx, 1'b0}) + 8'(cnt[0]));
        end
        if (st == E_OUT || st == E_FLUSH) begin
            rby_ra = ya(out_bank, oword[5:2], 9'({out_mb, 2'b00}) + 9'(oword[1:0]));
            rbc_ra = ca(out_bank, oword[4], oword[3:1], 8'({out_mb, 1'b0}) + 8'(oword[0]));
        end
    end

    // ---------------------------------------------------------------- main FSM
    assign s_tready = (st == E_LOAD) && !ldrot;
    logic in_hs;
    assign in_hs = s_tvalid && s_tready;
    logic out_done_mb;
    assign out_done_mb = oissue && (oword == 7'd95);
    logic [33:0] of0, of1;
    logic [1:0]  ofn;
    logic        opop, ien_q, oinfl;
    logic [2:0]  occ;
    logic        wb_last;      // last cycle of E_WB
    assign wb_last = (st == E_WB) && (wsec == 2'd3) && (wslot == 3'd2) && (wrow == 4'd7);
    logic        wb_last_d;
    always_ff @(posedge clk) wb_last_d <= rst_n && wb_last;

    always_ff @(posedge clk) begin
        if (!rst_n) begin
            st <= E_LOAD; cnt <= '0; ldrot <= 1'b0; ph <= '0; fc <= '0; wrow <= '0; wslot <= '0; wsec <= '0;
            dbk <= 1'b0; qp_c <= '0; mbx <= '0; mby <= '0; w_mbs <= '0; h_mbs <= '0;
            qp_left <= '0; qp_top <= '0; rd_v <= 1'b0; rd_i <= '0;
            out_bank <= 1'b0; out_mb <= '0;
        end else begin
            rd_v <= 1'b0;
            case (st)
                E_LOAD: begin
                    if (ldrot) ldrot <= 1'b0;
                    if (in_hs) begin
                        if (cnt == 8'd0) {in_c, mvx_c, mvy_c, nz_c, dbk, qp_c, mbx, mby, w_mbs, h_mbs} <= s_tmeta;
                        // rotate after every row except the last one of each ring
                        if ((cnt < 8'd64 && cnt[1:0] == 2'd3 && cnt != 8'd63) ||
                            (cnt >= 8'd64 && cnt[0] && cnt != 8'd79 && cnt != 8'd95))
                            ldrot <= 1'b1;
                        if (cnt == 8'd95) begin cnt <= '0; st <= E_TOP; end
                        else cnt <= cnt + 8'd1;
                    end
                end
                E_TOP: begin
                    rd_v <= (cnt < 8'd24); rd_i <= cnt[4:0];
                    if (cnt == 8'd0) begin
                        qp_top <= qp_row[mbx[6:0]];
                        {in_t, mvx_t, mvy_t, nz_t} <= mv_row[mbx[6:0]];
                    end
                    cnt <= cnt + 8'd1;
                    if (cnt == 8'd25) begin cnt <= '0; ph <= '0; fc <= '0; st <= E_FILT; end
                end
                E_FILT: begin
                    if ((lumaph && fc == 7'd79) || (!lumaph && fc == 7'd23)) begin
                        fc <= '0;
                        if (ph == 3'd5) begin
                            cnt <= '0; wsec <= '0; wrow <= '0; wslot <= '0; st <= E_WB;
                        end else ph <= ph + 3'd1;
                    end else fc <= fc + 7'd1;
                end
                E_WB: begin
                    case (wsec)
                        2'd0: begin
                            cnt <= cnt + 8'd1;
                            if (cnt == 8'd23) begin cnt <= '0; wsec <= 2'd1; wrow <= '0; wslot <= '0; end
                        end
                        2'd1: begin
                            if (wslot == 3'd4) begin
                                wslot <= '0;
                                if (wrow == 4'd15) begin wrow <= '0; wsec <= 2'd2; end
                                else wrow <= wrow + 4'd1;
                            end else wslot <= wslot + 3'd1;
                        end
                        default: begin
                            if (wslot == 3'd2) begin
                                wslot <= '0;
                                if (wrow == 4'd7) begin
                                    wrow <= '0;
                                    if (wsec == 2'd3) begin
                                        wsec <= '0;
                                        qp_left <= qp_c;
                                        in_l <= in_c; mvx_l <= mvx_c; mvy_l <= mvy_c;
                                        nz_l <= {nz_c[15], nz_c[11], nz_c[7], nz_c[3]};
                                        if (mby != 8'd0) begin
                                            out_bank <= ~mby[0]; out_mb <= mbx; st <= E_OUT;
                                        end else if (mbx == w_mbs - 8'd1 && mby == h_mbs - 8'd1) begin
                                            out_bank <= mby[0]; out_mb <= '0; st <= E_FLUSH;
                                        end else st <= E_LOAD;
                                    end else wsec <= 2'd3;
                                end else wrow <= wrow + 4'd1;
                            end else wslot <= wslot + 3'd1;
                        end
                    endcase
                end
                E_OUT: if (out_done_mb) begin
                    if (mbx == w_mbs - 8'd1 && mby == h_mbs - 8'd1) begin
                        out_bank <= mby[0]; out_mb <= '0; st <= E_FLUSH;
                    end else st <= E_LOAD;
                end
                E_FLUSH: if (out_done_mb) begin
                    if (out_mb == w_mbs - 8'd1) st <= E_LOAD;
                    else out_mb <= out_mb + 8'd1;
                end
                default: st <= E_LOAD;
            endcase
        end
    end
    always_ff @(posedge clk)
        if (wb_last) begin
            qp_row[mbx[6:0]] <= qp_c;
            mv_row[mbx[6:0]] <= {in_c, mvx_c, mvy_c, nz_c[15:12]};
        end

    // ---------------------------------------------------------------- window updates
    // (later assignments in this block override earlier ones for the same bits)
    always_ff @(posedge clk) begin
        // ---- rotations
        if (rot_yr) begin                       // rows 4..19 rotate up (row at 4 -> 19)
            for (int k = 4; k < 19; k++) wy[k] <= wy[k + 1];
            wy[19] <= wy[4];
        end
        if (rot_yc) begin                       // cols 4..19 rotate left, all rows
            for (int r = 0; r < 20; r++) wy[r][159:32] <= {wy[r][39:32], wy[r][159:40]};
        end
        if (rot_cbr) begin for (int k = 2; k < 9; k++) wcb[k] <= wcb[k + 1]; wcb[9] <= wcb[2]; end
        if (rot_crr) begin for (int k = 2; k < 9; k++) wcr[k] <= wcr[k + 1]; wcr[9] <= wcr[2]; end
        if (rot_cbc) for (int r = 0; r < 10; r++) wcb[r][95:32] <= {wcb[r][39:32], wcb[r][95:40]};
        if (rot_crc) for (int r = 0; r < 10; r++) wcr[r][95:32] <= {wcr[r][39:32], wcr[r][95:40]};
        // ---- load the current MB: luma rows enter at row 19, chroma rows at row 9
        if (in_hs) begin
            if (cnt < 8'd64) begin
                for (int w = 0; w < 4; w++) if (cnt[1:0] == 2'(w)) wy[19][(4 + 4*w)*8 +: 32] <= s_tdata;
            end else if (cnt < 8'd80) begin
                if (cnt[0]) wcb[9][8*8 +: 32] <= s_tdata; else wcb[9][4*8 +: 32] <= s_tdata;
            end else begin
                if (cnt[0]) wcr[9][8*8 +: 32] <= s_tdata; else wcr[9][4*8 +: 32] <= s_tdata;
            end
        end
        // ---- E_TOP: left columns from the saved registers, top rows from the row buffer
        if (st == E_TOP && cnt == 8'd0) begin
            for (int r = 0; r < 4; r++) wy[r][31:0] <= 32'd0;     // corners: never part of an edge
            for (int r = 0; r < 2; r++) begin wcb[r][31:0] <= 32'd0; wcr[r][31:0] <= 32'd0; end
            for (int r = 0; r < 16; r++) wy[4 + r][31:0] <= lsy[r];
            for (int r = 0; r < 8; r++) begin
                wcb[2 + r][31:0] <= lsc[r];
                wcr[2 + r][31:0] <= lsc[8 + r];
            end
        end
        if (rd_v) begin
            if (!rd_i[4]) begin
                for (int i = 0; i < 4; i++)
                    for (int w = 0; w < 4; w++)
                        if (rd_i[3:2] == 2'(i) && rd_i[1:0] == 2'(w)) wy[i][(4 + 4*w)*8 +: 32] <= rby_q;
            end else begin
                for (int i = 0; i < 2; i++)
                    for (int w = 0; w < 2; w++)
                        if (rd_i[1] == 1'(i) && rd_i[0] == 1'(w)) begin
                            if (rd_i[2]) wcr[i][(4 + 4*w)*8 +: 32] <= rbc_q;
                            else         wcb[i][(4 + 4*w)*8 +: 32] <= rbc_q;
                        end
            end
        end
        // ---- stage 3: write back the filtered line where it has rotated to
        if (s2_v) begin
            case (s2_ph)
                3'd0: for (int e = 0; e < 4; e++) if (s2_e == 2'(e))       // row 16 -> 15
                    wy[15][(4*e)*8 +: 64] <= {s2_q[31:24], s2_q[23:16], s2_q[15:8], s2_q[7:0],
                                               s2_p[7:0], s2_p[15:8], s2_p[23:16], s2_p[31:24]};
                3'd1: for (int e = 0; e < 4; e++) if (s2_e == 2'(e)) begin  // col 16 -> 15
                    wy[4*e + 0][15*8 +: 8] <= s2_p[31:24];
                    wy[4*e + 1][15*8 +: 8] <= s2_p[23:16];
                    wy[4*e + 2][15*8 +: 8] <= s2_p[15:8];
                    wy[4*e + 3][15*8 +: 8] <= s2_p[7:0];
                    wy[4*e + 4][15*8 +: 8] <= s2_q[7:0];
                    wy[4*e + 5][15*8 +: 8] <= s2_q[15:8];
                    wy[4*e + 6][15*8 +: 8] <= s2_q[23:16];
                    wy[4*e + 7][15*8 +: 8] <= s2_q[31:24];
                end
                3'd2: for (int e = 0; e < 2; e++) if (s2_e[0] == 1'(e))    // row 6 -> 5
                    wcb[5][(4*e + 2)*8 +: 32] <= {s2_q[15:8], s2_q[7:0], s2_p[7:0], s2_p[15:8]};
                3'd3: for (int e = 0; e < 2; e++) if (s2_e[0] == 1'(e))
                    wcr[5][(4*e + 2)*8 +: 32] <= {s2_q[15:8], s2_q[7:0], s2_p[7:0], s2_p[15:8]};
                3'd4: for (int e = 0; e < 2; e++) if (s2_e[0] == 1'(e)) begin  // col 8 -> 7
                    wcb[4*e + 0][7*8 +: 8] <= s2_p[15:8];
                    wcb[4*e + 1][7*8 +: 8] <= s2_p[7:0];
                    wcb[4*e + 2][7*8 +: 8] <= s2_q[7:0];
                    wcb[4*e + 3][7*8 +: 8] <= s2_q[15:8];
                end
                default: for (int e = 0; e < 2; e++) if (s2_e[0] == 1'(e)) begin
                    wcr[4*e + 0][7*8 +: 8] <= s2_p[15:8];
                    wcr[4*e + 1][7*8 +: 8] <= s2_p[7:0];
                    wcr[4*e + 2][7*8 +: 8] <= s2_q[7:0];
                    wcr[4*e + 3][7*8 +: 8] <= s2_q[15:8];
                end
            endcase
        end
        // ---- end of write-back (one cycle after the last Cr rotation, so every ring is aligned):
        //      the current MB's right columns become the next MB's left columns
        if (wb_last_d) begin
            for (int r = 0; r < 16; r++) lsy[r] <= wy[4 + r][16*8 +: 32];
            for (int r = 0; r < 8; r++) begin
                lsc[r]     <= wcb[2 + r][8*8 +: 32];
                lsc[8 + r] <= wcr[2 + r][8*8 +: 32];
            end
        end
    end

    // ---------------------------------------------------------------- output reader (E_OUT / E_FLUSH)
    logic [1:0] otag;          // {tuser, tlast} of the in-flight word
    logic       o_isc;
    assign opop = (ofn != 2'd0) && (m_tready || !ien_q);
    assign occ  = 3'(ofn) + 3'(oinfl) - 3'(opop);
    assign oissue = (st == E_OUT || st == E_FLUSH) && (occ < 3'd2);
    always_ff @(posedge clk) begin
        if (!rst_n) begin
            ofn <= '0; of0 <= '0; of1 <= '0; oinfl <= 1'b0; otag <= '0; o_isc <= 1'b0; oword <= '0; ien_q <= 1'b1;
        end else begin
            logic [33:0] nw;
            nw = {otag, o_isc ? rbc_q : rby_q};
            case ({opop, oinfl})
                2'b10: of0 <= of1;
                2'b01: if (ofn == 2'd0) of0 <= nw; else of1 <= nw;
                2'b11: if (ofn == 2'd1) of0 <= nw; else begin of0 <= of1; of1 <= nw; end
                default: ;
            endcase
            ofn <= 2'(occ);
            oinfl <= oissue;
            if (oissue) begin
                otag  <= {(oword == 7'd0) && (out_mb == 8'd0) && ((st == E_OUT) ? (mby == 8'd1) : (mby == 8'd0)),
                          oword == 7'd95};
                o_isc <= (oword >= 7'd64);
                oword <= (oword == 7'd95) ? 7'd0 : oword + 7'd1;
            end
            if (ofn == 2'd0 && !oinfl && oword == 7'd0) ien_q <= out_en;   // only between MBs
        end
    end
    assign m_tvalid = (ofn != 2'd0) && ien_q;
    assign m_tpop   = opop;
    assign m_tdata  = of0[31:0];
    assign m_tlast  = of0[32];
    assign m_tuser  = of0[33];
    assign busy = (st != E_LOAD) || (cnt != 8'd0) || (ofn != 2'd0) || oinfl;

    logic unused;
    assign unused = ^{s_tlast, s_tuser};
endmodule
