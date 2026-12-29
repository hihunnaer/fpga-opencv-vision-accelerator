// fv_peak -- formal harness for rtl/sd_peak.sv against a naive reference of contract §3
// (SymbiYosys, docs/formal.md, proof B).
//
// DUT: sd_peak #(MAX_WG = 4). Grid cfg_wg x cfg_hg (anyconst, 2 <= wg,hg <= MAX_WG, or fixed
// by FIX_WG/FIX_HG), THRESH anyconst (all 16 bits free). The head stream source is free
// (valid and all 192 data bits chosen by the solver every clock); s_sof/s_eol are assumed to
// follow the raster position (whole frames are guaranteed upstream). m_ready is free; rst_n is
// low in the first clock and free afterwards (harness state resets with the DUT).
// Options (peak.sby): `define FV_NARROW: each class logit (ch 0..9) is built from 4 free bits as
// one of {-4..3, -32768, 32767} (ties and plateaus become likely, the int16 extremes are kept);
// w/h logits stay 16 bits free unless FV_NARROW_WH (16 values around the clamp limits).
// THRESH is always 16 bits free. NCLS < 10 fixes the class logits NCLS..9 to -32768.
// `define FV_EAGER: s_valid = m_ready = 1 (fixed timing); FV_READY1: m_ready = 1; FV_VALID1 (v2.3): s_valid = 1.
// `define FV_REACH: only "cover REACH is never reached" is asserted (witness search, see below).
// `define FV_V2 (v2.2): DUT sd_peak #(NCH = 14, WH_MAX = 511) -- the packet-v2 configuration of every
// generated F-top: w/h clamp 0..511 and the centre-offset codes m_dx/m_dy = clamp(ch12/13, -4, 3) + 4 are
// checked against the reference like cls/score/w/h. Offset logits: 16 free bits, or with FV_NARROW from 4
// free bits as one of {-4..3, -5, 4, -32768, 32767}. Without FV_V2 (NCH = 12, WH_MAX = 1023) m_dx = m_dy = 4
// (cell centre) is asserted.
//
// Decomposition (symbolic cell + tagged frame; a full-frame reference made BMC intractable):
//   * an arbitrary cell (tr_r, tr_c) of the grid is chosen once (anyconst), and an arbitrary
//     frame is tagged by the solver (`pick` on that frame's SOF cell, once per reset epoch);
//   * while the tagged frame is received the harness records the chosen cell's naive argmax
//     (serial loop, strict > => smallest class index on ties), its clamped w/h, and the scores
//     of its in-grid 3x3 neighbours;
//   * ref_det = score > THRESH (signed) and every earlier (raster) in-grid neighbour < score,
//     every later one <= score -- written directly from the contract text;
//   * in the tagged frame's output (located by counting end-of-frame records, like a tagged
//     FIFO token) the chosen cell is emitted at most once, only if ref_det, with exactly the
//     reference cls/score/w/h, never before all of its neighbours were received; and at the
//     tagged frame's end-of-frame record it has been emitted iff ref_det;
//   * for EVERY frame: records are emitted in strictly increasing raster order, inside the
//     grid, and the end-of-frame record only comes after the frame was fully received.
//   Since the cell and the frame are arbitrary, every frame's record sequence is exactly the
//   raster-ordered list of reference detections (hence also the count).
// Plus: AXI-stream rule on the record output (valid held until ready, payload stable), and
// the input never runs more than one frame ahead of the record output (bounded buffering).
`default_nettype none
module fv_peak #(
`ifdef FV_V2
    parameter int NCH    = 14,          // head channels (v2.2 offset head)
    parameter int WH_MAX = 511,         // packet v2: 9-bit w/h
`else
    parameter int NCH    = 12,
    parameter int WH_MAX = 1023,
`endif
    parameter int MAX_WG = 4,           // 3 / 6: non-power-of-two cell memory addressing (F4_320: 40)
    parameter int FIX_WG = 0,           // 0: cfg_wg free in 2..MAX_WG, else fixed
    parameter int FIX_HG = 0,           // 0: cfg_hg free in 2..MAX_WG, else fixed
    parameter int NCLS   = 10,          // class logits 0..NCLS-1 free, the others fixed to -32768
    parameter int REACH  = 0            // FV_REACH: index of the cover searched as a witness
) (
    input wire         clk,
    input wire         rst_n,
    input wire         s_valid,
    input wire [16*NCH-1:0] s_in,       // free source bits (see FV_NARROW)
    input wire         s_sof,
    input wire         s_eol,
    input wire         m_ready,
    input wire         pick
);
    localparam int IW = (MAX_WG > 2) ? $clog2(MAX_WG) : 1;   // grid index width (2 for MAX_WG 4)
    (* anyconst *) reg [7:0]  cfg_wg;
    (* anyconst *) reg [7:0]  cfg_hg;
    (* anyconst *) reg [15:0] cfg_thresh;
    (* anyconst *) reg [IW-1:0] tr_r, tr_c;   // the symbolic cell

    // head cell offered to the DUT. FV_NARROW: class logit k (ch 0..9) is built structurally from
    // 4 free bits b = s_in[16k +: 4]: b[3] = 0 -> sign-extended 3-bit value b[2:0] (-4..3),
    // b[3] = 1 -> int16 extreme (b[0] ? 32767 : -32768). Building the value in the harness (instead
    // of assuming the upper bits equal) lets the bit-level engines simplify the comparators.
    // w/h logits (ch 10, 11) are always 16 free bits.
    function automatic [15:0] wh_val(input [3:0] b);
        case (b)
            4'd0:  wh_val = 16'd0;      4'd1:  wh_val = 16'd1;      4'd2:  wh_val = 16'd2;
            4'd3:  wh_val = 16'd511;    4'd4:  wh_val = 16'd1022;   4'd5:  wh_val = 16'd1023;
            4'd6:  wh_val = 16'd1024;   4'd7:  wh_val = 16'd1025;   4'd8:  wh_val = 16'hffff;
            4'd9:  wh_val = 16'hfffe;   4'd10: wh_val = 16'hfc00;   4'd11: wh_val = 16'h7fff;
            4'd12: wh_val = 16'h8000;   4'd13: wh_val = 16'd2047;   4'd14: wh_val = 16'd100;
            default: wh_val = 16'h0400 | 16'd1;
        endcase
    endfunction
    function automatic [15:0] ofs_val(input [3:0] b);    // offset logit from 4 free bits (FV_NARROW)
        if (!b[3])            ofs_val = {{13{b[2]}}, b[2:0]};           // -4..3: inside the clamp range
        else case (b[1:0])
            2'd0:    ofs_val = 16'hfffb;                                 // -5
            2'd1:    ofs_val = 16'd4;
            2'd2:    ofs_val = 16'h8000;
            default: ofs_val = 16'h7fff;
        endcase
    endfunction
    wire [16*NCH-1:0] s_data;
    genvar gl;
    generate
        for (gl = 0; gl < NCH; gl = gl + 1) begin : g_lg
`ifdef FV_NARROW
            if (gl >= 12) begin : g_ofs
                wire [3:0] b = s_in[16*gl +: 4];
                assign s_data[16*gl +: 16] = ofs_val(b);
            end else if (gl < 10 && gl >= NCLS) begin : g_off
                assign s_data[16*gl +: 16] = 16'h8000;
            end else if (gl < 10) begin : g_cls
                wire [3:0] b = s_in[16*gl +: 4];
                assign s_data[16*gl +: 16] = b[3] ? (b[0] ? 16'h7fff : 16'h8000) : {{13{b[2]}}, b[2:0]};
            end else begin : g_wh
`ifdef FV_NARROW_WH
                // w/h logit from 4 free bits: values around the clamp limits 0 / 1023
                wire [3:0] b = s_in[16*gl +: 4];
                assign s_data[16*gl +: 16] = wh_val(b);
`else
                assign s_data[16*gl +: 16] = s_in[16*gl +: 16];
`endif
            end
`else
            if (gl < 10 && gl >= NCLS) begin : g_off
                assign s_data[16*gl +: 16] = 16'h8000;
            end else begin : g_free
                assign s_data[16*gl +: 16] = s_in[16*gl +: 16];
            end
`endif
        end
    endgenerate

    wire        s_ready;
    wire        m_valid, m_eof;
    wire [5:0]  m_y, m_x;
    wire [3:0]  m_cls;
    wire [15:0] m_score;
    wire [9:0]  m_w, m_h;
    wire [2:0]  m_dx, m_dy;

`ifdef FV_NANO
    sd_nano_peak #(.MAX_WG(MAX_WG), .NCH(NCH), .WH_MAX(WH_MAX)) dut (
`else
    sd_peak #(.MAX_WG(MAX_WG), .NCH(NCH), .WH_MAX(WH_MAX)) dut (
`endif
        .clk(clk), .rst_n(rst_n), .cfg_wg(cfg_wg), .cfg_hg(cfg_hg), .cfg_thresh(cfg_thresh),
        .s_valid(s_valid), .s_ready(s_ready), .s_data(s_data), .s_sof(s_sof), .s_eol(s_eol),
        .m_valid(m_valid), .m_ready(m_ready), .m_eof(m_eof), .m_y(m_y), .m_x(m_x),
        .m_cls(m_cls), .m_score(m_score), .m_w(m_w), .m_h(m_h), .m_dx(m_dx), .m_dy(m_dy)
    );

`ifdef FORMAL
    reg f_past = 1'b0;
    always @(posedge clk) f_past <= 1'b1;

    integer k;
    always @* begin
        if (!f_past) assume (!rst_n);
        assume (cfg_wg >= 8'd2 && cfg_wg <= 8'(MAX_WG));
        assume (cfg_hg >= 8'd2 && cfg_hg <= 8'(MAX_WG));
        if (FIX_WG != 0) assume (cfg_wg == 8'(FIX_WG));
        if (FIX_HG != 0) assume (cfg_hg == 8'(FIX_HG));
        assume (8'(tr_r) < cfg_hg && 8'(tr_c) < cfg_wg);
`ifdef FV_EAGER
        assume (s_valid && m_ready);            // timing fixed (diagnostic / deep-BMC variant)
`endif
`ifdef FV_READY1
        assume (m_ready);                       // sink always ready, source timing free
`endif
`ifdef FV_VALID1
        assume (s_valid);                       // v2.3: source always valid, sink ready free (back-pressure)
`endif
    end
`ifdef FV_HOLD
    // AXI-stream source rule (FV_HOLD, set for sd_nano_peak, which reads the 10 logits of s_data in place
    // over 10 clocks before the handshake): once offered, valid and the head cell stay until accepted
    always @(posedge clk) begin
        if (f_past && $past(rst_n) && rst_n && $past(s_valid) && !$past(s_ready)) begin
            assume (s_valid);
            assume (s_in == $past(s_in));
        end
    end
`endif

    // ------------------------------------------------------------ input side
    reg  [IW-1:0] ir, ic;                       // raster position of the next input cell
    wire       in_fire  = s_valid && s_ready;
    wire       in_lastc = (8'(ic) == cfg_wg - 8'd1);
    wire       in_lastr = (8'(ir) == cfg_hg - 8'd1);
    wire       in_first = (ir == '0 && ic == '0);
    wire       in_done  = in_fire && in_lastc && in_lastr;
    always @* if (rst_n && s_valid) begin
        assume (s_sof == in_first);
        assume (s_eol == in_lastc);
    end

    // naive reference of contract §3.1 / §3.3 for the arriving cell
    reg [3:0]         a_cls;
    reg signed [15:0] a_sc;
    reg               a_tie;                    // another class has the same maximum score
    reg [9:0]         a_w, a_h;
    reg [2:0]         a_dx, a_dy;
    localparam logic signed [15:0] WHS = 16'(WH_MAX);
    // contract §3 (v2): code = clamp(v, -4, 3) + 4, written as a case on the clamped value
    function automatic [2:0] ref_code(input signed [15:0] v);
        if (v <= -16'sd4)     ref_code = 3'd0;
        else if (v == -16'sd3) ref_code = 3'd1;
        else if (v == -16'sd2) ref_code = 3'd2;
        else if (v == -16'sd1) ref_code = 3'd3;
        else if (v == 16'sd0)  ref_code = 3'd4;
        else if (v == 16'sd1)  ref_code = 3'd5;
        else if (v == 16'sd2)  ref_code = 3'd6;
        else                   ref_code = 3'd7;
    endfunction
    always @* begin
        a_cls = 4'd0;
        a_sc  = $signed(s_data[15:0]);
        for (k = 1; k < 10; k = k + 1)
            if ($signed(s_data[16*k +: 16]) > a_sc) begin
                a_sc  = $signed(s_data[16*k +: 16]);
                a_cls = 4'(k);
            end
        a_tie = 1'b0;
        for (k = 0; k < 10; k = k + 1)
            if ($signed(s_data[16*k +: 16]) == a_sc && 4'(k) != a_cls) a_tie = 1'b1;
        a_w = $signed(s_data[175:160]) < 0 ? 10'd0 :
              ($signed(s_data[175:160]) > WHS ? 10'(WH_MAX) : s_data[169:160]);
        a_h = $signed(s_data[191:176]) < 0 ? 10'd0 :
              ($signed(s_data[191:176]) > WHS ? 10'(WH_MAX) : s_data[185:176]);
        a_dx = 3'd4;
        a_dy = 3'd4;
`ifdef FV_V2
        a_dx = ref_code($signed(s_data[207:192]));
        a_dy = ref_code($signed(s_data[223:208]));
`endif
    end

    // ------------------------------------------------------------ tagged frame bookkeeping
    reg [1:0]  pend_frames;                     // frames fully received, end-of-frame record not yet taken
    reg        tg_act, tg_rcv, tg_done;         // tagged frame: active / still being received / checked
    reg [1:0]  tg_ahead;                        // end-of-frame records before the tagged frame's
    reg        tg_emitted;
    reg [4:0]  tg_ndet;                         // records of the tagged frame
    reg [2*IW-1:0] last_idx;                    // last emitted raster index of the current output frame
    reg        have_last;

    // records of the symbolic cell and its neighbours (tagged frame)
    reg [3:0]         c_cls;
    reg signed [15:0] c_sc;
    reg [9:0]         c_w, c_h;
    reg [2:0]         c_dx, c_dy;
    reg               c_tie;
    reg signed [15:0] nb_sc [0:8];              // neighbour (dr,dc) at index (dr+1)*3 + (dc+1)

    wire out_fire = m_valid && m_ready;
    wire det_fire = out_fire && !m_eof;
    wire eof_fire = out_fire &&  m_eof;
    wire tg_start = in_fire && in_first && pick && !tg_act && !tg_done;
    wire tg_out   = tg_act && tg_ahead == 2'd0; // the record output is in the tagged frame
    wire rec_now  = in_fire && (tg_rcv || tg_start);

    genvar gd;
    generate
        for (gd = 0; gd < 9; gd = gd + 1) begin : g_rec
            localparam int DR = gd / 3 - 1;
            localparam int DC = gd % 3 - 1;
            wire [IW:0] pr = {1'b0, tr_r} + (IW+1)'(DR);  // -1 wraps to 2^(IW+1)-1 >= MAX_WG: never matches
            wire [IW:0] pc = {1'b0, tr_c} + (IW+1)'(DC);
            always @(posedge clk) begin
                if (rec_now && {1'b0, ir} == pr && {1'b0, ic} == pc) nb_sc[gd] <= a_sc;
            end
        end
    endgenerate
    always @(posedge clk) begin
        if (rec_now && ir == tr_r && ic == tr_c) begin
            c_cls <= a_cls; c_sc <= a_sc; c_w <= a_w; c_h <= a_h; c_tie <= a_tie;
            c_dx <= a_dx; c_dy <= a_dy;
        end
    end

    // reference decision for the symbolic cell
    wire [8:0] nok, neq;
    generate
        for (gd = 0; gd < 9; gd = gd + 1) begin : g_ref
            localparam int DR = gd / 3 - 1;
            localparam int DC = gd % 3 - 1;
            wire [IW:0] pr = {1'b0, tr_r} + (IW+1)'(DR);
            wire [IW:0] pc = {1'b0, tr_c} + (IW+1)'(DC);
            wire inside = (8'(pr) < cfg_hg) && (8'(pc) < cfg_wg);   // the wrapped -1 is outside
            if (gd == 4) begin : g_self
                assign nok[gd] = 1'b1;
                assign neq[gd] = 1'b0;
            end else if (DR < 0 || (DR == 0 && DC < 0)) begin : g_earlier
                assign nok[gd] = !inside || (nb_sc[gd] < c_sc);     // earlier: strictly smaller
                assign neq[gd] = 1'b0;
            end else begin : g_later
                assign nok[gd] = !inside || (nb_sc[gd] <= c_sc);    // later: smaller or equal
                assign neq[gd] = inside && (nb_sc[gd] == c_sc);
            end
        end
    endgenerate
    wire ref_det  = (c_sc > $signed(cfg_thresh)) && (&nok);
    wire ref_plat = |neq;

    // last raster position needed to decide the symbolic cell (its bottom-right in-grid neighbour)
    wire [IW-1:0] need_r = (8'(tr_r) == cfg_hg - 8'd1) ? tr_r : tr_r + 1'b1;
    wire [IW-1:0] need_c = (8'(tr_c) == cfg_wg - 8'd1) ? tr_c : tr_c + 1'b1;
    wire [2*IW-1:0] m_idx = {m_y[IW-1:0], m_x[IW-1:0]};

    always @(posedge clk) begin
        if (!rst_n) begin
            ir <= '0; ic <= '0;
            pend_frames <= '0;
            tg_act <= 1'b0; tg_rcv <= 1'b0; tg_done <= 1'b0; tg_ahead <= '0;
            tg_emitted <= 1'b0; tg_ndet <= '0;
            last_idx <= '0; have_last <= 1'b0;
        end else begin
            if (in_fire) begin
                ic <= in_lastc ? '0 : ic + 1'b1;
                if (in_lastc) ir <= in_lastr ? '0 : ir + 1'b1;
            end
            pend_frames <= pend_frames + 2'(in_done) - 2'(eof_fire);
            if (tg_start) begin
                tg_act   <= 1'b1;
                tg_rcv   <= 1'b1;
                tg_ahead <= pend_frames - 2'(eof_fire);
            end
            if (in_done && tg_rcv) tg_rcv <= 1'b0;
            if (det_fire) begin
                last_idx  <= m_idx;
                have_last <= 1'b1;
            end
            if (det_fire && tg_out) begin
                tg_ndet <= tg_ndet + 5'd1;
                if (m_idx == {tr_r, tr_c}) tg_emitted <= 1'b1;
            end
            if (eof_fire) begin
                have_last <= 1'b0;
                if (tg_out) begin
                    tg_act  <= 1'b0;
                    tg_done <= 1'b1;
                end else if (tg_act) begin
                    tg_ahead <= tg_ahead - 2'd1;
                end
            end
        end
    end

`ifndef FV_REACH
    always @(posedge clk) begin
        if (f_past && rst_n) begin
            // frame bookkeeping
            assert (pend_frames <= 2'd2);
            if (in_fire) assert (pend_frames <= 2'd1);     // input at most one frame ahead
            assert (8'(ir) < cfg_hg && 8'(ic) < cfg_wg);
            if (tg_act) assert (tg_ahead <= pend_frames);
            if (tg_rcv) assert (tg_act && tg_ahead == pend_frames);
            // every frame: records inside the grid, strictly increasing raster order
            if (det_fire) begin
                assert (m_y < 6'(cfg_hg) && m_x < 6'(cfg_wg));
                if (have_last) assert (m_idx > last_idx);
            end
            // end-of-frame record only after the whole frame was received
            if (eof_fire) assert (pend_frames != 2'd0);
            // symbolic cell of the tagged frame
            if (det_fire && tg_out && m_idx == {tr_r, tr_c}) begin
                assert (ref_det);
                assert (!tg_emitted);
                assert (m_cls == c_cls && m_score == c_sc && m_w == c_w && m_h == c_h);
                assert (m_dx == c_dx && m_dy == c_dy);
                if (tg_rcv) assert ({need_r, need_c} < {ir, ic});
            end
            if (eof_fire && tg_out) begin
                assert (!tg_rcv);
                assert (tg_emitted == ref_det);
            end
        end
        // AXI-stream output rule
        if (f_past && $past(rst_n) && rst_n && $past(m_valid) && !$past(m_ready)) begin
            assert (m_valid);
            assert ({m_eof, m_y, m_x, m_cls, m_score, m_w, m_h, m_dx, m_dy} ==
                    $past({m_eof, m_y, m_x, m_cls, m_score, m_w, m_h, m_dx, m_dy}));
        end
    end

`endif

    // reachability. cover mode (smtbmc) runs out of memory at the needed depth with free timing,
    // so the witnesses are also searched with abc bmc3: with `define FV_REACH and parameter
    // REACH = k the property checks above are left out and the ONLY assertion is "cover k is
    // never reached" -- a counterexample (FAIL) is the witness trace (run_formal.sh checks that
    // the failing assertion is this one: FV_REACH_ASSERT).
    wire [5:0] cv;
    assign cv[0] = eof_fire && tg_out && tg_ndet >= 5'd2 && tg_emitted;             // >= 2 detections in a frame
    assign cv[1] = eof_fire && tg_out && tg_emitted && ref_plat;                    // plateau: equal later neighbour
    assign cv[2] = eof_fire && tg_out && tg_emitted && c_tie;                       // class tie in the argmax
    assign cv[3] = eof_fire && tg_out && !tg_emitted && c_sc > $signed(cfg_thresh); // above THRESH, suppressed
    assign cv[4] = det_fire && tg_out && m_idx == {tr_r, tr_c} && pend_frames == 2'd1; // decided after frame end
    assign cv[5] = in_fire && in_first && pend_frames == 2'd1 && m_valid && !m_ready; // next frame under back-pressure
    always @(posedge clk) begin
        if (f_past && rst_n) begin
            cover (cv[0]);
            cover (cv[1]);
            cover (cv[2]);
            cover (cv[3]);
            cover (cv[4]);
            cover (cv[5]);
        end
    end
`ifdef FV_REACH
    always @(posedge clk) begin
        if (f_past && rst_n) assert (!cv[REACH]);   // FV_REACH_ASSERT
    end
`endif
`endif
endmodule
`default_nettype wire
