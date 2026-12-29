// morph_open3.sv -- streaming 3x3 binary opening (docs/spec.md 2.2)
//
// cfg_en=0: combinational pass-through.
// cfg_en=1: erode3x3 (AND, outside=1) -> dilate3x3 (OR, outside=0), two morph_stage3 instances.
// Equal to cv2.morphologyEx(m, cv2.MORPH_OPEN, np.ones((3,3))) with default borders.

// ---------------------------------------------------------------------------------------------
// morph_stage3: one streaming 3x3 window stage.
//
// The stage walks a virtual (W+1) x (H+1) grid of positions (vx, vy), vx in 0..W, vy in 0..H:
//   * a position with vx<W and vy<H consumes input pixel (vx, vy); the others (column W, row H)
//     are virtual "outside" positions that consume nothing -- this is how the stage drains.
//   * a position with vx>=1 and vy>=1 produces output pixel (vx-1, vy-1).
// At each position the column triple {row vy-2, row vy-1, row vy} of column vx is reduced
// (AND / OR) to one bit; rows/columns outside the frame read as OUTSIDE.  Two 1-bit line buffers
// hold rows vy-1 (lb0) and vy-2 (lb1); they are read synchronously one position ahead (the
// prefetch address is never the address written in the same cycle) so they map to block RAM.
// Two registers hold the reduced bits of columns vx-1 and vx-2, the output is op(r2, r1, cur).
// Exactly W*H outputs per frame, raster order, eol/eof regenerated from the counters (the input
// eol/eof are not needed: frame_guard guarantees the geometry or aborts).
// Abort: taken at a position that needs input; forwarded as exactly one abort beat and the
// position counters return to (0,0).  After (W,H) the stage is back at (0,0), idle.
// ---------------------------------------------------------------------------------------------
// The task requires morph_stage3 to live in the same file as morph_open3 (one file per block).
/* verilator lint_off DECLFILENAME */
module morph_stage3 #(
    parameter int MAX_W   = 1024,
    parameter bit DILATE  = 1'b0     // 0: erode (AND, outside=1), 1: dilate (OR, outside=0)
) (
    input  logic        clk,
    input  logic        rst,
    // Upper bits of cfg_w/cfg_h are intentionally ignored (values are 1..MAX_W, see below).
    /* verilator lint_off UNUSEDSIGNAL */
    input  logic [15:0] cfg_w,
    input  logic [15:0] cfg_h,
    /* verilator lint_on UNUSEDSIGNAL */
    input  logic        i_valid,
    output logic        i_ready,
    input  logic        i_bit,
    input  logic        i_abort,
    output logic        o_valid,
    input  logic        o_ready,
    output logic        o_bit,
    output logic        o_eol,
    output logic        o_eof,
    output logic        o_abort
);
    localparam logic OUTSIDE = !DILATE;
    localparam int   AW      = (MAX_W > 1) ? $clog2(MAX_W) : 1;
    localparam int   CW      = $clog2(MAX_W + 1);   // counters hold 0..MAX_W

    // cfg_w / cfg_h are 1..MAX_W (clamped by frame_guard), so only CW bits are significant.
    logic [CW-1:0] w, h;
    assign w = cfg_w[CW-1:0];
    assign h = cfg_h[CW-1:0];

    // Line buffers lb0 (row vy-1) and lb1 (row vy-2), packed as the two bits of one 2-bit wide
    // simple-dual-port RAM (rtl/sdp_ram.sv, docs/coding-rules.md rule 3): {lb1, lb0}.
    logic       lb0_q, lb1_q;      // = lb0[vx], lb1[vx] (prefetched, registered read)
    logic [1:0] lb_rd;

    logic [CW-1:0] vx, vy;
    logic        r1, r2;           // reduced columns vx-1, vx-2

    logic        need_in, has_out, in_col, last_col, last_row;
    logic        take_abort, advance;
    logic        top, mid, bot, cur;
    logic [CW-1:0] nx;             // next vx
    logic [AW-1:0] waddr, raddr;

    assign in_col   = (vx != w);
    assign need_in  = in_col && (vy != h);
    assign has_out  = (vx != '0) && (vy != '0);
    assign last_col = !in_col;
    assign last_row = (vy == h);

    // handshake
    always_comb begin
        take_abort = 1'b0;
        if (need_in) begin
            if (i_valid && i_abort) begin
                o_valid    = 1'b1;
                i_ready    = o_ready;
                take_abort = o_ready;
                advance    = 1'b0;
            end else begin
                o_valid = i_valid && has_out;
                i_ready = !has_out || o_ready;
                advance = i_valid && (!has_out || o_ready);
            end
        end else begin
            o_valid = has_out;
            i_ready = 1'b0;
            advance = !has_out || o_ready;
        end
    end

    // window
    always_comb begin
        top = (in_col && vy >= CW'(2)) ? lb1_q : OUTSIDE;
        mid = (in_col && vy != '0) ? lb0_q : OUTSIDE;
        bot = need_in ? i_bit : OUTSIDE;
        if (DILATE) cur = top | mid | bot;
        else        cur = top & mid & bot;
        if (DILATE) o_bit = !o_abort && (r2 | r1 | cur);
        else        o_bit = !o_abort && (r2 & r1 & cur);
    end

    assign o_abort = need_in && i_valid && i_abort;
    assign o_eol   = !o_abort && last_col;
    assign o_eof   = !o_abort && last_col && last_row;

    assign nx    = last_col ? '0 : vx + CW'(1);
    assign waddr = vx[AW-1:0];
    // prefetch: when advancing read the next position's column, else keep reading the current one.
    // Column W (virtual) has no buffer entry: read address 0 there (value unused).
    always_comb begin
        if (advance) raddr = (nx == w) ? '0 : nx[AW-1:0];
        else         raddr = in_col ? vx[AW-1:0] : '0;
    end

    // The read address never equals the write address in the same cycle (write: vx; read: the
    // next position's column, or vx while stalled when nothing is written), so the RAM's
    // same-address collision behaviour is irrelevant.
    sdp_ram #(.DW(2), .DEPTH(MAX_W), .AW(AW)) u_lb (
        .clk(clk),
        .we(advance && in_col), .wa(waddr), .wd({mid, bot}),
        .re(1'b1), .ra(raddr), .rd(lb_rd)
    );
    assign lb0_q = lb_rd[0];
    assign lb1_q = lb_rd[1];

    always_ff @(posedge clk) begin
        if (rst || take_abort) begin
            vx <= '0;
            vy <= '0;
            r1 <= OUTSIDE;
            r2 <= OUTSIDE;
        end else if (advance) begin
            vx <= nx;
            if (last_col) begin
                r1 <= OUTSIDE;
                r2 <= OUTSIDE;
                vy <= last_row ? '0 : vy + CW'(1);
            end else begin
                r1 <= cur;
                r2 <= r1;
            end
        end
    end

endmodule
/* verilator lint_on DECLFILENAME */

// ---------------------------------------------------------------------------------------------
module morph_open3 #(
    parameter int MAX_W = 1024
) (
    input  logic        clk,
    input  logic        rst,
    input  logic [15:0] cfg_w,
    input  logic [15:0] cfg_h,
    input  logic        cfg_en,
    input  logic        i_valid,
    output logic        i_ready,
    input  logic        i_bit,
    input  logic        i_eol,
    input  logic        i_eof,
    input  logic        i_abort,
    output logic        o_valid,
    input  logic        o_ready,
    output logic        o_bit,
    output logic        o_eol,
    output logic        o_eof,
    output logic        o_abort
);
    logic e_ivalid, e_iready;
    logic m_valid, m_ready, m_bit, m_abort;
    logic d_ovalid, d_oready, d_bit, d_eol, d_eof, d_abort;
    logic e_eol_unused, e_eof_unused;

    assign e_ivalid = cfg_en && i_valid;
    assign d_oready = cfg_en && o_ready;

    morph_stage3 #(.MAX_W(MAX_W), .DILATE(1'b0)) u_erode (
        .clk(clk), .rst(rst), .cfg_w(cfg_w), .cfg_h(cfg_h),
        .i_valid(e_ivalid), .i_ready(e_iready), .i_bit(i_bit), .i_abort(i_abort),
        .o_valid(m_valid), .o_ready(m_ready), .o_bit(m_bit),
        .o_eol(e_eol_unused), .o_eof(e_eof_unused), .o_abort(m_abort)
    );

    morph_stage3 #(.MAX_W(MAX_W), .DILATE(1'b1)) u_dilate (
        .clk(clk), .rst(rst), .cfg_w(cfg_w), .cfg_h(cfg_h),
        .i_valid(m_valid), .i_ready(m_ready), .i_bit(m_bit), .i_abort(m_abort),
        .o_valid(d_ovalid), .o_ready(d_oready), .o_bit(d_bit),
        .o_eol(d_eol), .o_eof(d_eof), .o_abort(d_abort)
    );

    always_comb begin
        if (cfg_en) begin
            o_valid = d_ovalid;
            i_ready = e_iready;
            o_bit   = d_bit;
            o_eol   = d_eol;
            o_eof   = d_eof;
            o_abort = d_abort;
        end else begin
            o_valid = i_valid;
            i_ready = o_ready;
            o_bit   = i_bit;
            o_eol   = i_eol;
            o_eof   = i_eof;
            o_abort = i_abort;
        end
    end

endmodule
