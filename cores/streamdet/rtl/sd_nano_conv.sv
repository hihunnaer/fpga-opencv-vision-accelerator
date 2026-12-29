// sd_nano_conv -- tap-serial streaming convolution (+ optional fused 2x2 / 4x4 max pool) for the
// iCE40 UP5K nano variant (docs/nano.md).
//
// Same function and stream interface as sd_conv3x3 (K = 3, zero pad 1, stride 1) / sd_conv1x1
// (K = 1) followed by POOL x sd_maxpool2: output = maxpool^POOL(requant(sum_{ci,ky,kx} w*x + bias))
// per output channel (contract §2), but with ONE int4 x uint8 multiplier: every conv output pixel
// takes NSTEP = COUT*CIN*K*K clocks (one MAC per clock) plus a short pipeline drain. Built for
// "heavy folding" on a device without LUT-RAM where the full engine (window registers,
// PE x SIMD x 9 multipliers, adder trees) and wide-shallow line/pool buffers do not fit.
//
// Reused building blocks: sd_ram_sdp (row slots, pool line), sd_rom (weights, q-params),
// sd_conv_mul4x8, sd_conv_requant (5-stage requant, optional constant shift / 16-bit split).
//
// Step order (one step per clock): co (outer), ci, ky, kx (inner) == flat index of w[co,ci,ky,kx]
// == weight ROM address (romfmt.write_weight_rom_serial: one 4-bit weight per word).
//
// K = 3 line memories: 4 row slots (global row g in slot g mod 4; sd_conv3x3 needs 3 + a column
// queue, here a 4th row makes W = 2 work without one), each BYTE
// wide (address {column, ci}: one 512x8 EBR for MAX_W*CIN <= 512). An accepted input pixel vector
// is written byte by byte (CIN clocks) straight from s_data, which the producer holds stable
// while s_valid = 1 (AXI rule; s_ready rises with the last byte). Every step reads byte
// {c+kx-1, ci} of all four slots; S1 selects row r-1+ky and applies the zero-padding mask.
// D = #pixels completely written - #conv pixels whose reads are complete:
//   conv pixel (r,c) may start iff D >= W+2 (c < W-1) / W+1 (c = W-1) -- input (r+1, c+1) written
//                               iff D >= 2   / 1    for the last row of a frame (bottom = padding)
//   input pixel write     iff D <= 3W-2 at its 1st byte -- the last reader of the overwritten
//                              entry (row g-4) is conv pixel (g-3, c+1), whose reads are complete
//   W >= 2 => the writer can always reach W+2 <= 3W-2: no deadlock (also W = 2, H = 2).
// K = 1: s_data itself is read (byte ci); s_ready = the pixel's last step (handshake = release).
//
// Fused pool (POOL = 1: 2x2, 2: 4x4, stride = size): a byte-wide pool line (MAX_W/P x COUT) keeps
// the running maximum of the current block row; result y of conv pixel (r,c), channel co:
//   (r%P, c%P) == (0, 0)      : line[c/P][co] = y
//   otherwise                 : line[c/P][co] = max(line, y)
//   (r%P, c%P) == (P-1, P-1)  : output byte co of pooled pixel (r/P, c/P) = max(line, y)
// (= sd_maxpool2 applied POOL times: max is associative; contract §2). Read-modify-write takes two
// clocks; results of one pixel are CIN*K*K >= 3 clocks apart (elaboration check).
//
// One conv pixel at a time: a pixel starts only when the previous one has finished (all results
// written) and no output is waiting (m_valid = 0, or popped in this clock).
// Clocks per conv pixel <= NSTEP + 14 (generator checks this against the layer's pixel interval).
// Pipeline: S0 step issue (RAM/ROM read) -> S1 select + mask -> S2 product -> S3 accumulate
// (+bias, q-ROM) -> requant (5) -> [pool RMW (2)] -> output register byte co. m_valid and
// s_ready are registers.
`default_nettype none
module sd_nano_conv #(
    parameter int K        = 3,
    parameter int CIN      = 4,
    parameter int COUT     = 8,
    parameter int POOL     = 0,
    parameter int MAX_W    = 32,
    parameter int OUT_KIND = 0,
    parameter     W_FILE   = "",
    parameter     Q_FILE   = "",
    parameter int BIASW    = 32,
    parameter int RQ_LOW   = 16,
    parameter int RQ_SHIFT = 0,
    parameter int OBITS    = (OUT_KIND == 0) ? 8 : 16
) (
    input  wire                   clk,
    input  wire                   rst_n,
    input  wire [10:0]            cfg_w,      // this layer's input (= conv) W, H
    input  wire [10:0]            cfg_h,
    input  wire                   s_valid,
    output wire                   s_ready,
    input  wire [CIN*8-1:0]       s_data,
    input  wire                   s_sof,
    input  wire                   s_eol,
    output reg                    m_valid,
    input  wire                   m_ready,
    output wire [COUT*OBITS-1:0]  m_data,
    output reg                    m_sof,
    output reg                    m_eol
);
    localparam int KK    = K * K;
    localparam int NSTEP = COUT * CIN * KK;
    localparam int SW    = (NSTEP > 1) ? $clog2(NSTEP) : 1;
    localparam int CIW   = (CIN > 1) ? $clog2(CIN) : 1;
    localparam int COW   = (COUT > 1) ? $clog2(COUT) : 1;
    localparam int AW    = (MAX_W > 1) ? $clog2(MAX_W) : 1;
    localparam int LAW   = (CIN > 1) ? AW + CIW : AW;           // line memory address {col, ci}
    localparam int DCW   = $clog2(3 * MAX_W + 1) + 1;
    localparam int P     = 1 << POOL;
    localparam int PCW   = (MAX_W / P > 1) ? $clog2(MAX_W / P) : 1;
    localparam int PAW   = (COUT > 1) ? PCW + COW : PCW;         // pool line address {col/P, co}
    localparam int PB    = (POOL > 0) ? POOL : 1;
    localparam int SUMB  = $clog2(KK * CIN * 8 * 255 + 1) + 1;
    localparam int ACCW  = ((SUMB > BIASW) ? SUMB : BIASW) + 1;
    localparam int RQL   = 5;

    generate
        if (K != 1 && K != 3)             begin : g_err_k    sd_nano_conv_ERROR_K_must_be_1_or_3 u_err(); end
        if (NSTEP < 2)                    begin : g_err_ns   sd_nano_conv_ERROR_NSTEP_lt_2 u_err(); end
        if ((1 << CIW) != CIN && CIN > 1) begin : g_err_ci   sd_nano_conv_ERROR_CIN_pow2 u_err(); end
        if ((1 << COW) != COUT && COUT > 1 && POOL > 0)
                                          begin : g_err_co   sd_nano_conv_ERROR_COUT_pow2 u_err(); end
        if (POOL > 0 && (OUT_KIND != 0 || CIN * KK < 3))
                                          begin : g_err_pl   sd_nano_conv_ERROR_pool u_err(); end
        if (ACCW - RQ_LOW < 1)            begin : g_err_rql  sd_nano_conv_ERROR_RQ_LOW_too_wide u_err(); end
        if (ACCW - RQ_LOW > 18)           begin : g_err_accw sd_nano_conv_ERROR_ACCW_too_wide u_err(); end
    endgenerate

    wire [AW-1:0] wm1 = AW'(cfg_w - 11'd1);
    wire [10:0]   hm1 = cfg_h - 11'd1;

    // ------------------------------------------------------------------ conv position + step state
    reg [AW-1:0]  cc;            // conv pixel column / row of the current (or next) pixel
    reg [10:0]    cr;
    reg           active;        // from pixel start until its last result is written
    reg           stepping;      // steps being issued
    reg [SW-1:0]  wa;            // flat step index = weight ROM address
    reg [COW-1:0] co;
    reg [CIW-1:0] ci;
    reg [1:0]     ky, kx;
    wire lastc    = (cc == wm1);
    wire lastr    = (cr == hm1);
    wire lastk    = (K == 1) || (kx == 2'd2 && ky == 2'd2);
    wire lastci   = (ci == CIW'(CIN - 1));
    wire step_co_last = lastk && lastci;                  // last step of output channel co
    wire step_last    = (wa == SW'(NSTEP - 1));           // last step of the pixel
    wire step_first   = (ci == '0) && (K == 1 || (ky == 2'd0 && kx == 2'd0));
    wire px_done      = stepping && step_last;            // all reads of the pixel issued
    wire fin;                    // last result of the pixel written (below)

    // ------------------------------------------------------------------ input side
    wire          avail;
    wire          acc_in = s_valid && s_ready;             // input pixel accepted
    wire [7:0]    rd0, rd1, rd2, rd3;
    reg  [1:0]    cslot;         // slot of row cr (K = 3), mod 4
    generate
        if (K == 3) begin : g_k3
            reg [AW-1:0]  w_c;
            reg [1:0]     w_slot;
            reg [CIW-1:0] wb;                                  // byte being written
            reg [DCW-1:0] dcnt;
            // thresholds from cfg_w, registered (cfg_w is static while frames are in flight; the
            // first pixel after a size change arrives through sd_in_stage's slice, >= 2 clocks later)
            reg [DCW-1:0] lim, wp1, wp2;
            reg           rdy;
            always @(posedge clk) begin
                lim <= (DCW'(cfg_w) << 1) + DCW'(cfg_w) - DCW'(1);   // 3W-1
                wp1 <= DCW'(cfg_w) + DCW'(1);
                wp2 <= DCW'(cfg_w) + DCW'(2);
            end
            // rdy (register): a new pixel may start writing (D <= 3W-2); once its first byte is
            // written the remaining bytes follow every clock (s_valid stays 1 until s_ready)
            wire wen   = s_valid && (rdy || wb != '0);
            wire wlast = acc_in;                               // last byte written = handshake
            wire [DCW-1:0] dnext = dcnt + DCW'(wlast) - DCW'(px_done);
            if (CIN > 1) begin : g_rdy
                assign s_ready = (wb == CIW'(CIN - 1));
            end else begin : g_rdy1
                assign s_ready = rdy;
            end
            wire [DCW-1:0] need = lastr ? (lastc ? DCW'(1) : DCW'(2)) : (lastc ? wp1 : wp2);
            assign avail = (dcnt >= need);
            always @(posedge clk) begin
                if (!rst_n) begin
                    w_c    <= '0;
                    w_slot <= 2'd0;
                    wb     <= '0;
                    dcnt   <= '0;
                    rdy    <= 1'b0;
                end else begin
                    rdy    <= (dnext < lim);                   // D <= 3W-2
                    dcnt   <= dnext;
                    if (wen) begin
                        wb <= wlast ? '0 : wb + 1'b1;
                        if (wlast) begin
                            if (w_c == wm1) begin
                                w_c    <= '0;
                                w_slot <= w_slot + 2'd1;
                            end else begin
                                w_c <= w_c + 1'b1;
                            end
                        end
                    end
                end
            end
            wire [7:0]     wbyte = s_data[wb*8 +: 8];
            wire [LAW-1:0] waddr, raddr;
            wire [AW-1:0]  rcol = AW'(cc + AW'(kx) - AW'(1));
            if (CIN > 1) begin : g_a
                assign waddr = {w_c, wb};
                assign raddr = {rcol, ci};
            end else begin : g_a1
                assign waddr = w_c;
                assign raddr = rcol;
            end
            sd_ram_sdp #(.DW(8), .DEPTH(MAX_W * CIN), .AW(LAW)) u_slot0 (
                .clk(clk), .we(wen && w_slot == 2'd0), .waddr(waddr), .wdata(wbyte),
                .re(stepping), .raddr(raddr), .rdata(rd0));
            sd_ram_sdp #(.DW(8), .DEPTH(MAX_W * CIN), .AW(LAW)) u_slot1 (
                .clk(clk), .we(wen && w_slot == 2'd1), .waddr(waddr), .wdata(wbyte),
                .re(stepping), .raddr(raddr), .rdata(rd1));
            sd_ram_sdp #(.DW(8), .DEPTH(MAX_W * CIN), .AW(LAW)) u_slot2 (
                .clk(clk), .we(wen && w_slot == 2'd2), .waddr(waddr), .wdata(wbyte),
                .re(stepping), .raddr(raddr), .rdata(rd2));
            sd_ram_sdp #(.DW(8), .DEPTH(MAX_W * CIN), .AW(LAW)) u_slot3 (
                .clk(clk), .we(wen && w_slot == 2'd3), .waddr(waddr), .wdata(wbyte),
                .re(stepping), .raddr(raddr), .rdata(rd3));
        end else begin : g_k1
            assign s_ready = px_done;                          // released by its last step
            assign avail   = s_valid;
            assign rd0 = 8'd0;
            assign rd1 = 8'd0;
            assign rd2 = 8'd0;
            assign rd3 = 8'd0;
        end
    endgenerate

    // ------------------------------------------------------------------ S0: step issue
    wire start = !active && avail && (!m_valid || m_ready);
    reg  pfirst, plast;          // pool block: first / last conv pixel (pixel in flight)
    reg  psof, peol;             // output sof / eol (pooled grid)
    reg [PCW-1:0] pcol;          // pooled column
    always @(posedge clk) begin
        if (!rst_n) begin
            active   <= 1'b0;
            stepping <= 1'b0;
            wa       <= '0;
            co       <= '0;
            ci       <= '0;
            ky       <= 2'd0;
            kx       <= 2'd0;
            cc       <= '0;
            cr       <= '0;
            cslot    <= 2'd0;
        end else begin
            if (start) begin
                active   <= 1'b1;
                stepping <= 1'b1;
            end
            if (stepping) begin
                wa <= step_last ? '0 : wa + 1'b1;
                if (K == 3 && kx != 2'd2) begin
                    kx <= kx + 2'd1;
                end else begin
                    kx <= 2'd0;
                    if (K == 3 && ky != 2'd2) begin
                        ky <= ky + 2'd1;
                    end else begin
                        ky <= 2'd0;
                        if (!lastci) begin
                            ci <= ci + 1'b1;
                        end else begin
                            ci <= '0;
                            co <= step_last ? '0 : co + 1'b1;
                        end
                    end
                end
                if (step_last) begin
                    stepping <= 1'b0;
                    if (lastc) begin
                        cc    <= '0;
                        cr    <= lastr ? 11'd0 : cr + 11'd1;
                        cslot <= cslot + 2'd1;
                    end else begin
                        cc <= cc + 1'b1;
                    end
                end
            end
            if (fin) active <= 1'b0;
        end
        if (start) begin
            if (POOL == 0) begin
                pfirst <= 1'b1;
                plast  <= 1'b1;
                psof   <= (cc == '0) && (cr == '0);
            end else begin
                pfirst <= (cr[PB-1:0] == '0) && (cc[PB-1:0] == '0);
                plast  <= (&cr[PB-1:0]) && (&cc[PB-1:0]);
                psof   <= ((cr >> POOL) == '0) && ((cc >> POOL) == '0);
            end
            peol <= lastc;
            pcol <= PCW'(cc >> POOL);
        end
    end

    // ------------------------------------------------------------------ S1: select + mask
    reg            s1_v, s1_first, s1_colast, s1_pxlast, s1_mask;
    reg [1:0]      s1_sel;
    reg [COW-1:0]  s1_co;
    reg [7:0]      s1_hb;        // K = 1: input byte ci
    wire [3:0]     wq;
    sd_rom #(.DW(4), .DEPTH(NSTEP), .AW(SW), .INIT_FILE(W_FILE)) u_wrom (
        .clk(clk), .en(1'b1), .addr(wa), .rdata(wq));
    // row r-1+ky lives in slot (cslot + ky - 1) mod 4
    wire [1:0] sel0   = cslot + ky + 2'd3;
    wire mask0 = (K == 3) && (((cr == '0) && ky == 2'd0) || (lastr && ky == 2'd2) ||
                              ((cc == '0) && kx == 2'd0) || (lastc && kx == 2'd2));
    always @(posedge clk) begin
        if (!rst_n) s1_v <= 1'b0;
        else        s1_v <= stepping;
        s1_first  <= step_first;
        s1_colast <= step_co_last;
        s1_pxlast <= step_last;
        s1_mask   <= mask0;
        s1_sel    <= sel0;
        s1_co     <= co;
        s1_hb     <= (K == 1) ? s_data[ci*8 +: 8] : 8'd0;
    end
    reg [7:0] rsel;
    always @(*) begin
        case (s1_sel)
            2'd0:    rsel = rd0;
            2'd1:    rsel = rd1;
            2'd2:    rsel = rd2;
            default: rsel = rd3;
        endcase
    end
    wire [7:0] act1 = (K == 1) ? s1_hb : (s1_mask ? 8'd0 : rsel);

    // ------------------------------------------------------------------ S2: product
    reg            s2_v, s2_first, s2_colast, s2_pxlast;
    reg [COW-1:0]  s2_co;
    reg [7:0]      s2_act;
    reg [3:0]      s2_w;
    always @(posedge clk) begin
        if (!rst_n) s2_v <= 1'b0;
        else        s2_v <= s1_v;
        s2_first  <= s1_first;
        s2_colast <= s1_colast;
        s2_pxlast <= s1_pxlast;
        s2_co     <= s1_co;
        s2_act    <= act1;
        s2_w      <= wq;
    end
    wire signed [11:0] prod;
    sd_conv_mul4x8 u_mul (.w(s2_w), .x(s2_act), .p(prod));

    // ------------------------------------------------------------------ S3: accumulate (+bias)
    reg                   s3_v, s3_first, s3_colast, s3_pxlast;
    reg [COW-1:0]         s3_co;
    reg signed [11:0]     s3_p;
    wire [63:0]           q;
    sd_rom #(.DW(64), .DEPTH(COUT), .AW(COW), .INIT_FILE(Q_FILE)) u_qrom (
        .clk(clk), .en(1'b1), .addr(s2_co), .rdata(q));
    always @(posedge clk) begin
        if (!rst_n) s3_v <= 1'b0;
        else        s3_v <= s2_v;
        s3_first  <= s2_first;
        s3_colast <= s2_colast;
        s3_pxlast <= s2_pxlast;
        s3_co     <= s2_co;
        s3_p      <= prod;
    end
    reg signed [ACCW-1:0] acc;
    reg [15:0]            rq_m0;
    reg [5:0]             rq_sm1;
    reg                   a_v, a_pxlast;
    reg [COW-1:0]         a_co;
    wire signed [ACCW-1:0] base = s3_first ? ACCW'($signed(q[63:32])) : acc;
    wire unused_q = &{1'b0, q[15:6]};       // reserved q-ROM bits (romfmt)
    always @(posedge clk) begin
        if (s3_v) acc <= base + ACCW'(s3_p);
        if (s3_v && s3_colast) begin
            rq_m0  <= q[31:16];
            rq_sm1 <= q[5:0] - 6'd1;
        end
        if (!rst_n) a_v <= 1'b0;
        else        a_v <= s3_v && s3_colast;
        a_co     <= s3_co;
        a_pxlast <= s3_pxlast;
    end

    // ------------------------------------------------------------------ requant
    wire [OBITS-1:0] y;
    sd_conv_requant #(.ACCW(ACCW), .OUT_KIND(OUT_KIND), .OBITS(OBITS), .LOW(RQ_LOW), .SHIFT(RQ_SHIFT)) u_rq (
        .clk(clk), .acc(acc), .m0(rq_m0), .sm1(rq_sm1), .y(y));
    // control delay {pxlast, co, v} over the requant latency
    localparam int RCW = COW + 2;
    reg [RQL*RCW-1:0] rcv;
    always @(posedge clk) begin
        if (!rst_n) rcv <= '0;
        else        rcv <= {rcv[0 +: (RQL-1)*RCW], {a_pxlast, a_co, a_v}};
    end
    wire [RCW-1:0] rco       = rcv[(RQL-1)*RCW +: RCW];
    wire           rq_v      = rco[0];
    wire [COW-1:0] rq_co     = rco[1 +: COW];
    wire           rq_pxlast = rco[COW+1];

    // ------------------------------------------------------------------ [pool] -> output register
    reg  [COUT*OBITS-1:0] obuf;
    assign m_data = obuf;
    wire             ow_v;       // write output byte
    wire [COW-1:0]   ow_co;
    wire [OBITS-1:0] ow_d;
    wire             ow_px;      // with the last channel of an output pixel
    generate
        if (POOL == 0) begin : g_np
            assign ow_v  = rq_v;
            assign ow_co = rq_co;
            assign ow_d  = y;
            assign ow_px = rq_v && rq_pxlast;
            assign fin   = rq_v && rq_pxlast;
            wire unused_np = &{1'b0, pfirst, plast, pcol};
        end else begin : g_pl
            // clock 1 (rq_v): read line[pcol][co], hold y; clock 2: write max, output if block last
            reg            p_v, p_px;
            reg [COW-1:0]  p_co;
            reg [7:0]      p_y;
            wire [7:0]     lq;
            wire [7:0]     mx = (pfirst || p_y > lq) ? p_y : lq;
            wire [PAW-1:0] ra, wa2;
            if (COUT > 1) begin : g_pa
                assign ra  = {pcol, rq_co};
                assign wa2 = {pcol, p_co};
            end else begin : g_pa1
                assign ra  = pcol;
                assign wa2 = pcol;
            end
            sd_ram_sdp #(.DW(8), .DEPTH((MAX_W / P) * COUT), .AW(PAW)) u_pline (
                .clk(clk), .we(p_v), .waddr(wa2), .wdata(mx), .re(rq_v), .raddr(ra), .rdata(lq));
            always @(posedge clk) begin
                if (!rst_n) p_v <= 1'b0;
                else        p_v <= rq_v;
                p_co <= rq_co;
                p_y  <= y[7:0];
                p_px <= rq_pxlast;
            end
            assign ow_v  = p_v && plast;
            assign ow_co = p_co;
            assign ow_d  = OBITS'(mx);
            assign ow_px = p_v && p_px && plast;
            assign fin   = p_v && p_px;
        end
    endgenerate

    genvar go;
    generate
        for (go = 0; go < COUT; go = go + 1) begin : g_ob
            always @(posedge clk) if (ow_v && ow_co == COW'(go)) obuf[go*OBITS +: OBITS] <= ow_d;
        end
    endgenerate
    always @(posedge clk) begin
        if (!rst_n) begin
            m_valid <= 1'b0;
            m_sof   <= 1'b0;
            m_eol   <= 1'b0;
        end else begin
            if (m_valid && m_ready) m_valid <= 1'b0;
            if (ow_px) begin
                m_valid <= 1'b1;
                m_sof   <= psof;
                m_eol   <= peol;
            end
        end
    end

`ifndef SYNTHESIS
    reg [AW-1:0] a_c;
    reg [10:0]   a_r;
    always @(posedge clk) begin
        if (!rst_n) begin
            a_c <= '0;
            a_r <= '0;
        end else begin
            if (acc_in) begin
                assert (s_sof == (a_c == '0 && a_r == '0)) else $error("sd_nano_conv: s_sof mismatch");
                assert (s_eol == (a_c == wm1))              else $error("sd_nano_conv: s_eol mismatch");
                if (a_c == wm1) begin
                    a_c <= '0;
                    a_r <= (a_r == hm1) ? 11'd0 : a_r + 11'd1;
                end else begin
                    a_c <= a_c + 1'b1;
                end
            end
            assert (!(ow_v && m_valid)) else $error("sd_nano_conv: output register written while valid");
            assert (K == 1 || (cfg_w >= 11'd2 && cfg_h >= 11'd2 && cfg_w <= 11'(MAX_W)))
                else $error("sd_nano_conv: bad cfg");
            assert (POOL == 0 || (cfg_w[PB-1:0] == '0 && cfg_h[PB-1:0] == '0))
                else $error("sd_nano_conv: W/H not divisible by the pool size");
        end
    end
`endif
endmodule
`default_nettype wire
