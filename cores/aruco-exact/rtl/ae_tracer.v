// ae_tracer -- TRUCO / Suzuki border follower for one binary plane.
//
// Bit-exact port of golden/aexact/contours.py (_scan + _trace), i.e. OpenCV 5.1.0
// imgproc/src/contours_truco.cpp, single strip.  Works on the 2-bit pixel-state plane
// held by ae_fbuf (00 BG, 11 FG unvisited, 01 VR "visited outer-right", 10 VIS).
//
// Memory view: 6 banks, bank = (y mod 3)*2 + (word mod 2), word = x>>3 (8 px / 16 bit),
// bank address = (y/3)*(MAX_W/16) + (word>>1).  All 6 banks are read in parallel
// (2-cycle read latency: EBR + fabric output register in ae_fbuf), which gives the full
// 3x3 neighbourhood in one access.
//
// Timing structure (every RAM read lands in a register before any decision is made,
// addresses are generated from registers only):
// Scan  : 16-pixel window = 2 words of the current row (different parity banks).
//         S_REQ (address) -> S_W1 (RAM latency) -> S_WAIT (register window +
//         non-zero/valid mask) -> S_RUN.  S_RUN handles one run-boundary event per
//         clock and speculatively requests the next window, so skipping a background/
//         foreground run costs 3 clocks per 16 pixels (S_RUN, S_W1, S_WAIT).
// Trace : 4 clocks per Moore-neighbour step: T_ADDR (address), T_RAM (RAM latency),
//         T_NB (register 3x3 neighbourhood, centre state, centre word), T_DEC (decide
//         from registers).
//         The centre write goes through a 2-stage write pipeline and is committed at
//         the end of the next step's T_RAM, i.e. never on an edge where a read that is
//         used is sampled (no read/write collision).  The next step's read therefore
//         misses only that one write; non-zero bits never change, and the stale centre
//         word is corrected in T_DEC by merging the last written pixel (pw_*).
//         After a trace 2 gap clocks let the last write land before the scan re-reads.
// Points: one-point delay register so that the duplicated closing point is dropped
//         and p_last sits on the real last point.  p_ready low stalls T_DEC only
//         (no write / no state change while stalled).
`default_nettype none
module ae_tracer #(
    parameter integer MAX_W        = 320,  // multiple of 16
    parameter integer MAX_H        = 240,
    parameter integer MAX_CONTOURS = 4096, // 1..65535
    // derived, do not override
    parameter integer AW           = $clog2(((MAX_H + 2) / 3) * (MAX_W / 16))
) (
    input  wire            clk,
    input  wire            rst_n,
    input  wire [15:0]     cfg_w,        // 1..MAX_W, sampled at trace_start
    input  wire [15:0]     cfg_h,        // 1..MAX_H, sampled at trace_start
    input  wire            trace_start,  // pulse, only honoured while idle
    output wire            idle,         // no frame in progress, no write pending
    output reg             f_done,       // 1-cycle pulse: plane finished, all points accepted
    output wire [15:0]     f_count,      // contours emitted in the current/last frame
    output reg             ovf_contours, // frame stopped at MAX_CONTOURS (held until next start)
    output wire [6*AW-1:0] rd_addr,      // bank b address at [b*AW +: AW]
    input  wire [6*16-1:0] rd_data,      // bank b data at [b*16 +: 16], 1 cycle after address
    output wire            wr_en,
    output wire [2:0]      wr_bank,
    output wire [AW-1:0]   wr_addr,
    output wire [15:0]     wr_data,
    output wire            p_valid,
    input  wire            p_ready,
    output wire [15:0]     p_x,
    output wire [15:0]     p_y,
    output wire            p_last
);
    localparam integer PPR   = MAX_W / 16;           // word pairs per row
    localparam integer WPR   = MAX_W / 8;            // words per row
    localparam integer NGRP  = (MAX_H + 2) / 3;      // row groups
    localparam integer DEPTH = NGRP * PPR;           // words per bank
    localparam integer XW    = $clog2(MAX_W + 1);
    localparam integer YW    = $clog2(MAX_H + 1);
    localparam integer WW    = XW - 3;               // word index width
    localparam [WW-1:0] WPR_W = WPR[WW-1:0];
    localparam [AW-1:0] PPR_A = PPR[AW-1:0];
    localparam [WW-1:0] ONE_W = 1;
    localparam [WW-1:0] TWO_W = 2;
    localparam [XW-1:0] ONE_X = 1;
    localparam [YW-1:0] ONE_Y = 1;
    localparam [15:0]   MAXC  = MAX_CONTOURS[15:0];

    localparam [3:0] S_IDLE = 4'd0, S_REQ = 4'd1, S_WAIT = 4'd2, S_RUN = 4'd3,
                     T_ADDR = 4'd4, T_NB  = 4'd5, T_DEC  = 4'd6, S_GAP = 4'd7,
                     S_GAP2 = 4'd8, S_FIN = 4'd9, S_W1 = 4'd10, T_RAM = 4'd11,
                     S_PRE  = 4'd12, T_PRE = 4'd13, S_ROW = 4'd14, S_EXEC = 4'd15;
    localparam [2:0] E_ROW = 3'd0, E_SKIP = 3'd1, E_OUTER = 3'd2, E_NZ = 3'd3,
                     E_ZSKIP = 3'd4, E_HOLE = 3'd5, E_Z = 3'd6;

    // ------------------------------------------------------------------ state
    reg [3:0]    st;
    reg [XW-1:0] lw;            // latched width
    reg [YW-1:0] lh;            // latched height
    reg [XW-1:0] cx;            // current pixel (trace)
    reg [YW-1:0] cy;            // current row (scan row == trace row at trace end)
    reg [1:0]    cym3;          // cy mod 3
    reg [AW-1:0] cbase;         // (cy/3)*PPR
    // scan
    reg [XW-1:0] sx;            // scan position
    reg          sph;           // 0: looking for non-zero, 1: looking for zero
    reg [1:0]    sprev;         // (sph=1) state of pixel sx-1
    reg [WW-1:0] wb;            // window base word (window = words wb, wb+1)
    reg [3:0]    rel;           // sx - 8*wb (valid in S_RUN while sx is inside the window)
    reg [31:0]   winr;          // window pixel states
    reg [15:0]   nzr;           // window non-zero & inside-frame mask
    reg          lastwin;       // 8*(wb+2) >= lw
    reg [15:0]   vm_r;          // window pixel inside the frame
    reg [2:0]    ev;            // registered scan event (S_RUN -> S_EXEC)
    reg [3:0]    ev_a;          // pixel index of the event in the window
    reg [1:0]    ev_st;         // state of the start pixel / of pixel x'-1
    reg          ev_out;        // x' >= lw
    // trace
    reg [XW-1:0] tsx;           // trace start
    reg [YW-1:0] tsy;
    reg [2:0]    search;
    reg [2:0]    sdir;
    reg          first;
    reg          hole;
    reg [7:0]    nb_r;          // registered neighbourhood (non-zero, inside frame)
    reg [1:0]    cst_r;         // registered centre state
    reg [15:0]   cw_r;          // registered centre word
    reg          pw_v;          // last written pixel (merge into a stale centre word)
    reg [YW-1:0] pw_row;
    reg [WW-1:0] pw_wi;
    reg [2:0]    pw_b;
    reg [1:0]    pw_val;
    reg          w1_en, w2_en;  // 2-stage write pipeline
    reg [2:0]    w1_bank, w2_bank;
    reg [AW-1:0] w1_addr, w2_addr;
    reg [15:0]   w1_data, w2_data;
    reg          pv;            // pending (one-point delay) register
    reg [XW-1:0] pvx;
    reg [YW-1:0] pvy;
    reg          ov;            // output register
    reg          ol;
    reg [XW-1:0] oxr;
    reg [YW-1:0] oyr;
    reg [15:0]   cnt;
    reg [3*AW-1:0] gbr;         // row base per bank group (rows cy-1, cy, cy+1)
    reg [3*AW-1:0] gup_r;       // gbr after a move up   (registered candidate, see G_up)
    reg [3*AW-1:0] gdn_r;       // gbr after a move down (registered candidate, see G_dn)
    reg [2*AW-1:0] hm_r;        // thr after a move west (registered candidate, see H_m)
    reg [2*AW-1:0] hp_r;        // thr after a move east (registered candidate, see H_p)
    reg [2*AW-1:0] thr;         // trace half addresses {parity1, parity0} for cx
    reg [2*AW-1:0] shr;         // scan  half addresses {parity1, parity0}

    // ------------------------------------------------------------------ helpers
    function [1:0] inc3;
        input [1:0] v;
        inc3 = (v == 2'd2) ? 2'd0 : v + 2'd1;
    endfunction
    function [1:0] dec3;
        input [1:0] v;
        dec3 = (v == 2'd0) ? 2'd2 : v - 2'd1;
    endfunction
    function [2:0] ffs8;        // index of lowest set bit (0 if none)
        input [7:0] v;
        integer i;
        begin
            ffs8 = 3'd0;
            for (i = 7; i >= 0; i = i - 1)
                if (v[i]) ffs8 = i[2:0];
        end
    endfunction
    function [3:0] ffs16;
        input [15:0] v;
        integer i;
        begin
            ffs16 = 4'd0;
            for (i = 15; i >= 0; i = i - 1)
                if (v[i]) ffs16 = i[3:0];
        end
    endfunction
    function [15:0] bankword;
        input [95:0] rd;
        input [2:0]  b;
        begin
            case (b)
                3'd0: bankword = rd[15:0];
                3'd1: bankword = rd[31:16];
                3'd2: bankword = rd[47:32];
                3'd3: bankword = rd[63:48];
                3'd4: bankword = rd[79:64];
                default: bankword = rd[95:80];
            endcase
        end
    endfunction
    // pixels x-1, x, x+1 (6 bits) from the word holding x and the other read word
    function [5:0] pick3;
        input [15:0] ww;   // word containing x
        input [15:0] wo;   // word x-1 (b<4) or word x+1 (b>=4)
        input [2:0]  b;    // x & 7
        reg [47:0] win;
        begin
            win   = {b[2] ? wo : 16'h0, ww, b[2] ? 16'h0 : wo};
            pick3 = win[({2'b0, b, 1'b0} + 6'd14) +: 6];
        end
    endfunction
    function [1:0] pix16;
        input [31:0] w;
        input [3:0]  i;
        begin
            pix16 = w[{i, 1'b0} +: 2];
        end
    endfunction
    function [15:0] put2;       // replace pixel i of a word
        input [15:0] w;
        input [2:0]  i;
        input [1:0]  v;
        begin
            put2 = (w & ~(16'h3 << {i, 1'b0})) | ({14'b0, v} << {i, 1'b0});
        end
    endfunction

    // ------------------------------------------------------------------ address generation
    // rd_addr = registered group row base + registered word-pair half address: one 2:1
    // mux and one adder between flip-flops and the EBR address pins.  The registered
    // values are computed one cycle ahead (candidates in parallel, selected by the
    // decision), see gbases/hfun/sfun.
    // row bases per bank group for rows y-1, y, y+1 (0 when the row is outside the frame)
    function [3*AW-1:0] gbases;
        input [YW-1:0] y;
        input [1:0]    m3;
        input [AW-1:0] base;
        input [YW-1:0] h;
        reg   [AW-1:0] bm_, bp_;
        reg   [YW:0]   y1;
        begin
            y1  = {1'b0, y} + {1'b0, ONE_Y};
            bm_ = (y == {YW{1'b0}}) ? {AW{1'b0}} : ((m3 == 2'd0) ? base - PPR_A : base);
            bp_ = (y1 < {1'b0, h}) ? ((m3 == 2'd2) ? base + PPR_A : base) : {AW{1'b0}};
            gbases[0*AW +: AW] = (m3 == 2'd0) ? base : (m3 == 2'd2) ? bp_ : bm_;
            gbases[1*AW +: AW] = (m3 == 2'd1) ? base : (m3 == 2'd0) ? bp_ : bm_;
            gbases[2*AW +: AW] = (m3 == 2'd2) ? base : (m3 == 2'd1) ? bp_ : bm_;
        end
    endfunction
    // trace: half addresses {parity1, parity0} of the word holding x and of its
    // neighbour word x-1 (x&7<4) or x+1 (x&7>=4); 0 when that word is outside the row
    function [2*AW-1:0] hfun;
        /* verilator lint_off UNUSEDSIGNAL */   // only x[XW-1:2] matter (word, half of word)
        input [XW-1:0] x;
        reg   [WW-1:0] wi, oi, oh;
        reg            ok;
        reg   [AW-1:0] hw_, ho_;
        begin
            wi  = x[XW-1:3];
            oi  = x[2] ? wi + ONE_W : wi - ONE_W;
            ok  = x[2] ? (wi + ONE_W < WPR_W) : (wi != {WW{1'b0}});
            oh  = oi >> 1;
            hw_ = {{(AW-WW+1){1'b0}}, wi[WW-1:1]};
            ho_ = ok ? {{(AW-WW){1'b0}}, oh} : {AW{1'b0}};
            hfun = wi[0] ? {hw_, ho_} : {ho_, hw_};
        end
        /* verilator lint_on UNUSEDSIGNAL */
    endfunction
    // scan: half addresses {parity1, parity0} of the word pair (k, k+1)
    function [2*AW-1:0] sfun;
        input [WW-1:0] k;
        reg   [WW-1:0] k1_, kh0, kh1;
        reg   [AW-1:0] h0_, h1_;
        begin
            k1_ = k + ONE_W;
            kh0 = k >> 1;
            kh1 = k1_ >> 1;
            h0_ = (k   < WPR_W) ? {{(AW-WW){1'b0}}, kh0} : {AW{1'b0}};
            h1_ = (k1_ < WPR_W) ? {{(AW-WW){1'b0}}, kh1} : {AW{1'b0}};
            sfun = k[0] ? {h0_, h1_} : {h1_, h0_};
        end
    endfunction

    wire          tmode = (st == T_ADDR);
    wire [WW-1:0] cwi   = cx[XW-1:3];
    wire [2:0]    cb    = cx[2:0];
    wire          cpar  = cwi[0];
    wire [AW-1:0] h_w   = {{(AW-WW+1){1'b0}}, cwi[WW-1:1]};

    wire          vn    = (cy != {YW{1'b0}});
    wire [YW:0]   cy1   = {1'b0, cy} + {1'b0, ONE_Y};
    wire          vs    = cy1 < {1'b0, lh};
    wire          vw    = (cx != {XW{1'b0}});
    wire [XW:0]   cx1   = {1'b0, cx} + {1'b0, ONE_X};
    wire          ve    = cx1 < {1'b0, lw};

    // next-value candidates (from registers, in parallel with the decisions)
    wire [3*AW-1:0] G_up = gbases(cy - ONE_Y, dec3(cym3), (cym3 == 2'd0) ? cbase - PPR_A : cbase, lh);
    wire [3*AW-1:0] G_dn = gbases(cy1[YW-1:0], inc3(cym3), (cym3 == 2'd2) ? cbase + PPR_A : cbase, lh);
    wire [2*AW-1:0] H_0  = hfun(cx);
    wire [2*AW-1:0] H_m  = hfun(cx - ONE_X);
    wire [2*AW-1:0] H_p  = hfun(cx + ONE_X);
    wire [2*AW-1:0] S_sx = sfun(sx[XW-1:3]);
    wire [2*AW-1:0] S_pf = sfun(wb + TWO_W);

    wire [AW-1:0] half0 = tmode ? thr[AW-1:0]    : shr[AW-1:0];
    wire [AW-1:0] half1 = tmode ? thr[2*AW-1:AW] : shr[2*AW-1:AW];
    genvar gg;
    generate
        for (gg = 0; gg < 3; gg = gg + 1) begin : g_addr
            assign rd_addr[(2*gg+0)*AW +: AW] = gbr[gg*AW +: AW] + half0;
            assign rd_addr[(2*gg+1)*AW +: AW] = gbr[gg*AW +: AW] + half1;
        end
    endgenerate

    // ------------------------------------------------------------------ T_NB: RAM -> registers
    wire [1:0]  gN = dec3(cym3);
    wire [1:0]  gS = inc3(cym3);
    wire [15:0] wN = bankword(rd_data, {gN,   cpar});
    wire [15:0] oN = bankword(rd_data, {gN,  ~cpar});
    wire [15:0] wC = bankword(rd_data, {cym3, cpar});
    wire [15:0] oC = bankword(rd_data, {cym3,~cpar});
    wire [15:0] wS = bankword(rd_data, {gS,   cpar});
    wire [15:0] oS = bankword(rd_data, {gS,  ~cpar});
    wire [5:0]  tN = pick3(wN, oN, cb);
    wire [5:0]  tC = pick3(wC, oC, cb);
    wire [5:0]  tS = pick3(wS, oS, cb);
    wire [7:0]  nb;
    assign nb[0] = (|tC[5:4]) & ve;
    assign nb[1] = (|tN[5:4]) & vn & ve;
    assign nb[2] = (|tN[3:2]) & vn;
    assign nb[3] = (|tN[1:0]) & vn & vw;
    assign nb[4] = (|tC[1:0]) & vw;
    assign nb[5] = (|tS[1:0]) & vs & vw;
    assign nb[6] = (|tS[3:2]) & vs;
    assign nb[7] = (|tS[5:4]) & vs & ve;

    // ------------------------------------------------------------------ T_DEC: decision
    wire [15:0] nn      = {nb_r, nb_r} >> search;
    wire        found   = |nb_r;
    wire [2:0]  dsel    = search + ffs8(nn[7:0]);
    wire        mark_vr = (search <= 3'd1) || (dsel <= search - 3'd2);
    wire [1:0]  newc    = (!found || mark_vr) ? 2'b01 : ((cst_r == 2'b11) ? 2'b10 : cst_r);
    wire        pw_hit  = pw_v && (pw_row == cy) && (pw_wi == cwi);
    wire [15:0] cw_m    = pw_hit ? put2(cw_r, pw_b, pw_val) : cw_r;
    wire [15:0] cnew    = put2(cw_m, cb, newc);

    wire        at_start = (cx == tsx) && (cy == tsy);
    wire        t_abort  = first && hole && !nb_r[1];          // hole quick test failed
    // !found on a non-first step cannot happen with consistent plane data (the pixel we
    // came from is a non-zero neighbour); closing the contour keeps the tracer inside
    // the frame even if the RAM content is corrupted (found by tracer.sby).
    wire        t_term   = !first && ((at_start && (dsel == sdir)) || !found);
    wire        t_single = first && !found;
    wire        t_end    = t_term || t_single;
    wire        need_out = !t_abort && (t_end || !first);
    wire        out_free = !ov || p_ready;
    wire        t_go     = (st == T_DEC) && (!need_out || out_free);
    wire [15:0] cnt_nx   = (first && !t_abort) ? cnt + 16'd1 : cnt;

    wire        mv_e = (dsel == 3'd0) || (dsel == 3'd1) || (dsel == 3'd7);
    wire        mv_w = (dsel == 3'd3) || (dsel == 3'd4) || (dsel == 3'd5);
    wire        mv_n = (dsel == 3'd1) || (dsel == 3'd2) || (dsel == 3'd3);
    wire        mv_s = (dsel == 3'd5) || (dsel == 3'd6) || (dsel == 3'd7);

    assign wr_en   = w2_en;
    assign wr_bank = w2_bank;
    assign wr_addr = w2_addr;
    assign wr_data = w2_data;

    // ------------------------------------------------------------------ S_WAIT: window load
    wire [15:0] win_lo = bankword(rd_data, {cym3,  wb[0]});
    wire [15:0] win_hi = bankword(rd_data, {cym3, ~wb[0]});
    wire [31:0] win_n  = {win_hi, win_lo};
    wire [XW:0] wb8    = {1'b0, wb, 3'b000};
    wire [15:0] vmask;
    wire [15:0] nz_n;
    genvar gi;
    generate
        for (gi = 0; gi < 16; gi = gi + 1) begin : g_scan
            localparam [XW:0] LI = gi;
            assign vmask[gi] = (wb8 + LI) < {1'b0, lw};
            assign nz_n[gi]  = (win_n[2*gi] | win_n[2*gi+1]) & vmask[gi];
        end
    endgenerate
    wire [WW-1:0] wb2   = wb + TWO_W;
    wire [XW:0]   wend  = {1'b0, wb2, 3'b000};

    // ------------------------------------------------------------------ S_RUN: scan events
    wire [15:0]   fromm  = 16'hFFFF << rel;
    wire [15:0]   m_nz   = nzr & fromm;
    wire [15:0]   m_z    = ~nzr & fromm;
    wire [3:0]    a_i    = ffs16(m_nz);
    wire [3:0]    z_i    = ffs16(m_z);
    wire [1:0]    a_st   = pix16(winr, a_i);
    wire          at_end = sx >= lw;
    wire          z_here = at_end || (m_z != 16'h0);
    wire [1:0]    zbst   = (at_end || (z_i == rel)) ? sprev : pix16(winr, z_i - 4'd1);
    wire          z_hole = zbst[1] && vn;
    wire          z_out  = at_end || !vm_r[z_i];      // x' >= lw
    // S_EXEC: event coordinates
    wire [XW-1:0] e_x    = {wb, 3'b000} + {{(XW-4){1'b0}}, ev_a};
    wire [XW-1:0] e_zx   = at_end ? sx : e_x;
    wire          row_last = !vs;

    // ------------------------------------------------------------------ sequential
    assign idle     = (st == S_IDLE);
    assign f_count  = cnt;
    assign p_valid  = ov;
    assign p_last   = ol;
    assign p_x      = {{(16-XW){1'b0}}, oxr};
    assign p_y      = {{(16-YW){1'b0}}, oyr};

    always @(posedge clk) begin
        if (!rst_n) begin
            st <= S_IDLE;
            lw <= ONE_X; lh <= ONE_Y;
            cx <= {XW{1'b0}}; cy <= {YW{1'b0}}; cym3 <= 2'd0; cbase <= {AW{1'b0}};
            sx <= {XW{1'b0}}; sph <= 1'b0; sprev <= 2'b00;
            wb <= {WW{1'b0}}; rel <= 4'd0; winr <= 32'h0; nzr <= 16'h0; lastwin <= 1'b0; vm_r <= 16'h0;
            ev <= E_ROW; ev_a <= 4'd0; ev_st <= 2'b00; ev_out <= 1'b0;
            tsx <= {XW{1'b0}}; tsy <= {YW{1'b0}};
            search <= 3'd0; sdir <= 3'd0; first <= 1'b0; hole <= 1'b0;
            nb_r <= 8'h0; cst_r <= 2'b00; cw_r <= 16'h0;
            pw_v <= 1'b0; pw_row <= {YW{1'b0}}; pw_wi <= {WW{1'b0}}; pw_b <= 3'd0; pw_val <= 2'b00;
            w1_en <= 1'b0; w1_bank <= 3'd0; w1_addr <= {AW{1'b0}}; w1_data <= 16'h0;
            w2_en <= 1'b0; w2_bank <= 3'd0; w2_addr <= {AW{1'b0}}; w2_data <= 16'h0;
            pv <= 1'b0; pvx <= {XW{1'b0}}; pvy <= {YW{1'b0}};
            ov <= 1'b0; ol <= 1'b0; oxr <= {XW{1'b0}}; oyr <= {YW{1'b0}};
            cnt <= 16'd0; ovf_contours <= 1'b0; f_done <= 1'b0;
            gbr <= {3*AW{1'b0}}; thr <= {2*AW{1'b0}}; shr <= {2*AW{1'b0}};
            gup_r <= {3*AW{1'b0}}; gdn_r <= {3*AW{1'b0}};
            hm_r <= {2*AW{1'b0}}; hp_r <= {2*AW{1'b0}};
        end else begin
            f_done <= 1'b0;
            if (ov && p_ready) ov <= 1'b0;
            // write pipeline: T_DEC -> w1 -> w2 (RAM write at the end of the w2 cycle)
            w1_en   <= 1'b0;
            // move candidates, one cycle behind cx/cy (cx/cy never change in two
            // consecutive cycles before T_DEC / S_ROW use them; checked formally)
            gup_r   <= G_up;
            gdn_r   <= G_dn;
            hm_r    <= H_m;
            hp_r    <= H_p;
            w2_en   <= w1_en;   w2_bank <= w1_bank; w2_addr <= w1_addr; w2_data <= w1_data;
            case (st)
            S_IDLE: if (trace_start) begin
                lw <= cfg_w[XW-1:0]; lh <= cfg_h[YW-1:0];
                cx <= {XW{1'b0}}; cy <= {YW{1'b0}}; cym3 <= 2'd0; cbase <= {AW{1'b0}};
                sx <= {XW{1'b0}}; sph <= 1'b0;
                cnt <= 16'd0; ovf_contours <= 1'b0;
                gbr <= {3*AW{1'b0}};   // = gbases(0, 0, 0, h) for any h
                st <= S_PRE;
            end
            S_REQ: begin
                wb  <= sx[XW-1:3];
                rel <= {1'b0, sx[2:0]};
                st  <= S_W1;
            end
            S_PRE: begin
                shr <= S_sx;
                st  <= S_REQ;
            end
            S_W1: begin
                shr <= S_pf;        // prefetch address for the S_RUN cycle(s)
                st  <= S_WAIT;
            end
            T_PRE: begin
                tsx <= cx; tsy <= cy;
                search <= hole ? 3'd1 : 3'd5; first <= 1'b1; pv <= 1'b0;
                pw_v <= 1'b0;       // pixel merge only within a contour
                thr <= H_0;
                st  <= T_ADDR;
            end
            S_ROW: begin            // end of a scan row
                sx <= {XW{1'b0}}; sph <= 1'b0;
                if (row_last) st <= S_FIN;
                else begin
                    cy <= cy1[YW-1:0]; cym3 <= gS;
                    if (cym3 == 2'd2) cbase <= cbase + PPR_A;
                    gbr <= gdn_r;
                    st <= S_PRE;
                end
            end
            T_RAM: st <= T_NB;
            S_WAIT: begin
                winr    <= win_n;
                nzr     <= nz_n;
                vm_r    <= vmask;
                lastwin <= wend >= {1'b0, lw};
                st      <= S_RUN;
            end
            S_RUN: begin
                // stage 1: classify the next scan event from registers only
                st     <= S_EXEC;
                ev_st  <= sph ? zbst : a_st;
                ev_a   <= sph ? z_i : a_i;
                ev_out <= z_out;
                if (!sph) begin
                    // ---- looking for the start of a non-zero run
                    if (at_end || (m_nz == 16'h0 && lastwin)) ev <= E_ROW;
                    else if (m_nz == 16'h0)                   ev <= E_SKIP;
                    else if (a_st == 2'b11)                   ev <= E_OUTER;
                    else                                      ev <= E_NZ;
                end else begin
                    // ---- looking for the end of the non-zero run
                    if (!z_here)     ev <= E_ZSKIP;
                    else if (z_hole) ev <= E_HOLE;
                    else             ev <= E_Z;
                end
            end
            S_EXEC: begin
                // stage 2: apply the registered event
                case (ev)
                E_ROW: st <= S_ROW;
                E_SKIP: begin
                    sx <= wend[XW-1:0]; wb <= wb2; rel <= 4'd0; st <= S_W1;
                end
                E_OUTER: begin
                    // outer border start (rest of the set-up in T_PRE)
                    cx <= e_x; hole <= 1'b0;
                    sx <= e_x + ONE_X; sph <= 1'b1;
                    st <= T_PRE;
                end
                E_NZ: begin
                    sx <= e_x + ONE_X; sph <= 1'b1; sprev <= ev_st;
                    rel <= ev_a + 4'd1;
                    if (ev_a == 4'd15) begin wb <= wb2; st <= S_W1; end
                    else st <= S_RUN;
                end
                E_ZSKIP: begin
                    sprev <= winr[31:30]; sx <= wend[XW-1:0]; wb <= wb2; rel <= 4'd0;
                    st <= S_W1;
                end
                E_HOLE: begin
                    // hole border candidate at (x'-1, y)
                    cx <= e_zx - ONE_X; hole <= 1'b1;
                    sx <= e_zx; sph <= 1'b0;
                    st <= T_PRE;
                end
                default: begin   // E_Z
                    sx <= e_zx; sph <= 1'b0; rel <= ev_a;
                    st <= ev_out ? S_ROW : S_RUN;   // x' >= lw ends the row
                end
                endcase
            end
            T_ADDR: st <= T_RAM;
            T_NB: begin
                nb_r  <= nb;
                cst_r <= tC[3:2];
                cw_r  <= wC;
                st    <= T_DEC;
            end
            T_DEC: if (t_go) begin
                cnt <= cnt_nx;
                if (!t_abort) begin
                    w1_en   <= (newc != cst_r);
                    w1_bank <= {cym3, cpar};
                    w1_addr <= cbase + h_w;
                    w1_data <= cnew;
                    pw_v <= 1'b1; pw_row <= cy; pw_wi <= cwi; pw_b <= cb; pw_val <= newc;
                end
                if (t_abort || t_end) begin
                    if (t_term) begin
                        ov <= 1'b1; ol <= 1'b1; oxr <= pvx; oyr <= pvy;
                    end else if (t_single) begin
                        ov <= 1'b1; ol <= 1'b1; oxr <= cx; oyr <= cy;
                    end
                    pv <= 1'b0;
                    sprev <= newc;   // final state of the start pixel (outer: pixel sx-1)
                    if (!t_abort && cnt_nx >= MAXC) begin
                        ovf_contours <= 1'b1;
                        st <= S_FIN;
                    end else
                        st <= S_GAP;
                end else begin
                    if (!first) begin
                        ov <= 1'b1; ol <= 1'b0; oxr <= pvx; oyr <= pvy;
                    end
                    pv <= 1'b1; pvx <= cx; pvy <= cy;
                    if (first) sdir <= dsel;
                    first <= 1'b0;
                    search <= dsel + 3'd6;
                    if (mv_e) begin cx <= cx + ONE_X; thr <= hp_r; end
                    if (mv_w) begin cx <= cx - ONE_X; thr <= hm_r; end
                    if (mv_n) begin
                        cy <= cy - ONE_Y; cym3 <= gN; gbr <= gup_r;
                        if (cym3 == 2'd0) cbase <= cbase - PPR_A;
                    end
                    if (mv_s) begin
                        cy <= cy1[YW-1:0]; cym3 <= gS;
                        if (cym3 == 2'd2) cbase <= cbase + PPR_A;
                        gbr <= gdn_r;
                    end
                    st <= T_ADDR;
                end
            end
            S_GAP:  st <= S_GAP2;   // last trace write lands at the end of S_GAP2
            S_GAP2: st <= S_PRE;
            S_FIN: if ((!ov || p_ready) && !w1_en && !w2_en) begin
                f_done <= 1'b1;
                st <= S_IDLE;
            end
            default: st <= S_IDLE;
            endcase
        end
    end

    // cfg upper bits beyond the internal coordinate width are ignored by design
    // (cfg is required to be <= MAX_W / MAX_H); pv is a debug/formal aid.
    wire _unused = &{1'b0, cfg_w, cfg_h, pv, nn[15:8], zbst[0], oC[0], oN[0], oS[0],
                     tN[0], tS[0], 1'b0};

    // elaboration-time parameter check (instantiates a non-existent module on error)
    generate
        if ((DEPTH > (1 << AW)) || (AW < WW - 1) || (MAX_W % 16 != 0) || (DEPTH < 2)) begin : g_bad_param
            ae_tracer_invalid_parameters u_err ();
        end
    endgenerate

`ifdef FORMAL
    // ---------------------------------------------------------------- assume-guarantee checks
    reg f_past;
    initial f_past = 1'b0;
    always @(posedge clk) f_past <= 1'b1;
    always @* if (!f_past) assume(!rst_n);
    // environment (ae_fbuf / top): legal frame size at start
    always @* if (trace_start && idle) begin
        assume(cfg_w >= 16'd1 && cfg_w <= MAX_W);
        assume(cfg_h >= 16'd1 && cfg_h <= MAX_H);
    end
    integer fb;
    always @* if (f_past && rst_n) begin
        // guarantees: every RAM address in range, no write outstanding while idle
        for (fb = 0; fb < 6; fb = fb + 1)
            assert({1'b0, rd_addr[fb*AW +: AW]} < (DEPTH));
        if (wr_en) assert({1'b0, wr_addr} < (DEPTH));
        if (w1_en) assert({1'b0, w1_addr} < (DEPTH));
        if (idle)  assert(!w1_en && !w2_en);
        if (st == S_REQ || st == S_WAIT || st == S_RUN || st == T_ADDR) assert(!w2_en);
        // helper invariants
        assert(lw >= ONE_X && lw <= MAX_W);
        assert(lh >= ONE_Y && lh <= MAX_H);
        assert(cy < lh);
        assert(cym3 != 2'd3);
        assert({1'b0, cbase} == (cy / 3) * PPR);
        assert(cym3 == cy % 3);
        assert(sx <= lw);
        if (st == T_PRE || st == T_ADDR || st == T_RAM || st == T_NB || st == T_DEC) assert(cx < lw);
        if (st == T_ADDR || st == T_RAM || st == T_NB || st == T_DEC) assert(tsx < lw && tsy < lh);
        if (st == S_W1 || st == S_WAIT || st == S_RUN || st == S_EXEC) assert({1'b0, wb, 3'b000} <= {1'b0, lw});
        // registered address components equal their reference functions
        if (st != S_IDLE) assert(gbr == gbases(cy, cym3, cbase, lh));
        if (st == T_ADDR) assert(thr == hfun(cx));
        if (st == S_REQ)  assert(shr == sfun(sx[XW-1:3]));
        if (st == S_RUN || st == S_EXEC) assert(shr == sfun(wb + TWO_W));
        if (st == T_DEC || st == S_ROW) assert(gup_r == G_up && gdn_r == G_dn);
        if (st == T_DEC) assert(hm_r == H_m && hp_r == H_p);
    end
`endif
endmodule
`default_nettype wire
