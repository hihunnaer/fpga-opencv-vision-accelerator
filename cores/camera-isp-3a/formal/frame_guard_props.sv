// Formal-only wrapper for rtl/frame_guard.sv (SymbiYosys, Yosys 0.33).
// Default MAX_W = MAX_H = 8.  Properties are written on the DUT ports only.
//
// Two independent models live in this wrapper:
//
//  (M) a beat-level reference model of golden/isp_ref.py::guard_stream /
//      docs/spec.md §3.1, driven by the accepted input beats
//      (acc = s_valid & s_ready).  It predicts, for every accepted beat,
//      the event the guard must raise: frame start, missing_sof, mid_sof,
//      early_eol, late_eol, pixel, or silent discard (DROP).  The
//      model's ERRORS / FRAMES_IN / FRAMES_DROPPED counters are compared
//      with counters built from the guard's event outputs (as axil_regs
//      counts them).
//
//  (O) an output-frame monitor driven only by `start`, `abort`, `emit` and
//      the o_* registers: it walks the raster position of every pixel
//      handed to the datapath and checks that every frame is exactly W*H
//      pixels, starts only when the previous one is complete and the
//      pipeline is empty, that drop-flagged fill pixels form the suffix of
//      an aborted frame and are produced one per ce until the frame is
//      complete, and that o_data / o_drop / o_xodd / o_yodd are right.
//
// Macros:
//   GUARD_COVER       : cover statements only (reachability / non-vacuity)
//   GUARD_WHITEBOX    : add invariants on DUT internals (state, x, y, wm1, hm1,
//                       hold_after, hold_data).  The w_* wires are left
//                       undriven here and connected by the .sby script after
//                       `flatten` (`connect -set w_x dut.x`): Yosys 0.33 has no
//                       bind / hierarchical references.  They make the property
//                       set (close to) 1-inductive, which BMC needs to stay fast.
//   GUARD_RST_QUIET   : the guard is quiet while rst is high (was a finding; fixed, now PASS)
//   GUARD_DROP_READY  : (expected FAIL, accepted deviation; spec updated) spec §3.1 "DROP: discard beats
//                       (tready high)"
//   GUARD_CFG_OOB     : (was a finding; fixed by clamping, now PASS) WIDTH/HEIGHT outside 2..MAX (0..15
//                       here): the fill of an aborted frame must still end
//                       after at most W*H pixels
//   GUARD_CFG_GE2     : with GUARD_CFG_OOB, only values > MAX (2..15)
module frame_guard_props #(
    parameter MAX_W = 8,
    parameter MAX_H = 8
) (
    input  logic        clk,
    input  logic        rst,
    input  logic        sticky_rst,
    input  logic        ce,
    input  logic        enable,
    input  logic        pipe_empty,
    input  logic [11:0] cfg_width,
    input  logic [11:0] cfg_height,
    input  logic        s_valid,
    input  logic [11:0] s_data,
    input  logic        s_sof,
    input  logic        s_eol,
    input  logic [3:0]  err_clr
);
    logic        s_ready, emit, o_valid, o_drop, o_xodd, o_yodd;
    logic [11:0] o_data;
    logic        start, abort, in_frame;
    logic [3:0]  err, err_sticky;

    frame_guard #(.MAX_W(MAX_W), .MAX_H(MAX_H)) dut (
        .clk(clk), .rst(rst), .sticky_rst(sticky_rst), .ce(ce), .enable(enable),
        .pipe_empty(pipe_empty), .cfg_width(cfg_width), .cfg_height(cfg_height),
        .s_valid(s_valid), .s_data(s_data), .s_sof(s_sof), .s_eol(s_eol), .s_ready(s_ready),
        .emit(emit), .o_valid(o_valid), .o_data(o_data), .o_drop(o_drop),
        .o_xodd(o_xodd), .o_yodd(o_yodd),
        .start(start), .abort(abort), .err(err), .err_sticky(err_sticky),
        .err_clr(err_clr), .in_frame(in_frame)
    );

    // error bit positions (docs/regmap.md STATUS[3:0])
    // (positions / sizes are 4 bit in the models: MAX_W, MAX_H <= 15)
    localparam E_EARLY = 0, E_LATE = 1, E_MISSING = 2, E_MID = 3;

    // ---------------------------------------------------------------
    // environment
    // ---------------------------------------------------------------
    reg f_past_valid;
    initial f_past_valid = 1'b0;
    always @(posedge clk) f_past_valid <= 1'b1;
    always @(*) begin
        if (!f_past_valid) assume (rst && sticky_rst);
        // hard reset (sticky_rst) always comes with the datapath reset
        if (sticky_rst) assume (rst);
`ifdef GUARD_CFG_OOB
        assume (cfg_width <= 12'd15 && cfg_height <= 12'd15);
`ifdef GUARD_CFG_GE2
        assume (cfg_width >= 12'd2 && cfg_height >= 12'd2);  // only the too-large values
`endif
`else
        // legal WIDTH / HEIGHT (docs/regmap.md: 2..MAX); the live values may
        // change at any time, the guard latches them at the frame start
        assume (cfg_width  >= 12'd2 && cfg_width  <= MAX_W);
        assume (cfg_height >= 12'd2 && cfg_height <= MAX_H);
`endif
    end

    wire acc = s_valid && s_ready;

    // ---------------------------------------------------------------
    // (M) beat-level reference model (guard_stream)
    // ---------------------------------------------------------------
    localparam [1:0] M_IDLE = 2'd0, M_ACTIVE = 2'd1, M_DROP = 2'd2;
    reg [1:0]  m_st;
    reg [3:0]  m_x, m_y, m_wm1, m_hm1;   // next beat position, frame size - 1
    reg        m_pend;                   // mid_sof seen, its SOF beat not yet started
    reg [11:0] m_hdata;                  // data of that SOF beat

    wire m_xlast = (m_x == m_wm1);
    wire m_ylast = (m_y == m_hm1);
    wire m_act   = (m_st == M_ACTIVE);
    wire e_start   = acc && !m_act && s_sof;
    wire e_missing = acc && (m_st == M_IDLE) && !s_sof;
    wire e_mid     = acc && m_act && s_sof;
    wire e_early   = acc && m_act && !s_sof &&  s_eol && !m_xlast;
    wire e_late    = acc && m_act && !s_sof && !s_eol &&  m_xlast;
    wire e_pix     = acc && m_act && !s_sof && (s_eol == m_xlast);
    wire [3:0] e_err;
    assign e_err[E_EARLY]   = e_early;
    assign e_err[E_LATE]    = e_late;
    assign e_err[E_MISSING] = e_missing;
    assign e_err[E_MID]     = e_mid;

    always @(posedge clk) begin
        if (rst) begin
            m_st <= M_IDLE; m_pend <= 1'b0; m_x <= 4'd0; m_y <= 4'd0;
        end else begin
            if (e_start || e_mid) begin
                m_st <= M_ACTIVE; m_x <= 4'd1; m_y <= 4'd0;    // pixel 0 is the SOF beat
            end
            if (e_mid) begin m_pend <= 1'b1; m_hdata <= s_data; end
            if (e_missing || e_early || e_late) m_st <= M_DROP;
            if (e_pix) begin
                if (m_xlast) begin m_x <= 4'd0; m_y <= m_y + 4'd1; end
                else         m_x <= m_x + 4'd1;
                if (m_xlast && m_ylast) m_st <= M_IDLE;
            end
            if (start && !acc) m_pend <= 1'b0;                  // held SOF starts
        end
        // frame size is latched when the guard starts the frame (shadow strobe)
        if (start) begin
            m_wm1 <= cfg_width[3:0]  - 4'd1;
            m_hm1 <= cfg_height[3:0] - 4'd1;
        end
    end

    // ---------------------------------------------------------------
    // (O) output-frame monitor
    // ---------------------------------------------------------------
    reg        o_open, o_ab;             // frame open; open frame was aborted
    reg [3:0]  o_x, o_y, o_wm1, o_hm1;   // next output position, frame size - 1
    wire [3:0] c_x   = start ? 4'd0 : o_x;          // position emitted this cycle
    wire [3:0] c_y   = start ? 4'd0 : o_y;
    // the RTL clamps WIDTH/HEIGHT to 2..MAX at the frame start (fix of the
    // cfg_oob / cfg_big findings); the model applies the same clamp
    wire [11:0] f_wc = (cfg_width  < 12'd2) ? 12'd2 : (cfg_width  > MAX_W) ? MAX_W : cfg_width;
    wire [11:0] f_hc = (cfg_height < 12'd2) ? 12'd2 : (cfg_height > MAX_H) ? MAX_H : cfg_height;
    wire [3:0] c_wm1 = start ? f_wc[3:0] - 4'd1 : o_wm1;
    wire [3:0] c_hm1 = start ? f_hc[3:0] - 4'd1 : o_hm1;
    wire       c_end = (c_x == c_wm1) && (c_y == c_hm1);
    wire       fill  = emit && !acc && !start;      // a pixel not taken from s_*

    always @(posedge clk) begin
        if (rst) begin
            o_open <= 1'b0; o_ab <= 1'b0; o_x <= 4'd0; o_y <= 4'd0;
        end else begin
            if (start) begin o_wm1 <= c_wm1; o_hm1 <= c_hm1; o_ab <= 1'b0; end
            if (abort) o_ab <= 1'b1;
            if (emit) begin
                if (c_end) begin
                    o_open <= 1'b0; o_x <= 4'd0; o_y <= 4'd0;
                end else begin
                    o_open <= 1'b1;
                    if (c_x == c_wm1) begin o_x <= 4'd0; o_y <= c_y + 4'd1; end
                    else              begin o_x <= c_x + 4'd1; o_y <= c_y; end
                end
            end
        end
    end

    // length of the fill run of the current frame (saturating)
    reg  [8:0] f_fillrun;
    wire [8:0] f_area = ({5'd0, o_wm1} + 9'd1) * ({5'd0, o_hm1} + 9'd1);
    wire [8:0] f_idx  = {5'd0, o_y} * ({5'd0, o_wm1} + 9'd1) + {5'd0, o_x};  // raster index of the next pixel
    always @(posedge clk)
        if (rst || start)                       f_fillrun <= 9'd0;
        else if (fill && f_fillrun != 9'h1ff)   f_fillrun <= f_fillrun + 9'd1;

    // expected content of the o_* register after an emit
    reg        p_emit, p_ce, p_rst, p_ovalid, p_drop_x;
    reg [11:0] p_data_x;
    reg        p_xodd_x, p_yodd_x;
    always @(posedge clk) begin
        p_emit   <= emit;
        p_ce     <= ce;
        p_rst    <= rst;
        p_ovalid <= o_valid;
        p_data_x <= fill ? 12'd0 : ((start && !acc) ? m_hdata : s_data);
        p_drop_x <= fill;
        p_xodd_x <= c_x[0];
        p_yodd_x <= c_y[0];
    end

    // sticky bits / counters (as axil_regs builds ERRORS, FRAMES_IN, FRAMES_DROPPED)
    reg [3:0] p_sticky, p_err, p_clr;
    reg       p_srst;
    reg [3:0] c_errors, c_fin, c_fdrop;      // from the guard's event outputs
    reg [3:0] m_errors, m_fin, m_fdrop;      // from the reference model
    always @(posedge clk) begin
        p_sticky <= err_sticky;
        p_err    <= err;
        p_clr    <= err_clr;
        p_srst   <= sticky_rst;
        if (sticky_rst) begin
            c_errors <= 4'd0; c_fin <= 4'd0; c_fdrop <= 4'd0;
            m_errors <= 4'd0; m_fin <= 4'd0; m_fdrop <= 4'd0;
        end else if (!rst) begin
            c_errors <= c_errors + {3'd0, |err};
            c_fin    <= c_fin    + {3'd0, start};
            c_fdrop  <= c_fdrop  + {3'd0, abort};
            m_errors <= m_errors + {3'd0, e_early} + {3'd0, e_late} + {3'd0, e_missing} + {3'd0, e_mid};
            m_fin    <= m_fin    + {3'd0, e_start || e_mid};
            m_fdrop  <= m_fdrop  + {3'd0, e_mid || e_early || e_late};
        end else if (m_pend) begin
            // a datapath reset discards the held SOF beat: that frame never starts
            m_fin    <= m_fin - 4'd1;
        end
    end

`ifdef GUARD_COVER
    // ---------------------------------------------------------------
    // reachability
    // ---------------------------------------------------------------
    reg [1:0] f_good, f_bad;
    always @(posedge clk)
        if (rst) begin f_good <= 2'd0; f_bad <= 2'd0; end
        else if (emit && c_end) begin
            if (o_ab || abort) begin if (f_bad  != 2'd3) f_bad  <= f_bad  + 2'd1; end
            else               begin if (f_good != 2'd3) f_good <= f_good + 2'd1; end
        end
    always @(posedge clk) if (f_past_valid && !rst) begin
        cover (emit && c_end && !o_ab);                 // a complete good frame
        cover (f_good == 2'd2);                         // two good frames
        cover (emit && c_end && o_ab && fill);          // fill completes an aborted frame
        cover (err[E_EARLY]);
        cover (err[E_LATE]);
        cover (err[E_MISSING]);
        cover (err[E_MID]);
        cover (start && !acc);                          // held mid_sof beat starts a frame
        cover (f_bad == 2'd1 && f_good == 2'd1);        // aborted + good frame
        cover (e_pix && s_eol && m_ylast);              // last pixel of a 2-line frame
        cover (acc && m_st == M_DROP && !s_sof);        // silent discard in DROP
        cover (p_sticky != 4'd0 && err_sticky == 4'd0 && !p_srst);   // W1C clears
        cover (o_wm1 == MAX_W - 1 && emit && c_end && !o_ab);   // a max-width frame completes
    end
`elsif GUARD_RST_QUIET
    // (fixed finding) while the datapath reset is asserted the guard should
    // neither accept beats nor raise events (they are discarded by the reset)
    always @(posedge clk) if (f_past_valid && rst && !sticky_rst) begin
        assert (!s_ready);
        assert (!start);
        assert (err == 4'd0);
    end
`elsif GUARD_CFG_OOB
    // (fixed finding) an aborted frame's fill must end after <= W*H pixels
    always @(posedge clk) if (f_past_valid && !rst)
        assert (f_fillrun <= f_area);
`elsif GUARD_DROP_READY
    // expected FAIL: spec §3.1 says DROP discards beats with tready high
    always @(posedge clk) if (f_past_valid && !rst)
        if (m_st == M_DROP && !o_open && !m_pend && ce) assert (s_ready);
`else
`ifdef GUARD_WHITEBOX
    // ---------------------------------------------------------------
    // white-box invariants: DUT state == what the two models imply
    // ---------------------------------------------------------------
    localparam XW = (MAX_W > 2) ? $clog2(MAX_W) : 1;
    localparam YW = (MAX_H > 2) ? $clog2(MAX_H) : 1;
    wire [2:0]    w_state;
    wire [XW-1:0] w_x;
    wire [YW-1:0] w_y;
    wire [11:0]   w_wm1, w_hm1, w_hold_data;
    wire          w_hold_after;
    localparam [2:0] S_IDLE = 3'd0, S_ACTIVE = 3'd1, S_FILL = 3'd2, S_HOLD = 3'd3, S_DROP = 3'd4;
    always @(posedge clk) if (f_past_valid) begin       // state invariants: also in reset cycles
        assert ((w_state == S_ACTIVE) == (m_act && !m_pend && o_open && !o_ab));
        assert ((w_state == S_FILL)   == (o_open && o_ab));
        assert ((w_state == S_HOLD)   == (!o_open && m_pend));
        assert ((w_state == S_IDLE)   == (m_st == M_IDLE && !o_open && !m_pend));
        assert ((w_state == S_DROP)   == (m_st == M_DROP && !o_open && !m_pend));
        if (o_open) begin
            assert ({{(4-XW){1'b0}}, w_x} == o_x && {{(4-YW){1'b0}}, w_y} == o_y);
            assert (w_wm1 == {8'd0, o_wm1} && w_hm1 == {8'd0, o_hm1});
        end
        if (w_state == S_FILL) assert (w_hold_after == m_pend);
        if (m_pend) assert (w_hold_data == m_hdata);
        if (m_act && !m_pend) assert (m_wm1 == o_wm1 && m_hm1 == o_hm1);
    end
`endif
    // ---------------------------------------------------------------
    // properties
    // ---------------------------------------------------------------
    always @(posedge clk) if (f_past_valid && !rst) begin
        // ---- (M) every accepted beat is classified as guard_stream does
        assert (err == e_err);                       // error events (0 when no beat)
        assert ((err & (err - 4'd1)) == 4'd0);       // one-hot0: ERRORS += exactly 1
        if (acc) assert (start == e_start);
        else if (start) assert (m_pend);             // only the held SOF starts w/o a beat
        assert (abort == (e_mid || e_early || e_late));
        if (acc) assert (emit == (e_start || e_pix));
        if (m_pend) assert (!s_ready);               // held SOF: input stalled

        // ---- (O) output frames are well formed
        if (emit) assert (ce);
        if (start) begin
            assert (!o_open);                        // previous frame complete
            assert (pipe_empty && enable);           // only into an empty pipeline
        end
        if (emit && !start) assert (o_open);         // no pixel outside a frame; SOF only on pixel 0
        if (abort) assert (o_open && !o_ab);         // one abort per frame, only while open
        if (fill)  assert (o_ab && o_open);          // drop pixels only to complete an aborted frame
        if (o_ab && o_open) begin
            assert (!s_ready);                       // tready low during the fill
            if (ce) assert (fill);                   // one fill pixel per ce, no real pixel
        end
        // forwarded beats carry consistent framing marks
        if (acc && emit) begin
            assert (s_sof == start);
            if (!start) assert (s_eol == (c_x == c_wm1));   // EOL exactly at x == W-1
        end

        // ---- o_* register contents
        if (!p_rst && p_emit) begin
            assert (o_valid);
            assert (o_data == p_data_x);
            assert (o_drop == p_drop_x);
            assert (o_xodd == p_xodd_x && o_yodd == p_yodd_x);
        end
        if (!p_rst && !p_emit) assert (o_valid == (p_ce ? 1'b0 : p_ovalid));
    end

    // ---- state invariants (they hold in reset cycles too: checked always)
    always @(posedge clk) if (f_past_valid) begin
        // counters: ERRORS / FRAMES_IN / FRAMES_DROPPED agree with the model
        assert (c_errors == m_errors);
        assert (c_fin + {3'd0, m_pend} == m_fin);
        assert (c_fdrop == m_fdrop);
        assert (f_fillrun <= f_area);                // a fill never exceeds the frame
        if (o_open && !o_ab) assert (f_fillrun == 9'd0);
        if (o_open &&  o_ab) assert (f_fillrun <= f_idx);
        // counters / sizes in range
        if (o_open) begin
            assert (o_wm1 >= 4'd1 && o_wm1 <= MAX_W - 1);
            assert (o_hm1 >= 4'd1 && o_hm1 <= MAX_H - 1);
            assert (o_x <= o_wm1 && o_y <= o_hm1);
            assert (o_x != 4'd0 || o_y != 4'd0);
        end
        assert (in_frame == (o_open || m_pend));
        // model and monitor agree while a frame is being received
        if (m_act && !m_pend) begin
            assert (o_open && !o_ab);
            assert (m_x == o_x && m_y == o_y && m_wm1 == o_wm1 && m_hm1 == o_hm1);
        end else
            assert (!(o_open && !o_ab));
        // an aborted frame: mid_sof -> next frame pending, EOL error -> DROP
        if (o_open && o_ab) assert (m_pend ? m_act : (m_st == M_DROP));
        if (m_pend) assert (m_act && m_x == 4'd1 && m_y == 4'd0);
        if (!o_open) assert (o_x == 4'd0 && o_y == 4'd0);
        assert (m_st != 2'd3);
    end

    // ---- sticky bits: set by their event, cleared only by W1C / hard reset
    always @(posedge clk) if (f_past_valid) begin
        if (p_srst) assert (err_sticky == 4'd0);
        else        assert (err_sticky == ((p_sticky & ~p_clr) | p_err));
    end
`endif
endmodule
