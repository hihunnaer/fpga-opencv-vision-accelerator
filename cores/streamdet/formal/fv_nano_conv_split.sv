// fv_nano_conv_split -- v2.5 decomposition of proof N2 (rtl/sd_nano_conv.sv against contract §2) into
// a datapath part and a control / output part (SymbiYosys, docs/formal.md "v2.5").
//
// Why: the v2.3 whole-frame proof (fv_nano_conv.sv) compares the DUT's requant (a 16x16 split multiplier
// fed by the q-ROM register) with the reference's direct product; equivalence of two different multiplier
// structures is what SAT solvers are worst at, and the COUT 2 / larger-frame tasks gave no result in 90 min.
// Here the requant lane is taken out and proven on its own (formal/fv_requant.sv, proof N2-rq), and the
// engine is cut at the requant input / output:
//
//   FV_ACC  (N2-acc): every accumulator event (dut.a_v: the complete acc + bias of output channel a_co of
//           one conv pixel, the value the requant lane reads in that clock) of the tagged frame equals the
//           contract's acc + bias for (co, r, c), with the M0 / shift of channel co at the requant inputs
//           (dut.rq_m0 / rq_sm1), and is not computed before the inputs it needs were accepted. For EVERY
//           frame: events in channel / raster order, at most 3 frames in flight, never before the frame
//           started. The requant output (dut.y) is a cut point (free), so the multiplier is not in the model.
//   FV_OUT  (N2-out): the requant output dut.y is a cut point: a FREE byte every clock. Asserted for every
//           frame: the requant-output events (dut.rq_v / rq_co / rq_pxlast) are the accumulator events
//           delayed by exactly the lane latency 5; every output pixel equals the P x P maximum of the y
//           bytes of its block, taken in raster order of the events of the same frame, and comes only after
//           the block's last event; sof / eol follow the output raster; AXI rule on the output; output
//           frames never overtake input frames.
//
// Together with N2-rq (y(t+5) = clamp((acc(t) * M0(t) + 2^(s-1)) >>> s) for every acc / M0) this gives the
// v2.3 statement: output = maxpool(requant(acc + bias)) of the contract, for the same configurations,
// frame sizes and timing modes (bounded by the same depths). The DUT's internal signals are observed
// through the undriven obs_* wires, tied by `connect -set` in formal/nano_conv_split.sby after flatten
// (Yosys 0.33 has no hierarchical references); an undriven obs_* wire would be free, which can only make
// an assertion fail. Source rules and parameters as in fv_nano_conv.sv (same ROM files).
`default_nettype none
module fv_nano_conv_split #(
    parameter int K      = 3,
    parameter int CIN    = 1,
    parameter int COUT   = 2,
    parameter int POOL   = 0,
    parameter int SH     = 4,
    parameter int FIX_W  = 2,
    parameter int FIX_H  = 2,
    parameter     W_FILE = "nano_conv_a_w.hex",
    parameter     Q_FILE = "nano_conv_a_q.hex"
) (
    input wire              clk,
    input wire              rst_n,
    input wire              s_valid,
    input wire [CIN*8-1:0]  s_in,
    input wire              s_sof,
    input wire              s_eol,
    input wire              m_ready,
    input wire              pick
);
    localparam int MAX_W = 4;
    localparam int P     = 1 << POOL;
    localparam int OW    = FIX_W / P, OH = FIX_H / P;
    localparam int KK    = K * K;
    localparam int NW    = COUT * CIN * KK;
    localparam int NPIX  = FIX_W * FIX_H;
    localparam int COW   = (COUT > 1) ? $clog2(COUT) : 1;
    localparam int SUMB  = $clog2(KK * CIN * 8 * 255 + 1) + 1;          // = sd_nano_conv's ACCW (BIASW 16)
    localparam int ACCW  = ((SUMB > 16) ? SUMB : 16) + 1;

    wire [10:0] cfg_w = 11'(FIX_W);
    wire [10:0] cfg_h = 11'(FIX_H);

    function automatic [7:0] nval(input [2:0] b);
        case (b)
            3'd0: nval = 8'd0;   3'd1: nval = 8'd1;   3'd2: nval = 8'd2;   3'd3: nval = 8'd7;
            3'd4: nval = 8'd64;  3'd5: nval = 8'd127; 3'd6: nval = 8'd128; default: nval = 8'd255;
        endcase
    endfunction
    wire [CIN*8-1:0] s_data;
    genvar gi;
    generate
        for (gi = 0; gi < CIN; gi = gi + 1) begin : g_in
`ifdef FV_NARROW
            assign s_data[8*gi +: 8] = nval(s_in[8*gi +: 3]);
`else
            assign s_data[8*gi +: 8] = s_in[8*gi +: 8];
`endif
        end
    endgenerate

    wire                 s_ready, m_valid, m_sof, m_eol;
    wire [COUT*8-1:0]    m_data;
    sd_nano_conv #(.K(K), .CIN(CIN), .COUT(COUT), .POOL(POOL), .MAX_W(MAX_W), .OUT_KIND(0),
                   .BIASW(16), .RQ_LOW(16), .RQ_SHIFT(SH), .W_FILE(W_FILE), .Q_FILE(Q_FILE)) dut (
        .clk(clk), .rst_n(rst_n), .cfg_w(cfg_w), .cfg_h(cfg_h),
        .s_valid(s_valid), .s_ready(s_ready), .s_data(s_data), .s_sof(s_sof), .s_eol(s_eol),
        .m_valid(m_valid), .m_ready(m_ready), .m_data(m_data), .m_sof(m_sof), .m_eol(m_eol));

`ifdef FORMAL
    // ------------------------------------------------------------ observed DUT signals (connect -set)
    (* keep *) wire            obs_a_v, obs_a_px;
    (* keep *) wire [COW-1:0]  obs_a_co;
`ifdef FV_ACC
    (* keep *) wire [ACCW-1:0] obs_acc;
    (* keep *) wire [15:0]     obs_m0;
    (* keep *) wire [5:0]      obs_sm1;
`endif
`ifdef FV_OUT
    (* keep *) wire            obs_rq_v, obs_rq_px;
    (* keep *) wire [COW-1:0]  obs_rq_co;
    (* keep *) wire [7:0]      obs_y;
`endif

    reg [3:0]  wrom [0:NW-1];
    reg [63:0] qrom [0:COUT-1];
    initial begin
        $readmemh(W_FILE, wrom);
        $readmemh(Q_FILE, qrom);
    end

    reg f_past = 1'b0;
    always @(posedge clk) f_past <= 1'b1;
    always @* begin
        if (!f_past) assume (!rst_n);
`ifdef FV_EAGER
        assume (s_valid && m_ready);
`endif
    end
    always @(posedge clk)
        if (f_past && $past(rst_n) && rst_n && $past(s_valid) && !$past(s_ready)) begin
            assume (s_valid);
            assume (s_in == $past(s_in));
        end

    // ------------------------------------------------------------ input raster, frame accounting
    reg [1:0] ir, ic;
    wire in_fire  = s_valid && s_ready;
    wire in_lastc = (32'(ic) == FIX_W - 1);
    wire in_lastr = (32'(ir) == FIX_H - 1);
    wire in_start = in_fire && ir == 2'd0 && ic == 2'd0;
    always @* if (rst_n && s_valid) begin
        assume (s_sof == (ir == 2'd0 && ic == 2'd0));
        assume (s_eol == in_lastc);
    end

    // accumulator events: channel / pixel raster of the next event, frames in flight
    reg [COW-1:0] ev_co;
    reg [1:0]     ev_r, ev_c;
    reg [2:0]     afr;                                  // input frames started - acc frames finished
    wire ev_lastco = (32'(ev_co) == COUT - 1);
    wire ev_lastc  = (32'(ev_c) == FIX_W - 1);
    wire ev_lastr  = (32'(ev_r) == FIX_H - 1);
    wire a_done    = obs_a_v && ev_lastco && ev_lastc && ev_lastr;   // last acc event of a frame

    always @(posedge clk) begin
        if (!rst_n) begin
            ir <= '0; ic <= '0; ev_co <= '0; ev_r <= '0; ev_c <= '0; afr <= '0;
        end else begin
            if (in_fire) begin
                ic <= in_lastc ? 2'd0 : ic + 2'd1;
                if (in_lastc) ir <= in_lastr ? 2'd0 : ir + 2'd1;
            end
            if (obs_a_v) begin
                ev_co <= ev_lastco ? '0 : ev_co + 1'b1;
                if (ev_lastco) begin
                    ev_c <= ev_lastc ? 2'd0 : ev_c + 2'd1;
                    if (ev_lastc) ev_r <= ev_lastr ? 2'd0 : ev_r + 2'd1;
                end
            end
            afr <= afr + 3'(in_start) - 3'(a_done);
        end
    end

`ifdef FV_ACC
    // ------------------------------------------------------------ N2-acc: tagged frame, reference sums
    reg       tg_rcv, tg_act, tg_done;
    reg [2:0] tg_ahead;                                  // acc frames to finish before the tagged one
    reg [3:0] tg_nin;                                    // input pixels of the tagged frame accepted
    wire tg_start = in_start && pick && !tg_act && !tg_done;
    wire tg_now   = tg_act && tg_ahead == 3'd0;
    reg [CIN*MAX_W*MAX_W*8-1:0] frv;                     // byte (ci, r, c) at 8*((ci*MAX_W + r)*MAX_W + c)
    integer a;
    always @(posedge clk) begin
        if (in_fire && (tg_rcv || tg_start))
            for (a = 0; a < CIN; a = a + 1) frv[8*((a * MAX_W + ir) * MAX_W + ic) +: 8] <= s_data[8*a +: 8];
    end
    always @(posedge clk) begin
        if (!rst_n) begin
            tg_rcv <= 1'b0; tg_act <= 1'b0; tg_done <= 1'b0; tg_ahead <= '0; tg_nin <= '0;
        end else begin
            if (tg_start) begin
                tg_act <= 1'b1; tg_rcv <= 1'b1; tg_nin <= 4'd1;
                tg_ahead <= afr - 3'(a_done);
            end else if (tg_rcv && in_fire) begin
                tg_nin <= tg_nin + 4'd1;
            end
            if (tg_rcv && in_fire && in_lastc && in_lastr) tg_rcv <= 1'b0;
            if (a_done && tg_act) begin
                if (tg_ahead == 3'd0) begin tg_act <= 1'b0; tg_done <= 1'b1; end
                else tg_ahead <= tg_ahead - 3'd1;
            end
        end
    end

    // acc + bias of every (co, r, c) of the FIX_W x FIX_H frame (32-bit signed, exact)
    wire [COUT*NPIX*32-1:0] acc_all;
    genvar gco, gr, gc, gt;
    generate
        for (gco = 0; gco < COUT; gco = gco + 1) begin : g_co
            wire signed [31:0] bias = $signed(qrom[gco][63:32]);
            for (gr = 0; gr < FIX_H; gr = gr + 1) begin : g_r
                for (gc = 0; gc < FIX_W; gc = gc + 1) begin : g_c
                    wire signed [31:0] prod [0:CIN*KK-1];
                    for (gt = 0; gt < CIN * KK; gt = gt + 1) begin : g_t
                        localparam int CI = gt / KK;
                        localparam int KY = (gt % KK) / K;
                        localparam int KX = gt % K;
                        localparam int RR = (K == 3) ? gr - 1 + KY : gr;
                        localparam int CC = (K == 3) ? gc - 1 + KX : gc;
                        wire [3:0] wv = wrom[gco * CIN * KK + gt];
                        if (RR < 0 || RR >= FIX_H || CC < 0 || CC >= FIX_W) begin : g_pad
                            assign prod[gt] = 32'sd0;
                        end else begin : g_x
                            assign prod[gt] = $signed({{28{wv[3]}}, wv}) *
                                              $signed({24'd0, frv[8*((CI * MAX_W + RR) * MAX_W + CC) +: 8]});
                        end
                    end
                    reg signed [31:0] acc;
                    integer i;
                    always @* begin
                        acc = bias;
                        for (i = 0; i < CIN * KK; i = i + 1) acc = acc + prod[i];
                    end
                    assign acc_all[32*((gco * FIX_H + gr) * FIX_W + gc) +: 32] = acc;
                end
            end
        end
    endgenerate
`ifdef FV_SYM
    // symbolic event: only the accumulator event of one arbitrary (co, r, c) of the tagged frame is compared
    // (anyconst, so every event is covered); the reference sum is then a single fixed position
    (* anyconst *) reg [COW-1:0] sym_co;
    (* anyconst *) reg [1:0]     sym_r, sym_c;
    always @* assume (32'(sym_co) < COUT && 32'(sym_r) < FIX_H && 32'(sym_c) < FIX_W);
    wire ev_sel = (ev_co == sym_co) && (ev_r == sym_r) && (ev_c == sym_c);
    wire [31:0] ref_acc = acc_all[32*((32'(sym_co) * FIX_H + 32'(sym_r)) * FIX_W + 32'(sym_c)) +: 32];
`else
    wire ev_sel = 1'b1;
    wire [31:0] ref_acc = acc_all[32*((32'(ev_co) * FIX_H + 32'(ev_r)) * FIX_W + 32'(ev_c)) +: 32];
`endif
    wire [63:0] ref_q   = qrom[ev_co];
    // input pixels the conv pixel (ev_r, ev_c) needs: up to (r+1, c+1) for K = 3 (bottom / right = padding)
    wire [31:0] need_r  = (K == 3 && !ev_lastr) ? 32'(ev_r) + 1 : 32'(ev_r);
    wire [31:0] need_c  = (K == 3 && !ev_lastc) ? 32'(ev_c) + 1 : 32'(ev_c);
    wire [31:0] need_n  = need_r * FIX_W + need_c + 1;

`ifndef FV_REACH
    always @(posedge clk) begin
        if (f_past && rst_n) begin
            assert (afr <= 3'd3);
            if (obs_a_v) begin
                assert (afr != 3'd0);                            // never an event of a frame not started
                assert (obs_a_co == ev_co);                      // channel order
                assert (obs_a_px == ev_lastco);                  // pixel-last flag
            end
            if (obs_a_v && tg_now && ev_sel) begin
                assert ($signed({{(32 - ACCW){obs_acc[ACCW-1]}}, obs_acc}) == $signed(ref_acc));
                assert (obs_m0 == ref_q[31:16]);
                assert (obs_sm1 == ref_q[5:0] - 6'd1);
                if (tg_rcv) assert (32'(tg_nin) >= need_n);        // inputs needed already accepted
            end
            if (tg_act) assert (tg_ahead < afr);
        end
    end
`else
    always @(posedge clk)
        if (f_past && rst_n) assert (!(a_done && tg_now));   // FV_REACH_ASSERT
`endif
`endif  // FV_ACC

`ifdef FV_OUT
    // ------------------------------------------------------------ N2-out: free y, events, pooled outputs
    // accumulator events delayed by the requant latency (5)
    reg [5*(COW+2)-1:0] dv;
    always @(posedge clk) begin
        if (!rst_n) dv <= '0;
        else        dv <= {dv[0 +: 4*(COW+2)], {obs_a_px, obs_a_co, obs_a_v}};
    end
    wire          d5_v  = dv[4*(COW+2)];
    wire [COW-1:0] d5_co = dv[4*(COW+2) + 1 +: COW];
    wire          d5_px = dv[4*(COW+2) + 1 + COW];

    // requant-output events: channel / pixel raster, y bytes of the current frame
    reg [COW-1:0] rv_co;
    reg [1:0]     rv_r, rv_c;
    reg [3:0]     rq_pix;                               // pixels of the current rq frame complete
    reg [2:0]     rq_fd, ofd;                           // rq frames / output frames finished (mod 8)
    reg [COUT*NPIX*8-1:0] yv;                           // y of (co, r, c) at 8*((co*FIX_H + r)*FIX_W + c)
    wire rv_lastco = (32'(rv_co) == COUT - 1);
    wire rv_lastc  = (32'(rv_c) == FIX_W - 1);
    wire rv_lastr  = (32'(rv_r) == FIX_H - 1);

    reg [1:0] orow, ocol;
    reg [2:0] ofr;                                       // input frames started - output frames finished
    wire out_fire = m_valid && m_ready;
    wire o_lastc  = (32'(ocol) == OW - 1);
    wire o_lastr  = (32'(orow) == OH - 1);
    wire o_done   = out_fire && o_lastc && o_lastr;

    always @(posedge clk) begin
        if (!rst_n) begin
            rv_co <= '0; rv_r <= '0; rv_c <= '0; rq_pix <= '0; rq_fd <= '0; ofd <= '0;
            orow <= '0; ocol <= '0; ofr <= '0;
        end else begin
            if (obs_rq_v) begin
                rv_co <= rv_lastco ? '0 : rv_co + 1'b1;
                if (rv_lastco) begin
                    rv_c <= rv_lastc ? 2'd0 : rv_c + 2'd1;
                    if (rv_lastc) rv_r <= rv_lastr ? 2'd0 : rv_r + 2'd1;
                    if (rv_lastc && rv_lastr) begin rq_pix <= '0; rq_fd <= rq_fd + 3'd1; end
                    else rq_pix <= rq_pix + 4'd1;
                end
            end
            if (out_fire) begin
                ocol <= o_lastc ? 2'd0 : ocol + 2'd1;
                if (o_lastc) orow <= o_lastr ? 2'd0 : orow + 2'd1;
            end
            if (o_done) ofd <= ofd + 3'd1;
            ofr <= ofr + 3'(in_start) - 3'(o_done);
        end
        if (obs_rq_v) yv[8*((32'(rv_co) * FIX_H + 32'(rv_r)) * FIX_W + 32'(rv_c)) +: 8] <= obs_y;
    end

    // reference output pixel: P x P maximum of the block's y, every channel
    reg [COUT*8-1:0] ref_px;
    reg [7:0]        mx, v;
    integer co, py, px;
    always @* begin
        ref_px = '0;
        for (co = 0; co < COUT; co = co + 1) begin
            mx = 8'd0;
            for (py = 0; py < P; py = py + 1)
                for (px = 0; px < P; px = px + 1) begin
                    v = yv[8*((co * FIX_H + 32'(orow) * P + py) * FIX_W + 32'(ocol) * P + px) +: 8];
                    if (v > mx) mx = v;
                end
            ref_px[8*co +: 8] = mx;
        end
    end
    // the block's last conv pixel (raster index) must be complete in the same frame
    wire [31:0] blk_last = (32'(orow) * P + P - 1) * FIX_W + 32'(ocol) * P + P - 1;
    wire [2:0]  fdiff    = rq_fd - ofd;

`ifndef FV_REACH
    always @(posedge clk) begin
        if (f_past && rst_n) begin
            // the requant lane carries the accumulator events with latency 5 (control path)
            assert (obs_rq_v == d5_v);
            if (obs_rq_v) assert (obs_rq_co == d5_co && obs_rq_px == d5_px);
            if (obs_rq_v) assert (obs_rq_co == rv_co && obs_rq_px == rv_lastco);
            assert (ofr <= 3'd3);
            assert (fdiff <= 3'd1);
            if (out_fire) begin
                assert (ofr != 3'd0);
                assert (m_sof == (orow == 2'd0 && ocol == 2'd0));
                assert (m_eol == o_lastc);
                // block complete in this frame (fdiff 1: the frame's events are all done and none of the
                // next frame has started, so yv still holds this frame)
                assert ((fdiff == 3'd0 && 32'(rq_pix) > blk_last) ||
                        (fdiff == 3'd1 && rq_pix == '0 && rv_co == '0));
                assert (m_data == ref_px);
            end
        end
        if (f_past && $past(rst_n) && rst_n && $past(m_valid) && !$past(m_ready)) begin
            assert (m_valid);
            assert ({m_data, m_sof, m_eol} == $past({m_data, m_sof, m_eol}));
        end
    end
`else
    always @(posedge clk)
        if (f_past && rst_n) assert (!(o_done && fdiff == 3'd1));   // FV_REACH_ASSERT
`endif
`endif  // FV_OUT
`endif  // FORMAL
endmodule
`default_nettype wire
