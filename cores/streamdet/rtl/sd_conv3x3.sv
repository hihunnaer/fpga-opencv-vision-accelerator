// sd_conv3x3 -- streaming 3x3 convolution, zero pad 1, stride 1, folded MAC engine
// (docs/conv_engine.md). No frame buffer: 3 row-slot line memories (simple dual-port).
//
// Rows are numbered globally across frames; row g lives in slot g mod 3. Frame borders only
// affect the zero-padding masks (top row masked for the first row of a frame, bottom row for the
// last row, left/right columns from the column counter).
//
// Write side : stores pixel n (global raster index) into slot/col.
// Fetch side : fetch k reads column (r, j) of the 3 slots = input rows r-1, r, r+1, col j.
// D = #written - #fetched (register).
//   fetch (r,j)   allowed iff D >= W+1  (input (r+1,j) written)          r not last row of frame
//                          iff D >= 1    (input (r,j)   written)          r last row of frame
//   write (g,c)   allowed iff D <= 2W-1 (fetch (g-2,c), the last reader of slot entry
//                                        (g-3,c), was issued in an earlier clock)
//   W >= 2  =>  W+1 <= 2W-1, so the writer can always reach the fetch threshold: no deadlock.
// Column queue Q (2 entries) between fetch and the 3x3 window; output pixel (r,c) pops
//   2 columns (c=0: cols 0,1), 1 column (0<c<W-1: col c+1), 0 columns (c=W-1).
// A fetch may issue in the same clock as a pop (count includes this clock's pop), so a column
// is available 2 clocks after its fetch: enough for zero bubbles at FOLD >= 2.
`default_nettype none
module sd_conv3x3 #(
    parameter int CIN      = 8,
    parameter int COUT     = 16,
    parameter int SIMD     = 8,
    parameter int PE       = 1,
    parameter int MAX_W    = 128,
    parameter int OUT_KIND = 0,
    parameter     W_FILE   = "",
    parameter     Q_FILE   = "",
    parameter int ODEPTH   = 16,
    parameter int LPS      = 2,
    parameter int OBITS    = (OUT_KIND == 0) ? 8 : 16,
    parameter int BIASW    = 32,          // sd_conv_core (nano, docs/nano.md)
    parameter int RQ_LOW   = 17,
    parameter int OSTYLE   = 2,
    parameter int RQ_SHIFT = 0
) (
    input  wire                   clk,
    input  wire                   rst_n,
    input  wire [10:0]            cfg_w,
    input  wire [10:0]            cfg_h,
    input  wire                   s_valid,
    output wire                   s_ready,
    input  wire [CIN*8-1:0]       s_data,
    input  wire                   s_sof,
    input  wire                   s_eol,
    output wire                   m_valid,
    input  wire                   m_ready,
    output wire [COUT*OBITS-1:0]  m_data,
    output wire                   m_sof,
    output wire                   m_eol
);
    localparam int AW  = (MAX_W > 1) ? $clog2(MAX_W) : 1;
    localparam int DCW = $clog2(2 * MAX_W + 1) + 1;
    localparam int PXW = CIN * 8;           // one pixel vector
    localparam int CLW = 3 * PXW;           // one window column (rows ky = 0,1,2)

    // v2.3 (timing): cfg_w / cfg_h are quasi-static (CSR size writes are refused while the core is busy,
    // contract §4.1), so the derived limits are registered here, as in sd_in_stage: the CSR register ->
    // subtract -> compare -> enable paths were the critical paths of every P&R seed (F4_320 seed 3 failed
    // 50 MHz, reports/pnr_seeds.md). The first pixel of a frame reaches any layer >= 2 clocks after an
    // accepted size write (input slice + output register of sd_in_stage), the registers follow in 1.
    reg  [AW-1:0]  wm1;
    reg  [10:0]    hm1;
    reg  [DCW-1:0] wd;
    always @(posedge clk) begin
        wm1 <= AW'(cfg_w - 11'd1);
        hm1 <= cfg_h - 11'd1;
        wd  <= DCW'(cfg_w);
    end

    // ------------------------------------------------------------------ write side
    reg [AW-1:0]  w_c;
    reg [1:0]     w_slot;
    reg [DCW-1:0] dcnt;
    assign s_ready = (dcnt < (wd << 1));
    wire wr = s_valid && s_ready;

    always @(posedge clk) begin
        if (!rst_n) begin
            w_c    <= '0;
            w_slot <= 2'd0;
        end else if (wr) begin
            if (w_c == wm1) begin
                w_c    <= '0;
                w_slot <= (w_slot == 2'd2) ? 2'd0 : w_slot + 2'd1;
            end else begin
                w_c <= w_c + 1'b1;
            end
        end
    end

    // ------------------------------------------------------------------ fetch side
    reg [AW-1:0] f_c;
    reg [10:0]   f_r;
    reg [1:0]    f_slot;
    reg          fp_v, fp_top0, fp_bot0;
    reg [1:0]    fp_slot;
    reg [1:0]    qn;                       // valid entries in Q (0..2)
    reg [PXW*3-1:0] q0, q1;

    // compute-side pixel counters (needed for the pop count)
    reg [AW-1:0] cc;
    reg [10:0]   cr;
    wire         px_start;
    wire [1:0]   need = (cc == '0) ? 2'd2 : ((cc == wm1) ? 2'd0 : 2'd1);
    wire [1:0]   pop  = px_start ? need : 2'd0;
    wire         px_avail = (need <= qn);

    wire f_last  = (f_r == hm1);
    wire dep_ok  = f_last ? (dcnt >= DCW'(1)) : (dcnt >= wd + DCW'(1));
    wire [2:0] q_after = 3'(qn) + 3'(fp_v) - 3'(pop);
    wire fe      = dep_ok && (q_after < 3'd2);

    always @(posedge clk) begin
        if (!rst_n) begin
            f_c     <= '0;
            f_r     <= '0;
            f_slot  <= 2'd0;
            fp_v    <= 1'b0;
            fp_top0 <= 1'b0;
            fp_bot0 <= 1'b0;
            fp_slot <= 2'd0;
            dcnt    <= '0;
        end else begin
            fp_v <= fe;
            if (fe) begin
                fp_slot <= f_slot;
                fp_top0 <= (f_r == '0);
                fp_bot0 <= f_last;
                if (f_c == wm1) begin
                    f_c    <= '0;
                    f_r    <= f_last ? 11'd0 : f_r + 11'd1;
                    f_slot <= (f_slot == 2'd2) ? 2'd0 : f_slot + 2'd1;
                end else begin
                    f_c <= f_c + 1'b1;
                end
            end
            dcnt <= dcnt + DCW'(wr) - DCW'(fe);
        end
    end

    // ------------------------------------------------------------------ line memories
    wire [PXW-1:0] rd0, rd1, rd2;
    sd_ram_sdp #(.DW(PXW), .DEPTH(MAX_W), .AW(AW)) u_slot0 (
        .clk(clk), .we(wr && w_slot == 2'd0), .waddr(w_c), .wdata(s_data),
        .re(fe), .raddr(f_c), .rdata(rd0));
    sd_ram_sdp #(.DW(PXW), .DEPTH(MAX_W), .AW(AW)) u_slot1 (
        .clk(clk), .we(wr && w_slot == 2'd1), .waddr(w_c), .wdata(s_data),
        .re(fe), .raddr(f_c), .rdata(rd1));
    sd_ram_sdp #(.DW(PXW), .DEPTH(MAX_W), .AW(AW)) u_slot2 (
        .clk(clk), .we(wr && w_slot == 2'd2), .waddr(w_c), .wdata(s_data),
        .re(fe), .raddr(f_c), .rdata(rd2));

    // column = {bottom (row r+1), middle (row r), top (row r-1)}; slot(r-1) = slot(r)+2 mod 3
    reg [PXW-1:0] c_top, c_mid, c_bot;
    always @(*) begin
        case (fp_slot)
            2'd0:    begin c_mid = rd0; c_bot = rd1; c_top = rd2; end
            2'd1:    begin c_mid = rd1; c_bot = rd2; c_top = rd0; end
            default: begin c_mid = rd2; c_bot = rd0; c_top = rd1; end
        endcase
    end
    wire [CLW-1:0] col = {fp_bot0 ? {PXW{1'b0}} : c_bot, c_mid, fp_top0 ? {PXW{1'b0}} : c_top};

    // ------------------------------------------------------------------ column queue
    always @(posedge clk) begin
        if (!rst_n) begin
            qn <= 2'd0;
        end else begin
            qn <= q_after[1:0];
        end
        // after popping `pop` entries from [q0, q1, col]: new q0 = elem[pop], q1 = elem[pop+1]
        q0 <= (pop == 2'd0 && qn != 2'd0) ? q0 :
              (pop == 2'd1 && qn == 2'd2) ? q1 : col;
        q1 <= (pop == 2'd0 && qn == 2'd2) ? q1 : col;
    end

    // ------------------------------------------------------------------ window + pixel counters
    reg [CLW-1:0] wc0, wc1, wc2;            // window columns kx = 0, 1, 2
    always @(posedge clk) begin
        if (!rst_n) begin
            cc <= '0;
            cr <= '0;
        end else if (px_start) begin
            if (cc == wm1) begin
                cc <= '0;
                cr <= (cr == hm1) ? 11'd0 : cr + 11'd1;
            end else begin
                cc <= cc + 1'b1;
            end
        end
        if (px_start) begin
            if (cc == '0) begin
                wc0 <= '0;
                wc1 <= q0;
                wc2 <= q1;
            end else if (cc == wm1) begin
                wc0 <= wc1;
                wc1 <= wc2;
                wc2 <= '0;
            end else begin
                wc0 <= wc1;
                wc1 <= wc2;
                wc2 <= q0;
            end
        end
    end

    // window bytes for the core: byte (ci*9 + ky*3 + kx)
    reg [9*PXW-1:0] win;
    integer wi, wy;
    always @(*) begin
        for (wi = 0; wi < CIN; wi = wi + 1) begin
            for (wy = 0; wy < 3; wy = wy + 1) begin
                win[(wi*9 + wy*3 + 0)*8 +: 8] = wc0[(wy*CIN + wi)*8 +: 8];
                win[(wi*9 + wy*3 + 1)*8 +: 8] = wc1[(wy*CIN + wi)*8 +: 8];
                win[(wi*9 + wy*3 + 2)*8 +: 8] = wc2[(wy*CIN + wi)*8 +: 8];
            end
        end
    end

    sd_conv_core #(
        .KK(9), .CIN(CIN), .COUT(COUT), .SIMD(SIMD), .PE(PE), .OUT_KIND(OUT_KIND),
        .W_FILE(W_FILE), .Q_FILE(Q_FILE), .ODEPTH(ODEPTH), .LPS(LPS), .OBITS(OBITS),
        .BIASW(BIASW), .RQ_LOW(RQ_LOW), .OSTYLE(OSTYLE), .RQ_SHIFT(RQ_SHIFT)
    ) u_core (
        .clk(clk), .rst_n(rst_n),
        .px_avail(px_avail), .px_sof((cc == '0) && (cr == '0)), .px_eol(cc == wm1),
        .px_start(px_start), .win(win),
        .m_valid(m_valid), .m_ready(m_ready), .m_data(m_data), .m_sof(m_sof), .m_eol(m_eol));

`ifndef SYNTHESIS
    // input stream sof/eol must match this layer's counters (contract 4.3)
    reg [AW-1:0] a_c;
    reg [10:0]   a_r;
    always @(posedge clk) begin
        if (!rst_n) begin
            a_c <= '0;
            a_r <= '0;
        end else if (wr) begin
            assert (s_sof == (a_c == '0 && a_r == '0)) else $error("sd_conv3x3: s_sof mismatch");
            assert (s_eol == (a_c == wm1))              else $error("sd_conv3x3: s_eol mismatch");
            if (a_c == wm1) begin
                a_c <= '0;
                a_r <= (a_r == hm1) ? 11'd0 : a_r + 11'd1;
            end else begin
                a_c <= a_c + 1'b1;
            end
        end
    end
    always @(posedge clk) begin
        if (rst_n) begin
            assert (cfg_w >= 11'd2 && cfg_h >= 11'd2 && cfg_w <= 11'(MAX_W)) else $error("sd_conv3x3: bad cfg");
            assert (!(fp_v && q_after > 3'd2)) else $error("sd_conv3x3: column queue overflow");
        end
    end
`endif
endmodule
`default_nettype wire
