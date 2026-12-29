// sd_conv_core -- folded MAC engine + requant + output gather/FIFO shared by sd_conv3x3 and
// sd_conv1x1 (see docs/conv_engine.md).
//
// Front-end handshake (pixel level):
//   px_avail  : the front-end can supply the window of the next output pixel now
//               (must not depend on px_start).
//   px_start  : = px_avail & core free & output credit. On this clock edge the front-end loads
//               `win` with that pixel's window; `win` must then stay stable until the next
//               px_start (it is read from the cycle after px_start onwards).
//   win       : KK taps x CIN channels, byte (ci*KK + t) at win[(ci*KK+t)*8 +: 8]
//               (t = ky*3+kx), so SIMD group sg is the contiguous slice win[sg*GW +: GW].
//
// Fold step k = 0..FOLD-1 of a pixel: pg = k / NSG (outer), sg = k % NSG (inner); weight ROM
// address = k = pg*NSG + sg (romfmt.py). One step issues per clock, back-to-back across pixel
// boundaries (zero bubbles for FOLD >= 2).
//
// Pipeline (stage index relative to the step register S1 = 0):
//   0       S1  : weight ROM read issued (addr = k), SIMD-group activation select -> act_r
//   1       S2  : PE*SIMD*KK int4 x uint8 products (LUT shift-add) -> product registers
//   2..A    tree: per-PE adder tree (sd_conv_dot), NT register stages, A = 2 + NT
//   A       acc : acc = (first ? bias : acc) + tree  (ACCW bits, exact), q-ROM read for bias
//   A+1..A+5    : requant (5 stages)
//   A+6         : gather register G (COUT*OBITS) slice pg written
//   A+7         : output FIFO write (LUT-RAM, ODEPTH entries)
//   A+8..       : FIFO read -> m_valid (registered read; m_valid is a register)
// The pipeline after S1 is free running; output space is reserved by a credit counter at
// px_start (pixels started - pixels popped < ODEPTH), so nothing ever has to stall.
`default_nettype none
module sd_conv_core #(
    parameter int KK       = 9,
    parameter int CIN      = 8,
    parameter int COUT     = 16,
    parameter int SIMD     = 8,
    parameter int PE       = 1,
    parameter int OUT_KIND = 0,
    parameter     W_FILE   = "",
    parameter     Q_FILE   = "",
    parameter int ODEPTH   = 16,
    parameter int LPS      = 2,
    parameter int OBITS    = (OUT_KIND == 0) ? 8 : 16,
    // nano (docs/nano.md): BIASW = bits of the q-ROM bias actually used (the generator checks that
    // every bias fits), RQ_LOW = requant product split. Defaults = the original 32 / 17.
    parameter int BIASW    = 32,
    parameter int RQ_LOW   = 17,
    parameter int OSTYLE   = 2,       // output FIFO sd_ram_sdp STYLE (2 = LUT-RAM; 0 = tool choice, iCE40)
    parameter int RQ_SHIFT = 0        // 0: per-channel shift from the q-ROM; else constant (generator-checked)
) (
    input  wire                    clk,
    input  wire                    rst_n,
    input  wire                    px_avail,
    input  wire                    px_sof,
    input  wire                    px_eol,
    output wire                    px_start,
    input  wire [KK*CIN*8-1:0]     win,
    output reg                     m_valid,
    input  wire                    m_ready,
    output wire [COUT*OBITS-1:0]   m_data,
    output wire                    m_sof,
    output wire                    m_eol
);
    // ------------------------------------------------------------------ derived parameters
    localparam int NSG    = CIN / SIMD;              // SIMD groups (inner fold loop)
    localparam int NPG    = COUT / PE;               // PE groups   (outer fold loop)
    localparam int FOLD   = NSG * NPG;
    localparam int LGNSG  = (NSG > 1) ? $clog2(NSG) : 0;
    localparam int KW     = (FOLD > 1) ? $clog2(FOLD) : 1;
    localparam int PGW    = (NPG > 1) ? $clog2(NPG) : 1;
    localparam int QAW    = (COUT > 1) ? $clog2(COUT) : 1;
    localparam int GW     = SIMD * KK * 8;           // activation bits per SIMD group
    localparam int N0     = SIMD * KK;               // products per PE lane per step
    localparam int WWID   = PE * SIMD * KK * 4;      // weight ROM word
    localparam int TL     = (N0 > 1) ? $clog2(N0) : 0;
    localparam int TWID   = 12 + TL;                 // dot-product output width
    localparam int NT     = (TL + LPS - 1) / LPS;    // tree register stages
    localparam int A      = 2 + NT;                  // accumulator stage
    // |sum w*x| <= KK*CIN*8*255 ; bias is int32 (BIASW) -> acc+bias needs max(BIASW, ...) + 1 bits.
    localparam int SUMB   = $clog2(KK * CIN * 8 * 255 + 1) + 1;
    localparam int ACCW   = ((SUMB > BIASW) ? SUMB : BIASW) + 1;
    localparam int OVW    = COUT * OBITS;
    localparam int FW     = OVW + 2;                 // FIFO word {sof, eol, data}
    localparam int OAW    = $clog2(ODEPTH);
    localparam int CRW    = $clog2(ODEPTH + 1) + 1;
    localparam int RQL    = 5;                       // requant latency

    // ------------------------------------------------------------------ elaboration checks
    generate
        if (FOLD < 2)                       begin : g_err_fold  sd_conv_ERROR_fold_must_be_at_least_2 u_err(); end
        if (CIN % SIMD != 0)                begin : g_err_simd  sd_conv_ERROR_SIMD_must_divide_CIN u_err(); end
        if (COUT % PE != 0)                 begin : g_err_pe    sd_conv_ERROR_PE_must_divide_COUT u_err(); end
        if ((1 << LGNSG) != NSG)            begin : g_err_nsg   sd_conv_ERROR_CIN_over_SIMD_must_be_pow2 u_err(); end
        if ((1 << OAW) != ODEPTH)           begin : g_err_od    sd_conv_ERROR_ODEPTH_must_be_pow2 u_err(); end
        if (ACCW - RQ_LOW > 18)             begin : g_err_accw  sd_conv_ERROR_ACCW_too_wide u_err(); end
        if (ACCW - RQ_LOW < 1)              begin : g_err_rql   sd_conv_ERROR_RQ_LOW_too_wide u_err(); end
    endgenerate

    // ------------------------------------------------------------------ S0: issue
    reg            s1_v;
    reg [KW-1:0]   s1_k;
    reg            s1_sof, s1_eol;
    reg [CRW-1:0]  outst;                            // pixels started and not yet popped

    wire s1_lastk  = (s1_k == KW'(FOLD - 1));
    wire can_start = !s1_v || s1_lastk;
    wire credit_ok = (outst < CRW'(ODEPTH));
    assign px_start = px_avail && can_start && credit_ok;

    always @(posedge clk) begin
        if (!rst_n) begin
            s1_v   <= 1'b0;
            s1_k   <= '0;
            s1_sof <= 1'b0;
            s1_eol <= 1'b0;
        end else if (s1_v && !s1_lastk) begin
            s1_k <= s1_k + 1'b1;
        end else if (px_start) begin
            s1_v   <= 1'b1;
            s1_k   <= '0;
            s1_sof <= px_sof;
            s1_eol <= px_eol;
        end else begin
            s1_v <= 1'b0;
        end
    end

    wire m_pop = m_valid && m_ready;
    always @(posedge clk) begin
        if (!rst_n) outst <= '0;
        else        outst <= outst + CRW'(px_start) - CRW'(m_pop);
    end

    // ------------------------------------------------------------------ control delay line
    // ctl = {eol, sof, pxlast, pg, last, first, v}
    localparam int CTW = 6 + PGW;
    wire [LGNSG:0]  s1_sg_w = (LGNSG + 1)'(s1_k & KW'(NSG - 1));
    wire [PGW-1:0]  s1_pg_w = PGW'(s1_k >> LGNSG);
    wire [CTW-1:0]  ctl0 = {s1_eol, s1_sof, s1_lastk, s1_pg_w,
                            (s1_sg_w == (LGNSG + 1)'(NSG - 1)), (s1_sg_w == '0), s1_v};
    // cdv[(i-1)*CTW +: CTW] = control word at stage i (i = 1..A)
    reg  [A*CTW-1:0] cdv;
    always @(posedge clk) begin
        if (!rst_n) cdv <= '0;
        else        cdv <= {cdv[0 +: (A-1)*CTW], ctl0};
    end
    wire [CTW-1:0] ctlA   = cdv[(A-1)*CTW +: CTW];
    wire           a_v     = ctlA[0];
    wire           a_first = ctlA[1];
    wire           a_last  = ctlA[2];
    wire [PGW-1:0] a_pg    = ctlA[3 +: PGW];
    wire           a_pxl   = ctlA[3 + PGW];
    wire           a_sof   = ctlA[4 + PGW];
    wire           a_eol   = ctlA[5 + PGW];
    wire [PGW-1:0] am1_pg  = cdv[(A-2)*CTW + 3 +: PGW];   // stage A-1 (A >= 2)

    // ------------------------------------------------------------------ S1: ROM + act select
    wire [WWID-1:0] wrd;
    sd_rom #(.DW(WWID), .DEPTH(FOLD), .AW(KW), .INIT_FILE(W_FILE)) u_wrom (
        .clk(clk), .en(1'b1), .addr(s1_k), .rdata(wrd));

    // NSG:1 AND-OR multiplexer (an indexed part-select win[sg*GW +: GW] makes yosys build a
    // generic barrel shifter over the whole window when GW is not a power of two).
    reg [GW-1:0] act_sel, act_r;
    integer gi;
    always @(*) begin
        act_sel = '0;
        for (gi = 0; gi < NSG; gi = gi + 1)
            if (s1_sg_w == (LGNSG + 1)'(gi)) act_sel = act_sel | win[gi*GW +: GW];
    end
    always @(posedge clk) act_r <= act_sel;

    // ------------------------------------------------------------------ S2..A-1: products + tree
    // ------------------------------------------------------------------ A: acc, requant
    genvar gp;
    wire [PE*OBITS-1:0] yv;                          // requant outputs, lane pe at [pe*OBITS]
    generate
        for (gp = 0; gp < PE; gp = gp + 1) begin : g_lane
            wire [TWID-1:0] tsum;
            sd_conv_dot #(.N(N0), .LPS(LPS)) u_dot (
                .clk(clk), .w(wrd[gp*N0*4 +: N0*4]), .x(act_r), .out(tsum));

            // q-param ROM: {bias[63:32], M0[31:16], shift[5:0]}, address = co = pg*PE + pe
            wire [63:0] q;
            wire [QAW-1:0] qaddr = QAW'(am1_pg * PE + gp);
            sd_rom #(.DW(64), .DEPTH(COUT), .AW(QAW), .INIT_FILE(Q_FILE)) u_qrom (
                .clk(clk), .en(1'b1), .addr(qaddr), .rdata(q));

            reg signed [ACCW-1:0] acc;
            reg [15:0] rq_m0;
            reg [5:0]  rq_sm1;
            wire signed [ACCW-1:0] base = a_first ? ACCW'($signed(q[63:32])) : acc;
            always @(posedge clk) begin
                if (a_v) acc <= base + ACCW'($signed(tsum));
                if (a_v && a_last) begin
                    rq_m0  <= q[31:16];
                    rq_sm1 <= q[5:0] - 6'd1;
                end
            end

            sd_conv_requant #(.ACCW(ACCW), .OUT_KIND(OUT_KIND), .OBITS(OBITS), .LOW(RQ_LOW), .SHIFT(RQ_SHIFT)) u_rq (
                .clk(clk), .acc(acc), .m0(rq_m0), .sm1(rq_sm1), .y(yv[gp*OBITS +: OBITS]));
        end
    endgenerate

    // requant control: {eol, sof, pxlast, pg, v}, valid at requant input (A+1) .. output (A+6)
    localparam int RCW = 4 + PGW;
    // rcv[i*RCW +: RCW] = requant control at requant stage i (i = 0..RQL)
    reg [(RQL+1)*RCW-1:0] rcv;
    always @(posedge clk) begin
        if (!rst_n) rcv <= '0;
        else        rcv <= {rcv[0 +: RQL*RCW], {a_eol, a_sof, a_pxl, a_pg, a_v && a_last}};
    end
    wire [RCW-1:0] rco    = rcv[RQL*RCW +: RCW];
    wire           g_v    = rco[0];
    wire [PGW-1:0] g_pg   = rco[1 +: PGW];
    wire           g_pxl  = rco[1 + PGW];
    wire           g_sof  = rco[2 + PGW];
    wire           g_eol  = rco[3 + PGW];

    // ------------------------------------------------------------------ gather
    reg [OVW-1:0] gbuf;
    reg           g_done, g_dsof, g_deol;
    genvar gg;
    generate
        for (gg = 0; gg < NPG; gg = gg + 1) begin : g_gather
            always @(posedge clk) begin
                if (g_v && (g_pg == PGW'(gg))) gbuf[gg*PE*OBITS +: PE*OBITS] <= yv;
            end
        end
    endgenerate
    always @(posedge clk) begin
        if (!rst_n) begin
            g_done <= 1'b0;
            g_dsof <= 1'b0;
            g_deol <= 1'b0;
        end else begin
            g_done <= g_v && g_pxl;
            g_dsof <= g_sof;
            g_deol <= g_eol;
        end
    end

    // ------------------------------------------------------------------ output FIFO
    reg  [OAW:0]  wp, rp;
    wire [FW-1:0] fdout;
    wire          f_nonempty = (wp != rp);
    wire          f_re       = f_nonempty && (!m_valid || m_ready);
    sd_ram_sdp #(.DW(FW), .DEPTH(ODEPTH), .AW(OAW), .STYLE(OSTYLE)) u_ofifo (
        .clk(clk), .we(g_done), .waddr(wp[OAW-1:0]), .wdata({g_dsof, g_deol, gbuf}),
        .re(f_re), .raddr(rp[OAW-1:0]), .rdata(fdout));
    always @(posedge clk) begin
        if (!rst_n) begin
            wp      <= '0;
            rp      <= '0;
            m_valid <= 1'b0;
        end else begin
            if (g_done) wp <= wp + 1'b1;
            if (f_re)   rp <= rp + 1'b1;
            m_valid <= f_re || (m_valid && !m_ready);
        end
    end
    assign m_data = fdout[OVW-1:0];
    assign m_eol  = fdout[OVW];
    assign m_sof  = fdout[OVW+1];

`ifndef SYNTHESIS
    always @(posedge clk) begin
        if (rst_n) begin
            assert (!(g_done && (wp - rp) == (OAW+1)'(ODEPTH))) else $error("sd_conv_core: output FIFO overflow");
            assert (outst <= CRW'(ODEPTH)) else $error("sd_conv_core: credit overflow");
        end
    end
`endif
endmodule
`default_nettype wire
