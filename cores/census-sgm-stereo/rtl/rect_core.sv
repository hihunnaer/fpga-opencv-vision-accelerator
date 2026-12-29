// Streaming stereo rectification: raw {right, left} raster in -> rectified {right, left} raster out,
// bit-exact to cv2.remap(INTER_LINEAR, fixed-point maps, BORDER_CONSTANT 0).
//
// One writer fills both cameras' circular line buffers (same address); one output raster position
// drives two independent read lanes. Interlocks (docs/design-decisions.md section 11):
//   reader : pixel (x, y) issues its RAM reads only after its lowest needed row is completely written;
//   writer : row r may be written only while r <= y_lo - U + N - 1 (y_lo = oldest row not yet read),
//            so no row that an unread output pixel can still need is overwritten.
// A neighbour outside the image, or outside the line window [y-U, y-U+N-1], reads 0 and never makes the
// reader wait, so a wrong U cannot deadlock the stream (it sets the sticky `window miss` status).
// Every accepted SOF produces exactly W x H output pixels: short rows / early SOF are zero-padded,
// surplus beats of a long row are dropped.
module rect_core #(
    parameter G = 4,
    parameter LOGN = 5,
    parameter AW = 10,
    parameter NA = 11
) (
    input  wire        clk,
    input  wire        rst,
    input  wire        enable,
    input  wire [10:0] w_cfg,
    input  wire [11:0] h_cfg,
    input  wire [LOGN-1:0] u_cfg,
    input  wire [1:0]  nwe,
    input  wire [NA-1:0] nwaddr,
    input  wire [31:0] nwdata,
    // raw stream
    input  wire [15:0] s_tdata,
    input  wire        s_tvalid,
    output wire        s_tready,
    input  wire        s_tuser,
    input  wire        s_tlast,
    // rectified stream
    output wire [15:0] m_tdata,
    output wire        m_tvalid,
    input  wire        m_tready,
    output wire        m_tuser,
    output wire        m_tlast,
    output reg  [5:0]  err_set,     // pulses: early SOF, short row, long row, no SOF, window miss, too many nodes
    output reg         frame_done
);
    localparam [12:0] N = 13'd1 << LOGN;

    // ---------------- input FIFO (registered TREADY) ----------------
    wire        hv, hpop;
    wire [17:0] hd;
    axis_fifo2 #(.DW(18)) u_in (
        .clk(clk), .rst(rst), .push(s_tvalid && s_tready), .din({s_tuser, s_tlast, s_tdata}), .room(s_tready),
        .valid(hv), .pop(hpop), .dout(hd));
    wire h_sof = hd[17], h_eol = hd[16];

    // ---------------- writer ----------------
    localparam [2:0] W_IDLE = 3'd0, W_RUN = 3'd1, W_PADR = 3'd2, W_DROP = 3'd3, W_PADF = 3'd4, W_DONE = 3'd5,
                     W_TAIL = 3'd6;           // surplus beats of a too long LAST row, after the frame is done
    reg  [2:0]  ws;
    reg  [10:0] W;
    reg  [11:0] H;
    reg  [10:0] ngx;
    reg  [LOGN-1:0] U;
    reg  [10:0] wx;
    reg  [11:0] wy;                               // rows 0..wy-1 are complete
    reg  signed [13:0] wlim;                      // first row that must not be written yet
    reg         rd_done;                          // reader has issued its last pixel
    wire        start   = (ws == W_IDLE) && enable && hv && h_sof;
    reg         start_q;                          // configuration registers valid
    reg         tail;                             // last row had no TLAST: drop up to it before the next frame
    wire        stray   = (ws == W_IDLE) && enable && hv && !h_sof;
    wire        permit  = $signed({2'b00, wy}) < wlim;
    wire        first   = (wx == 11'd0) && (wy == 12'd0);
    wire        w_eol   = (wx == W - 11'd1);
    wire        w_eof   = w_eol && (wy == H - 12'd1);
    wire        early   = (ws == W_RUN) && hv && h_sof && !first;
    wire        take    = (ws == W_RUN) && hv && permit && !early && !start_q;
    wire        pad     = (ws == W_PADR || ws == W_PADF) && permit;
    wire        lb_we   = take || pad;
    assign hpop = take || stray || ((ws == W_DROP || ws == W_TAIL) && hv && !h_sof);
    always @(posedge clk) begin
        start_q    <= start && !rst;
        frame_done <= 1'b0;
        err_set[3:0] <= 4'd0;
        if (rst) begin
            ws <= W_IDLE;
        end else begin
            err_set[0] <= early;
            err_set[1] <= take && h_eol && !w_eol;
            err_set[2] <= take && !h_eol && w_eol;
            err_set[3] <= stray;
            case (ws)
                W_IDLE: if (start) ws <= W_RUN;
                W_RUN: begin
                    if (early) ws <= W_PADF;
                    else if (take) begin
                        if (w_eof)                ws <= W_DONE;
                        else if (w_eol && !h_eol) ws <= W_DROP;
                        else if (h_eol && !w_eol) ws <= W_PADR;
                    end
                end
                W_PADR: if (pad && w_eol) ws <= w_eof ? W_DONE : W_RUN;
                W_DROP: if (hv && (h_sof || h_eol)) ws <= W_RUN;
                W_PADF: if (pad && w_eof) ws <= W_DONE;
                W_TAIL: if (hv && (h_sof || h_eol)) ws <= W_IDLE;
                default: if (rd_done) begin ws <= tail ? W_TAIL : W_IDLE; frame_done <= 1'b1; end
            endcase
        end
        if (start) begin
            W <= w_cfg; H <= h_cfg; U <= u_cfg;
            wx <= 11'd0; wy <= 12'd0; tail <= 1'b0;
        end else if (lb_we) begin
            wx <= w_eol ? 11'd0 : wx + 11'd1;
            if (w_eol) wy <= wy + 12'd1;
            if (take && w_eof && !h_eol) tail <= 1'b1;
        end
        if (start) ngx <= ((w_cfg - 11'd1) >> G) + 11'd2;
    end

    // ---------------- map ----------------
    wire        ce;                               // output FIFO has room
    wire        fe;                               // front end (map, coordinate stages) advances
    wire        va;
    wire [10:0] xa;
    wire [11:0] ya;
    wire signed [17:0] sa [0:3];
    wire        map_ovf;
    rect_mapgen #(.G(G), .NA(NA)) u_map (
        .clk(clk), .rst(rst), .start(start_q), .W(W), .H(H), .ngx(ngx),
        .nwe(nwe), .nwaddr(nwaddr), .nwdata(nwdata),
        .en(fe), .v(va), .x(xa), .y(ya), .sxl(sa[0]), .syl(sa[1]), .sxr(sa[2]), .syr(sa[3]),
        .ovf(map_ovf));

    // ---------------- coordinate stages: b = integer parts and window, c = flags and needed row ----------------
    reg         vb, vc;
    reg  [1:0]  fb, fc;                           // {sof, eol}
    reg         lastb, lastc;
    reg  [11:0] yb, yc;
    reg  signed [13:0] lob;                       // first row of the line window
    wire [1:0]  go_l, miss_l;
    wire        go = (&go_l);
    assign fe = ce && (!vc || go);
    wire        issue = fe && vc;
    reg  [11:0] y_last;
    wire [11:0] y_lo = vc ? yc : y_last;
    always @(posedge clk) begin
        if (rst || start_q) begin vb <= 1'b0; vc <= 1'b0; end
        else if (fe) begin vb <= va; vc <= vb; end
        if (fe) begin
            fb <= {(xa == 11'd0) && (ya == 12'd0), (xa == W - 11'd1)};
            lastb <= (xa == W - 11'd1) && (ya == H - 12'd1);
            yb <= ya;
            lob <= $signed({2'b00, ya}) - $signed({{(14-LOGN){1'b0}}, U});
            fc <= fb; lastc <= lastb; yc <= yb;
        end
        if (start_q) begin y_last <= 12'd0; rd_done <= 1'b0; end
        else if (issue) begin y_last <= yc; if (lastc) rd_done <= 1'b1; end
        if (rst || start || start_q) wlim <= 14'sd0;
        else wlim <= $signed({2'b00, y_lo}) - $signed({{(14-LOGN){1'b0}}, U}) + $signed({1'b0, N});
        err_set[4] <= issue && (|miss_l) && !rst;
        err_set[5] <= map_ovf && !rst;
    end

    // ---------------- two lanes: neighbour flags, line buffer, bilinear ----------------
    wire [7:0] po [0:1];
    genvar c;
    generate
        for (c = 0; c < 2; c = c + 1) begin : lane
            wire signed [12:0] ix = sa[2*c][17:5];
            wire signed [12:0] iy = sa[2*c+1][17:5];
            reg  signed [13:0] x0, x1, y0, y1;
            reg  [4:0] fxb, fyb, fxc, fyc, fxd, fyd, fxe, fye, fxf, fyf, fxh, fyh, fyi;
            // in-image / in-window flags of the two rows and two columns
            wire signed [13:0] Ws = $signed({3'b000, W});
            wire signed [13:0] Hs = $signed({2'b00, H});
            wire signed [13:0] hib = lob + $signed({1'b0, N});
            wire c0 = (x0 >= 0) && (x0 < Ws), c1 = (x1 >= 0) && (x1 < Ws);
            wire i0 = (y0 >= 0) && (y0 < Hs), i1 = (y1 >= 0) && (y1 < Hs);
            wire w0 = (y0 >= lob) && (y0 < hib), w1 = (y1 >= lob) && (y1 < hib);
            reg  [3:0]  okc, okd, oke, okf;       // {p11, p10, p01, p00}
            reg         waitc, missc;
            reg  [11:0] needc;
            reg  [LOGN-1:0] rrow;
            reg  [AW-1:0]   rcol;
            always @(posedge clk) if (fe) begin
                x0 <= {ix[12], ix}; x1 <= {ix[12], ix} + 14'sd1;
                y0 <= {iy[12], iy}; y1 <= {iy[12], iy} + 14'sd1;
                fxb <= sa[2*c][4:0]; fyb <= sa[2*c+1][4:0];
                okc <= {i1 && w1 && c1, i1 && w1 && c0, i0 && w0 && c1, i0 && w0 && c0};
                waitc <= (i0 && w0) || (i1 && w1);
                missc <= (c0 || c1) && ((i0 && !w0) || (i1 && !w1));
                needc <= (i1 && w1) ? y1[11:0] : y0[11:0];
                rrow <= y0[LOGN-1:0]; rcol <= x0[AW-1:0];
                fxc <= fxb; fyc <= fyb;
            end
            assign go_l[c]   = !waitc || (needc < wy);
            assign miss_l[c] = missc;

            wire [31:0] quad;
            rect_line_buf #(.LOGN(LOGN), .AW(AW)) u_lb (
                .clk(clk), .we(lb_we), .wrow(wy[LOGN-1:0]), .wcol(wx[AW-1:0]),
                .wpix(pad ? 8'd0 : hd[c*8 +: 8]),
                .en(ce), .rrow(rrow), .rcol(rcol), .quad(quad));

            // d: bank data, e: block mux, f: quad, h: masked quad, i: two horizontal lerps, p: product, o: result
            reg  [7:0] h00, h01, h10, h11;
            reg  signed [14:0] top, bot;          // 0..8160
            wire signed [8:0]  dt = $signed({1'b0, h01}) - $signed({1'b0, h00});
            wire signed [8:0]  db = $signed({1'b0, h11}) - $signed({1'b0, h10});
            wire signed [14:0] dv = bot - top;
            wire signed [14:0] pt = {{6{dt[8]}}, dt} * {10'd0, fxh};      // full-width products
            wire signed [14:0] pb = {{6{db[8]}}, db} * {10'd0, fxh};
            wire signed [19:0] pv = {{5{dv[14]}}, dv} * {15'd0, fyi};
            reg  signed [19:0] pvq;
            reg  signed [14:0] topq;
            wire signed [19:0] acc = $signed({topq, 5'd0}) + pvq + 20'sd512;
            reg  [7:0] pr;
            always @(posedge clk) if (ce) begin
                okd <= okc; fxd <= fxc; fyd <= fyc;
                oke <= okd; fxe <= fxd; fye <= fyd;
                okf <= oke; fxf <= fxe; fyf <= fye;
                h00 <= okf[0] ? quad[7:0]   : 8'd0;
                h01 <= okf[1] ? quad[15:8]  : 8'd0;
                h10 <= okf[2] ? quad[23:16] : 8'd0;
                h11 <= okf[3] ? quad[31:24] : 8'd0;
                fxh <= fxf; fyh <= fyf;
                top <= $signed({2'b00, h00, 5'd0}) + pt;
                bot <= $signed({2'b00, h10, 5'd0}) + pb;
                fyi <= fyh;
                pvq <= pv; topq <= top;
                pr  <= acc[17:10];
            end
            assign po[c] = pr;
        end
    endgenerate

    // ---------------- output ----------------
    reg  [6:0] vp;                                // valid of stages d, e, f, h, i, p, o
    reg  [1:0] fp [0:6];
    integer j;
    always @(posedge clk) begin
        if (rst) vp <= 7'd0;
        else if (ce) vp <= {vp[5:0], vc && go};
        if (ce) begin
            fp[0] <= fc;
            for (j = 1; j < 7; j = j + 1) fp[j] <= fp[j-1];
        end
    end
    axis_fifo2 #(.DW(18)) u_out (
        .clk(clk), .rst(rst), .push(ce && vp[6]), .din({fp[6], po[1], po[0]}), .room(ce),
        .valid(m_tvalid), .pop(m_tready), .dout({m_tuser, m_tlast, m_tdata}));

`ifdef SIM_ASSERT
    // Line-buffer shadow model: every used neighbour must come from a location that was written by
    // exactly that row of the current frame.
    integer tag [0:(1<<(LOGN+AW))-1];
    integer frame_no;
    longint n_reads, n_viol;
    integer q;
    initial begin
        frame_no = 0; n_reads = 0; n_viol = 0;
        for (q = 0; q < (1 << (LOGN + AW)); q = q + 1) tag[q] = -1;
    end
    always @(posedge clk) begin
        if (start) frame_no <= frame_no + 1;
        if (lb_we) tag[{wy[LOGN-1:0], wx[AW-1:0]}] <= frame_no * 4096 + {20'd0, wy};
    end
    generate
        for (c = 0; c < 2; c = c + 1) begin : shadow
            integer n;
            reg [LOGN-1:0] r;
            reg [AW-1:0]   cc;
            reg [11:0]     er;
            reg signed [13:0] y0c;
            always @(posedge clk) begin
                if (fe) y0c <= lane[c].y0;
                if (issue) for (n = 0; n < 4; n = n + 1) if (lane[c].okc[n]) begin
                    r  = lane[c].rrow + LOGN'(n >> 1);
                    cc = lane[c].rcol + AW'(n & 1);
                    er = y0c[11:0] + 12'(n >> 1);
                    n_reads = n_reads + 1;
                    if (tag[{r, cc}] != frame_no * 4096 + {20'd0, er}) begin
                        n_viol = n_viol + 1;
                        if (n_viol < 10) $display("SHADOW_VIOLATION rect lane%0d row=%0d tag=%0d", c, er, tag[{r, cc}]);
                    end
                end
            end
        end
    endgenerate
    final $display("SHADOW rect reads=%0d violations=%0d", n_reads, n_viol);
`endif
endmodule
